"""Exercise rolling admission with real local attention and controlled interleavings."""

import queue
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from types import SimpleNamespace

import pytest
from fastapi import HTTPException

from faraday_compute import continuous_inference as cb
from faraday_compute.trained_serving import ServingLimits, ServingRequest, TrainedModel


def request(text="4 5 6", limit=4):
    return ServingRequest(
        model="pilot", messages=[{"role": "user", "content": text}], max_tokens=limit
    )


def settings(**updates):
    params = dict(
        model="pilot",
        expires_at=int(time.time()) + 120,
        max_input_tokens=96,
        max_output_tokens=32,
        inference_batch_size=2,
        evaluation_batch_size=2,
        continuous_batching=True,
        serving_attention="sdpa",
    )
    return ServingLimits.model_validate(params | updates)


def runtime():
    w = object.__new__(TrainedModel)
    w.lock = threading.Lock()
    w.tokenizer_lock = threading.Lock()
    w.used = 0
    w.limits = settings()
    w.lease_deadline = time.monotonic() + 120
    w.context_limit = 128
    w.batcher = None
    w.tokenizer = SimpleNamespace(pad_token_id=0, decode=lambda ids, **_: " ".join(map(str, ids)))
    return w


def test_invalid_profiles():
    for params in [
        {"serving_attention": "eager"},
        {"inference_batch_size": 1},
        {"serving_precision": "int4"},
        {"continuous_batching": "true"},
        {"continuous_batching": False, "continuous_page_admission": True},
        {"continuous_page_admission": "true"},
    ]:
        with pytest.raises(ValueError):
            settings(**params)


class Controlled:
    def __init__(self):
        self.sent = queue.Queue()
        self.ready = queue.Queue()
        self.stopped = False
        self.cancelled = []

    def is_running(self):
        return not self.stopped

    def add_request(self, prompt, request_id, max_new_tokens):
        self.sent.put((request_id, prompt, max_new_tokens))
        return request_id

    def get_result(self, timeout):
        try:
            return self.ready.get(timeout=timeout)
        except queue.Empty:
            return None

    def finish(self, work, tokens, **updates):
        key, prompt, _ = work
        kwargs = dict(
            request_id=key,
            prompt_ids=prompt,
            generated_tokens=tokens,
            status=SimpleNamespace(name="FINISHED"),
            error=None,
        )
        self.ready.put(SimpleNamespace(**(kwargs | updates)))

    def cancel_request(self, key):
        self.cancelled.append(key)

    def stop(self, *, hard_stop):
        assert hard_stop
        self.stopped = True


@pytest.fixture
def controlled(monkeypatch):
    w = runtime()
    w.limits.generation_timeout_seconds = 3
    w._can_repad = lambda rows: True
    w.model = SimpleNamespace(generation_config=SimpleNamespace(eos_token_id=[8, 9]))
    w.batcher = cb.ContinuousBatcher(2, owner=w)

    class IDs:
        def __init__(self, values):
            self.values = values
            self.shape = (1, len(values))

        def __getitem__(self, index):
            assert index == 0
            return SimpleNamespace(tolist=lambda: self.values)

    w._inputs = lambda req: {"input_ids": IDs(list(map(int, req.messages[0].content.split())))}
    engine = Controlled()
    monkeypatch.setattr(cb, "_start", lambda runtime, width: engine)
    yield w, engine
    w.close()
    assert not w.lock.locked()


def test_foreign_worker_cannot_use_or_stop_a_warm_queue(controlled):
    from copy import copy

    w, engine = controlled
    # Even a shallow copy with the same artifacts, locks and model ID is a
    # different worker. It must never tokenize against the first worker.
    foreign = copy(w)
    foreign._inputs = lambda req: pytest.fail("foreign prompt reached tokenization")
    with ThreadPoolExecutor(1) as pool:
        own = pool.submit(w.complete, request())
        original = engine.sent.get(timeout=2)
        for action in (lambda: foreign.complete(request()), foreign.close):
            with pytest.raises(HTTPException) as denied:
                action()
            assert denied.value.status_code == 503
        assert engine.sent.empty() and not engine.stopped and w.used == 1
        engine.finish(original, [7])
        assert own.result(2)["choices"][0]["message"]["content"] == "7"
    with pytest.raises(HTTPException) as denied:
        foreign.complete(request())
    assert denied.value.status_code == 503 and engine.sent.empty() and w.used == 1


