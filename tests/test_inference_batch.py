"""Concurrency, fault isolation and lease boundaries with no accelerator dependency."""

import threading
import time
from concurrent.futures import ThreadPoolExecutor
from types import SimpleNamespace

import pytest
from fastapi import HTTPException

from faraday_compute.inference_batch import InferenceBatcher
from faraday_compute.trained_serving import ServingLimits, ServingRequest, TrainedModel


def worker(width=4):
    runtime = object.__new__(TrainedModel)
    runtime.limits = ServingLimits(
        model="synthetic",
        expires_at=int(time.time()) + 90,
        max_input_tokens=32,
        max_output_tokens=8,
        inference_batch_size=width,
    )
    runtime.context_limit = 40
    runtime.lease_deadline = time.monotonic() + 90
    runtime.tokenizer_lock = threading.Lock()
    runtime.model = object()
    runtime.tokenizer = object()
    runtime.batcher = InferenceBatcher(width, owner=runtime)
    runtime.batcher.window_seconds = 0.25
    runtime.calls = []
    runtime._inputs = lambda req: {
        "input_ids": SimpleNamespace(shape=(1, len(req.messages[0].content)))
    }

    def generate(requests, *, prepared, deadline):
        assert time.monotonic() < deadline <= runtime.lease_deadline
        assert len({r.max_tokens for r in requests}) == 1
        runtime.calls.append(len(requests))
        return [
            {"text": req.messages[0].content, "tokens": row["input_ids"].shape[-1]}
            for req, row in zip(requests, prepared, strict=True)
        ]

    runtime._generate = generate
    return runtime


def request(content, limit=4):
    return ServingRequest(
        model="synthetic", messages=[{"role": "user", "content": content}], max_tokens=limit
    )


def together(runtime, requests):
    barrier = threading.Barrier(len(requests))

    def call(req):
        barrier.wait(timeout=5)
        try:
            return runtime.complete(req)
        except HTTPException as exc:
            return exc.status_code

    with ThreadPoolExecutor(max_workers=len(requests)) as pool:
        return list(pool.map(call, requests, timeout=8))


def test_fixed_queue_cannot_be_borrowed_by_a_second_worker():
    first, other = worker(2), worker(2)
    other.batcher = first.batcher
    other._inputs = lambda req: pytest.fail("foreign prompt reached tokenization")
    with pytest.raises(HTTPException) as exc:
        other.complete(request("private"))
    assert exc.value.status_code == 503 and not first.batcher.queue
    assert not first.calls and not other.calls


def test_mixed_output_limits_never_share_generation_and_keep_per_caller_results():
    runtime = worker()
    prompts = ["a", "bb", "ccc", "dddd"]
    rows = together(runtime, [request(p, 1 + i % 2) for i, p in enumerate(prompts)])
    assert rows == [{"text": p, "tokens": len(p)} for p in prompts]
    assert runtime.calls == [2, 2]


def test_bad_row_does_not_consume_another_callers_allowance():
    runtime = worker()
    rows = together(runtime, [request("ok"), request("x" * 33), request("a", 9), request("b")])
    assert rows == [{"text": "ok", "tokens": 2}, 422, 422, {"text": "b", "tokens": 1}]
    assert runtime.calls == [2]


def test_batch_failure_wakes_waiters_without_retry_or_leaking_other_prompts():
    runtime = worker()
    original = runtime._generate

    def fail(*args, **kwargs):
        original(*args, **kwargs)
        raise RuntimeError("private prompt")

    runtime._generate = fail
    assert together(runtime, [request(str(i)) for i in range(4)]) == [503] * 4
    assert runtime.calls == [4] and not runtime.batcher.queue and not runtime.batcher.running
    runtime._generate = original
    assert together(runtime, [request(str(i)) for i in range(4)])[0]["text"] == "0"
    assert runtime.calls == [4, 4]