@pytest.mark.parametrize("field", ["model", "tokenizer", "limits", "lease_deadline"])
def test_worker_replacement_requires_a_new_queue(controlled, field):
    w, engine = controlled
    replacement = {
        "limits": w.limits.model_copy(),
        "lease_deadline": w.lease_deadline + 5,
    }.get(field, object())
    setattr(w, field, replacement)
    with pytest.raises(HTTPException) as denied:
        w.complete(request())
    assert denied.value.status_code == 503 and not w.used and engine.sent.empty()


def test_page_admission_uses_prompt_and_reserved_output(controlled, monkeypatch):
    w, engine = controlled
    monkeypatch.setattr(cb, "MAX_PADDED_TOKENS", 256)
    with pytest.raises(ValueError, match="cache"):
        cb.ContinuousBatcher(4, owner=w)
    w.limits = settings(inference_batch_size=4, continuous_page_admission=True)
    w.batcher = cb.ContinuousBatcher(4, owner=w)
    assert w.batcher._capacity == 8
    with ThreadPoolExecutor(4) as pool:
        # 4 + 3 + 1 pages. Every caller retains its whole output reserve.
        running = []
        for length, limit in [(96, 32), (64, 1), (31, 1)]:
            result = pool.submit(w.complete, request("4 " * length, limit))
            running.append((result, engine.sent.get(timeout=2)))
        w.limits.generation_timeout_seconds = 0.1
        with pytest.raises(HTTPException) as timed_out:
            w.complete(request("2", 1))
        assert timed_out.value.status_code == 504 and not engine.cancelled
        assert w.used == 3 and engine.sent.empty() and not w.batcher._waiting
        w.limits.generation_timeout_seconds = 3
        next_row = pool.submit(w.complete, request("1 " * 32, 1))
        with pytest.raises(queue.Empty):
            engine.sent.get(timeout=0.05)
        result, second = running.pop(1)
        engine.finish(second, [6])
        assert result.result(2)["usage"]["prompt_tokens"] == 64
        running.append((next_row, engine.sent.get(timeout=2)))
        for result, submitted in running:
            engine.finish(submitted, [7])
            assert result.result(2)["usage"]["completion_tokens"] == 1
    assert w.used == 4 and not w.batcher._pending and not w.lock.locked()


def test_reuse_short_slot_during_long_request(controlled):
    w, engine = controlled
    with ThreadPoolExecutor(3) as pool:
        first = pool.submit(w.complete, request("1 2", 20))
        a = engine.sent.get(timeout=2)
        second = pool.submit(w.complete, request("1 2", 2))
        b = engine.sent.get(timeout=2)
        assert a[0] != b[0] and a[2] == 20 and b[2] == 2
        with pytest.raises(HTTPException) as busy:
            w.complete(request())
        assert busy.value.status_code == 429
        with pytest.raises(HTTPException) as packed:
            w.evaluate_batch([request(), request()])
        assert packed.value.status_code == 429
        engine.finish(b, [7, 8])
        assert second.result(2)["choices"][0]["message"]["content"] == "7 8"
        third = pool.submit(w.complete, request("4", 1))
        c = engine.sent.get(timeout=2)
        assert not first.done()
        engine.finish(c, [5])
        assert third.result(2)["usage"] == {
            "prompt_tokens": 1,
            "completion_tokens": 1,
            "total_tokens": 2,
        }
        engine.finish(a, [3, 9])
        assert first.result(2)["choices"][0]["finish_reason"] == "stop"
    assert w.used == 3 and engine.sent.empty()
    w.close()
    assert engine.stopped


@pytest.mark.parametrize("corrupt", ["wrong_prompt", "too_many", "error", "stopped"])
def test_failure_is_private_and_does_not_retry(controlled, corrupt):
    w, engine = controlled
    with ThreadPoolExecutor(1) as pool:
        one = pool.submit(w.complete, request())
        case = engine.sent.get(timeout=2)
        if corrupt == "stopped":
            engine.stopped = True
        elif corrupt == "wrong_prompt":
            engine.finish(case, [1], prompt_ids=[23])
        elif corrupt == "error":
            engine.finish(case, [1], error="private content")
        else:
            engine.finish(case, [1] * 5)
        with pytest.raises(HTTPException) as error:
            one.result(2)
        assert error.value.status_code == 503 and "private" not in error.value.detail
    assert w.used == 1 and engine.sent.empty() and engine.stopped


def test_expiry_cancels_only_its_owner(controlled):
    w, engine = controlled
    w.limits.generation_timeout_seconds = 0.25
    with ThreadPoolExecutor(2) as pool:
        first = pool.submit(w.complete, request())
        a = engine.sent.get(timeout=2)
        w.limits.generation_timeout_seconds = 3
        second = pool.submit(w.complete, request())
        b = engine.sent.get(timeout=2)
        with pytest.raises(HTTPException) as error:
            first.result(2)
        assert error.value.status_code == 504
        assert engine.cancelled == [a[0]]
        engine.finish(a, [9])
        engine.finish(b, [6])
        assert second.result(2)["choices"][0]["message"]["content"] == "6"
    assert w.used == 2 and engine.stopped


def test_admission_failure_does_not_charge(controlled):
    w, engine = controlled
    with pytest.raises(HTTPException) as error:
        w.complete(request("3 " * 110))
    assert error.value.status_code == 422 and w.used == 0
    w.used = w.limits.max_requests
    with pytest.raises(HTTPException) as error:
        w.complete(request())
    assert error.value.status_code == 429 and engine.sent.empty()
    assert w.used == w.limits.max_requests


def tiny_worker(family):
    import torch
    from transformers import LlamaConfig, LlamaForCausalLM, Qwen3Config, Qwen3ForCausalLM

    config, model = (
        (LlamaConfig, LlamaForCausalLM) if family == "llama" else (Qwen3Config, Qwen3ForCausalLM)
    )
    w = runtime()
    w.torch = torch
    with torch.random.fork_rng(devices=[]):
        torch.manual_seed(40)
        w.model = model(
            config(
                vocab_size=64,
                hidden_size=32,
                head_dim=8,
                intermediate_size=64,
                num_hidden_layers=2,
                num_attention_heads=4,
                num_key_value_heads=2,
                max_position_embeddings=256,
                pad_token_id=0,
                eos_token_id=63,
                attn_implementation="sdpa",
                use_cache=True,
            )
        ).eval()

    def inputs(req):
        ids = torch.tensor([[int(s) for s in req.messages[0].content.split()]])
        return {"input_ids": ids, "attention_mask": torch.ones_like(ids)}

    w._inputs = inputs
    return w


@pytest.mark.parametrize("family", ["llama", "qwen3"])
def test_real_paged_generation_matches_greedy(offline_model_kernels, family):
    w = tiny_worker(family)
    w.batcher = cb.ContinuousBatcher(2, owner=w)
    cases = [request("3 4 5", 8), request("3 6 7 8 9", 4)]
    try:

        def key(r):
            return r["usage"], r["choices"]

        baseline = [key(w._generate([req])[0]) for req in cases]
        with ThreadPoolExecutor(2) as pool:
            results = list(pool.map(w.complete, cases * 4))
        assert [key(resp) for resp in results] == baseline * 4
        manager = w.batcher._manager
        assert manager.is_running() and not manager.continuous_batching_config.allow_block_sharing
        assert w.used == 10
        assert len(w.evaluate_batch([cases[0]] * 2)) == 2
        assert not manager.is_running()
        assert key(w.complete(cases[0])) == baseline[0]
    finally:
        w.close()
    assert not w.lock.locked()