def test_slots_include_running_requests_and_overload_does_not_block():
    runtime = worker(2)
    original = runtime._generate
    busy, release = threading.Event(), threading.Event()

    def blocked(*args, **kwargs):
        busy.set()
        assert release.wait(4)
        return original(*args, **kwargs)

    runtime._generate = blocked
    with ThreadPoolExecutor(2) as pool:
        calls = [pool.submit(runtime.complete, request(str(i))) for i in range(2)]
        try:
            assert busy.wait(3)
            with pytest.raises(HTTPException) as rejected:
                runtime.complete(request("excess"))
            assert rejected.value.status_code == 429
        finally:
            release.set()
        assert [f.result(timeout=3)["text"] for f in calls] == ["0", "1"]
    assert runtime.calls == [2]


def test_queued_work_does_not_outlive_lease():
    runtime = worker()
    runtime.lease_deadline = time.monotonic() + 0.05
    with pytest.raises(HTTPException) as expired:
        runtime.complete(request("one"))
    assert expired.value.status_code in (503, 504)
    assert not runtime.calls and not runtime.batcher.queue


@pytest.mark.parametrize("long_first", [True, False])
def test_skewed_prompts_keep_oldest_first_and_preserve_order(long_first):
    lengths = [800, 40, 700, 45, 50, 90, 38, 41]
    if not long_first:
        lengths.reverse()
    group = [
        SimpleNamespace(inputs={"input_ids": SimpleNamespace(shape=(1, n))}, limit=48)
        for n in lengths
    ]
    selected = InferenceBatcher._group(group)
    assert selected == [r for r, n in zip(group, lengths, strict=True) if (n >= 700) == long_first]
    assert selected[0] is group[0]


@pytest.mark.parametrize(
    "lengths,limit",
    [([48], 48), ([40, 40, 40, 300], 48), ([600] * 7 + [800], 48), ([40] * 7 + [800], 512)],
)
def test_minor_skew_or_expensive_decode_keeps_one_batch(lengths, limit):
    group = [
        SimpleNamespace(inputs={"input_ids": SimpleNamespace(shape=(1, n))}, limit=limit)
        for n in lengths
    ]
    assert InferenceBatcher._group(group) == group


def test_mixed_length_calls_run_once_with_correct_prompts_and_token_counts():
    runtime = worker(8)
    runtime.limits.max_input_tokens = 976
    runtime.context_limit = 984
    prompts = [str(i) * n for i, n in enumerate([800, 40, 700, 45, 50, 90, 38, 41])]
    responses = together(runtime, [request(p) for p in prompts])
    assert responses == [{"text": p, "tokens": len(p)} for p in prompts]
    assert sorted(runtime.calls) == [2, 6]
    assert not runtime.batcher.queue and not runtime.batcher.running


def test_failure_of_long_prompt_does_not_replay_or_fail_short_group():
    runtime = worker()
    runtime.limits.max_input_tokens = 976
    runtime.context_limit = 984
    original = runtime._generate

    def fail_long(*args, **kwargs):
        results = original(*args, **kwargs)
        if any(row["tokens"] > 700 for row in results):
            raise RuntimeError("private error")
        return results

    runtime._generate = fail_long
    prompts = ["abc", "a" * 800, "def", "jkl"]
    results = together(runtime, [request(p) for p in prompts])
    assert results[1] == 503
    assert [results[i]["text"] for i in (0, 2, 3)] == ["abc", "def", "jkl"]
    assert sorted(runtime.calls) == [1, 3]
    assert not runtime.batcher.queue and not runtime.batcher.running