def test_real_decoder_refills_under_page_pressure(offline_model_kernels, monkeypatch):
    w = tiny_worker("qwen3")
    monkeypatch.setattr(cb, "MAX_PADDED_TOKENS", 256)
    w.limits = settings(inference_batch_size=3, continuous_page_admission=True)
    cases = [request("3 4 5 " * 32, 8)] * 3
    expected = w._generate([cases[0]])[0]["choices"]
    batch = w.batcher = cb.ContinuousBatcher(3, owner=w)
    # Delay only delivery. Real attention, allocation, scheduling and decoding
    # run normally. The third caller must wait for a four-page reservation.
    deliver = threading.Event()
    waiting = threading.Event()
    try:
        engine = batch._manager = cb._start(w, 3)
        assert engine.continuous_batching_config.num_blocks == 8
        read = engine.get_result
        wait = batch._ready.wait

        def delayed_read(*args, **kwargs):
            assert deliver.wait(10)
            return read(*args, **kwargs)

        def observe_wait(timeout):
            if batch._waiting:
                waiting.set()
            return wait(timeout)

        monkeypatch.setattr(engine, "get_result", delayed_read)
        monkeypatch.setattr(batch._ready, "wait", observe_wait)
        with ThreadPoolExecutor(3) as pool:
            calls = [pool.submit(w.complete, case) for case in cases]
            try:
                assert waiting.wait(8)
                with batch._ready:
                    assert len(batch._pending) == 2 and len(batch._waiting) == 1
                    assert sum(row.pages for row in batch._pending.values()) == 8
                    assert w.used == 3
            finally:
                deliver.set()
            assert [call.result(15)["choices"] for call in calls] == [expected] * 3
        assert w.used == 4 and not batch._waiting and not batch._pending
    finally:
        w.close()


def test_sustained_window_counts_errors_and_truncated_answers():
    from faraday_compute.efficiency.continuous import run_window, summarize

    w = runtime()
    w.batcher = SimpleNamespace(width=2)

    def answer(req):
        value = req.messages[0].content
        if value == "error":
            raise HTTPException(429, "private")
        return {
            "choices": [
                {
                    "finish_reason": "length" if value == "cut" else "stop",
                    "message": {"content": "hold"},
                }
            ],
            "usage": {"prompt_tokens": 4, "completion_tokens": 2},
        }

    w.complete = answer
    cases = [{"input": v, "limit": 2} for v in ("ok", "cut", "error", "wrong")]
    data = run_window(w, cases, clients=2)
    assert data["rows"][2]["error"] == 429 and "private" not in str(data)
    data.update(seconds=3.6, gpu_samples=[(1, 50), (2, 100)])
    expected = ["hold", "hold", "hold", "ship"]
    stats = summarize(data, expected, 1.5)
    assert stats["requests"] == 4 and stats["correct"] == stats["errors"] == 1
    assert stats["gpu_mean_pct"] == 75
    assert stats["warm_usd_per_1k_correct"] == pytest.approx(1.5)
    assert summarize(data, ["ship"] * 4, 1)["warm_usd_per_1k_correct"] is None
    with pytest.raises(ValueError):
        summarize(data, expected[:2], 1)
    w.used = w.limits.max_requests
    with pytest.raises(ValueError):
        run_window(w, cases, clients=2)