def test_short_file_capacity_preserves_token_bound_and_caller_order():
    from faraday_compute.inference_capacity import batch_width

    assert batch_width(32, 224, 32) == 32
    assert batch_width(32, 288, 32) == 25
    assert batch_width(24, 288, 32) == 24
    assert batch_width(32, 1024, 512) == 5
    assert batch_width(32, 8192, 512) == 1
    with pytest.raises(ValueError):
        InferenceBatcher(33, owner=worker())
    runtime = worker(24)
    runtime.batcher.window_seconds = 2
    texts = [f"Record {i}" for i in range(24)]
    result = together(runtime, [request(s) for s in texts])
    assert [r["text"] for r in result] == texts
    assert runtime.calls == [24]


def test_packed_split_avoids_padding_and_preserves_ownership():
    from faraday_compute.inference_capacity import prompt_groups

    sizes = [41, 680, 47, 55, 675, 40, 49, 47]
    short = (0, 2, 3, 5, 6, 7)
    assert prompt_groups(sizes, 4) == (short, (1, 4))
    assert prompt_groups(sizes, 512) == (tuple(range(8)),)
    assert prompt_groups([240] * 31 + [260], 4) == (tuple(range(32)),)
    assert prompt_groups([600] + [32] * 7, 4) == ((0,), tuple(range(1, 8)))
    assert prompt_groups([16] * 7 + [162], 4) == (tuple(range(8)),)


def test_split_saves_the_most_padding_at_every_supported_width():
    from random import Random

    from faraday_compute.inference_capacity import MAX_BATCH_SIZE, prompt_groups

    rng = Random(193)
    for width in range(2, MAX_BATCH_SIZE + 1):
        for _ in range(20):
            lengths = [rng.randrange(8, 8192 // width - 8) for _ in range(width)]
            groups = prompt_groups(lengths, 8)
            assert groups[0][0] == 0 and 1 <= len(groups) <= 2
            assert sorted(i for g in groups for i in g) == list(range(width))
            assert all(list(g) == sorted(g) for g in groups)
            padded = max(lengths) * width
            best = max(
                sum(n <= cutoff for n in lengths) * (max(lengths) - cutoff)
                for cutoff in set(lengths)
            )
            actual = sum(len(g) * max(lengths[i] for i in g) for g in groups)
            assert padded - actual == (best if best >= max(1024, padded / 4) else 0)


def test_close_wakes_queued_rows_and_rejects_later_calls():
    runtime = worker(2)
    queue = runtime.batcher
    queue.window_seconds = 30
    with ThreadPoolExecutor(1) as pool:
        pending = pool.submit(runtime.complete, request("one"))
        with queue.ready:
            assert queue.ready.wait_for(lambda: bool(queue.queue), timeout=3)
        runtime.close()
        runtime.close()
        with pytest.raises(HTTPException) as error:
            pending.result(timeout=2)
        assert error.value.status_code == 503
    runtime._inputs = lambda req: pytest.fail("retired worker saw a new request")
    with pytest.raises(HTTPException) as error:
        runtime.complete(request("two"))
    assert error.value.status_code == 503
    assert not queue.queue and not runtime.calls


@pytest.mark.parametrize("change", ["close", "replace", "shorten"])
def test_lease_changes_during_generation_discard_all_claimed_rows(change):
    runtime = worker(2)
    original = runtime._generate
    runtime.batcher.window_seconds = 5

    def generate(*args, **kwargs):
        outputs = original(*args, **kwargs)
        if change == "close":
            runtime.close()
        elif change == "replace":
            runtime.model = object()
        else:
            runtime.lease_deadline = time.monotonic() - 1
        return outputs

    runtime._generate = generate
    status = 504 if change == "shorten" else 503
    assert together(runtime, [request("one"), request("two")]) == [status, status]
    assert runtime.calls == [2] and not runtime.batcher.running and not runtime.batcher.queue


def test_other_worker_cannot_close_fixed_batch():
    first, other = worker(2), worker(2)
    other.batcher = first.batcher
    with pytest.raises(HTTPException) as error:
        other.close()
    assert error.value.status_code == 503
    first.batcher.window_seconds = 0
    assert first.complete(request("ok"))["text"] == "ok"