def test_simultaneous_worker_isolation(offline_model_kernels, record_testsuite_property):
    """Identical aliases and inputs on two real decoders must keep independent replies."""
    import statistics

    from faraday_compute.efficiency.continuous import run_window

    cases = [
        {"input": " ".join(str(2 + (j + i) % 50) for j in range(length)), "limit": limit}
        for i, length in enumerate((3, 9, 17, 31, 32, 33, 48, 65))
        for limit in (2, 5)
    ]
    repeats = 32
    clients = 4
    workers = [tiny_worker("qwen3"), tiny_worker("llama")]
    gate = threading.Barrier(2, timeout=30)

    def measure(worker):
        gate.wait()
        return run_window(worker, cases * repeats, clients=clients)

    def signature(result):
        reply = result["choices"][0]
        return (
            reply["message"]["content"],
            reply["finish_reason"],
            result["usage"]["prompt_tokens"],
            result["usage"]["completion_tokens"],
        )

    references = []
    try:
        for spare, worker in enumerate(workers):
            worker.limits = settings(
                max_requests=len(cases) * (1 + repeats) + spare,
                inference_batch_size=clients,
                continuous_page_admission=True,
            )
            references.append(
                [signature(worker.complete(request(c["input"], c["limit"]))) for c in cases]
            )
            worker.batcher = cb.ContinuousBatcher(clients, owner=worker)
        assert workers[0].limits.model == workers[1].limits.model
        assert references[0] != references[1]

        with ThreadPoolExecutor(2) as pool:
            windows = list(pool.map(measure, workers))

        for worker, baseline, window in zip(workers, references, windows, strict=True):
            rows = window["rows"]
            assert not any("error" in row for row in rows)
            actual = [(r["text"], r["finish"], r["input"], r["output"]) for r in rows]
            assert actual == baseline * repeats
            assert worker.used == len(cases) + len(rows)
            assert not worker.batcher._waiting and not worker.batcher._pending
            manager = worker.batcher._manager
            assert (
                manager.is_running() and not manager.continuous_batching_config.allow_block_sharing
            )
            times = sorted(row["latency_ms"] for row in rows)
            record_testsuite_property(
                "decoder-isolation",
                f"{worker.model.config.model_type}: {len(rows)} matched, {clients} clients, "
                f"{len(rows) / window['seconds']:.1f} requests/s, "
                f"p50 {statistics.median(times):.1f} ms, "
                f"p95 {times[(95 * len(times) - 1) // 100]:.1f} ms",
            )

        # Exhaust and close the first worker. The second still has one request remaining.
        last = request(cases[0]["input"], cases[0]["limit"])
        with pytest.raises(HTTPException) as refused:
            workers[0].complete(last)
        assert refused.value.status_code == 429
        workers[0].close()
        assert signature(workers[1].complete(last)) == references[1][0]
        assert all(w.used == w.limits.max_requests for w in workers)
    finally:
        for worker in workers:
            worker.close()
    assert all(not w.lock.locked() and w.batcher._manager is None for w in workers)


def test_close_while_result_reader_is_unlocked_discards_completion(controlled):
    w, engine = controlled
    reading, release = threading.Event(), threading.Event()
    read = engine.get_result

    def wait_for_close(timeout):
        reading.set()
        assert release.wait(4)
        return read(timeout)

    engine.get_result = wait_for_close
    with ThreadPoolExecutor(1) as pool:
        running = pool.submit(w.complete, request())
        task = engine.sent.get(timeout=2)
        try:
            assert reading.wait(2)
            w.close()
            engine.finish(task, [7])
        finally:
            release.set()
        with pytest.raises(HTTPException) as error:
            running.result(2)
    assert error.value.status_code == 503 and w.used == 1
    assert engine.stopped and not w.batcher._pending and not w.lock.locked()
    with pytest.raises(HTTPException) as error:
        w.complete(request())
    assert error.value.status_code == 503 and engine.sent.empty()


def test_recheck_worker_after_decoder_initialization(controlled, monkeypatch):
    w, engine = controlled

    def start(runtime, width):
        runtime.limits = runtime.limits.model_copy()
        return engine

    monkeypatch.setattr(cb, "_start", start)
    with pytest.raises(HTTPException) as error:
        w.complete(request())
    assert error.value.status_code == 503 and not w.used and engine.sent.empty()
    assert not w.lock.locked()


@pytest.mark.parametrize("change", ["close", "replace", "shorten"])
def test_revocation_during_response_formatting_discards_text(controlled, change):
    w, engine = controlled
    respond = w._response

    def response(tokens, size):
        result = respond(tokens, size)
        if change == "close":
            w.close()
        elif change == "replace":
            w.tokenizer = object()
        else:
            w.lease_deadline = time.monotonic() - 1
        return result

    w._response = response
    with ThreadPoolExecutor(1) as pool:
        pending = pool.submit(w.complete, request())
        engine.finish(engine.sent.get(timeout=2), [7])
        with pytest.raises(HTTPException) as error:
            pending.result(2)
    assert error.value.status_code == (504 if change == "shorten" else 503)
    assert w.used == 1 and not w.batcher._pending and not w.lock.locked()
