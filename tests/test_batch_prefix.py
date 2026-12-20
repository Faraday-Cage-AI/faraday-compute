"""Exercise mixed Qwen3 and Llama batches without downloading any weights."""

import threading
import time
from types import SimpleNamespace

import pytest
from fastapi import HTTPException

from faraday_compute.trained_serving import ServingLimits, ServingRequest, TrainedModel


@pytest.fixture(params=["eager", "sdpa"])
def worker(offline_model_kernels, request):
    import torch
    from transformers import Qwen3Config, Qwen3ForCausalLM

    config = Qwen3Config(
        vocab_size=64,
        hidden_size=32,
        head_dim=8,
        intermediate_size=64,
        num_hidden_layers=2,
        num_attention_heads=4,
        num_key_value_heads=2,
        max_position_embeddings=256,
        pad_token_id=0,
        eos_token_id=None,
        attn_implementation=request.param,
        use_cache=True,
    )
    with torch.random.fork_rng(devices=[]):
        torch.manual_seed(246)
        model = Qwen3ForCausalLM(config).eval()
    runtime = object.__new__(TrainedModel)
    runtime.torch = torch
    runtime.model = model
    runtime.context_limit = 256
    runtime.tokenizer = SimpleNamespace(
        pad_token_id=0, decode=lambda ids, **_: " ".join(map(str, ids))
    )
    runtime.limits = ServingLimits(
        model="pilot",
        expires_at=int(time.time()) + 120,
        max_input_tokens=240,
        max_output_tokens=4,
        evaluation_batch_size=8,
        serving_attention=request.param,
    )
    runtime.lease_deadline = time.monotonic() + 120
    runtime.used = 0
    runtime.lock = threading.Lock()
    runtime.tokenizer_lock = threading.Lock()

    def inputs(req):
        ids = torch.tensor([[int(s) for s in req.messages[0].content.split()]])
        return {"input_ids": ids, "attention_mask": torch.ones_like(ids)}

    runtime._inputs = inputs
    return runtime


def group(prefix=160, tails=("3", "4 5", "6 7 8", "9 10 11 12")):
    return [
        ServingRequest(model="pilot", messages=[{"role": "user", "content": "2 " * prefix + s}])
        for s in tails
    ]


@pytest.mark.parametrize(
    ("requests", "shared", "remaining"),
    [
        (group(), 160, 4),
        (group(tails=("3 4",) * 4), 161, 1),
        (group(tails=("3", "3 4", "3 4 5", "3 6 5")), 160, 3),
    ],
)
def test_one_shared_prefill_keeps_each_suffix_answer_usage_and_order(
    worker, requests, shared, remaining
):
    shapes = []

    def inspect_batch(module, args, kwargs):
        shapes.append(tuple(kwargs["input_ids"].shape))

    hook = worker.model.model.register_forward_pre_hook(inspect_batch, with_kwargs=True)
    baseline = worker.evaluate_batch(requests, reuse_prefix=True)
    assert shapes[0] == (4, shared + remaining)
    worker.limits.reuse_batch_prefix = True
    for _ in range(2):
        shapes.clear()
        result = worker.evaluate_batch(requests, reuse_prefix=True)
        assert shapes[:2] == [(1, shared), (4, remaining)]
        assert [r["choices"] for r in result] == [b["choices"] for b in baseline]
        assert [r["usage"] for r in result] == [b["usage"] for b in baseline]
        assert len({r["id"] for r in result}) == 4
    assert worker.used == 12
    hook.remove()


@pytest.mark.parametrize("mode", [True, "aligned"])
def test_worker_requires_both_flags_for_mixed_batches(mode):
    with pytest.raises(ValueError, match="Mixed prefixes require"):
        ServingLimits(model="pilot", expires_at=1, reuse_mixed_prefixes=mode)


@pytest.mark.parametrize("mode", [0, 1, "true", "false", "variable", None])
def test_invalid_mixed_batch_mode_rejected(mode):
    with pytest.raises(ValueError):
        ServingLimits(
            model="pilot", expires_at=1, reuse_batch_prefix=True, reuse_mixed_prefixes=mode
        )


def test_only_exact_eligible_token_prefixes_in_one_invocation(worker):
    def prefix(rows):
        plan = worker._shared_prefix(rows, [r["input_ids"].shape[-1] for r in rows])
        return plan.width if plan else 0

    rows = [worker._inputs(q) for q in group()]
    assert prefix(rows) == 160
    assert prefix(rows[:3]) == 0
    assert prefix([worker._inputs(q) for q in group(149)]) == 0
    assert prefix([worker._inputs(q) for q in group(64)] * 2) == 64
    rows[-1]["input_ids"][0, 9] = 7
    assert prefix(rows) == 0
    rows[-1]["input_ids"][0, 9] = 2
    rows[0]["attention_mask"][0, 25] = 0
    assert prefix(rows) == 0
    rows[0]["attention_mask"][0, 25] = 1
    rows[1]["token_type_ids"] = rows[1]["attention_mask"]
    assert prefix(rows) == 0
    rows[1].pop("token_type_ids")
    worker.model.generation_config.use_cache = False
    assert prefix(rows) == 0
    worker.model.generation_config.use_cache = True
    worker.model.generation_config.no_repeat_ngram_size = 2
    assert prefix(rows) == 0
    worker.model.generation_config.no_repeat_ngram_size = None
    worker.model.config.layer_types[0] = "sliding_attention"
    assert prefix(rows) == 0


@pytest.mark.parametrize("mode", [True, "aligned"])
def test_independently_queued_requests_do_not_share_a_prefix(worker, monkeypatch, mode):
    worker.limits.reuse_batch_prefix = True
    worker.limits.reuse_mixed_prefixes = mode
    monkeypatch.setattr(worker, "_shared_prefix", lambda *_: pytest.fail("Shared between callers"))
    requests = group()
    rows = [worker._inputs(q) for q in requests]
    assert len(worker._generate(requests, prepared=rows)) == 4
    assert len(worker.evaluate_batch(requests)) == 4


def test_mixed_early_stops_preserve_per_row_token_accounting(worker):
    requests = group()
    # Pick a real first token from this seeded model, then let that row stop
    # while other rows keep decoding. Padding after EOS must never be billed.
    probe = worker.evaluate_batch(requests)
    first = [int(row["choices"][0]["message"]["content"].split()[0]) for row in probe]
    assert len(set(first)) > 1
    worker.model.generation_config.eos_token_id = first[0]
    expected = worker.evaluate_batch(requests)
    worker.limits.reuse_batch_prefix = True
    result = worker.evaluate_batch(requests, reuse_prefix=True)
    assert [r["choices"] for r in result] == [r["choices"] for r in expected]
    assert [r["usage"] for r in result] == [r["usage"] for r in expected]
    assert result[0]["usage"]["completion_tokens"] == 1
    assert result[0]["choices"][0]["finish_reason"] == "stop"
    assert any(r["usage"]["completion_tokens"] > 1 for r in result[1:])


def test_failure_during_prefill_consumes_allowance_without_replaying(worker, monkeypatch):
    worker.limits.reuse_batch_prefix = True
    worker.limits.max_requests = 4
    calls = []

    def broken(*args, **kwargs):
        calls.append(tuple(kwargs["input_ids"].shape))
        raise RuntimeError("failed prefill")

    monkeypatch.setattr(worker.model.model, "forward", broken)
    with pytest.raises(RuntimeError, match="failed prefill"):
        worker.evaluate_batch(group(), reuse_prefix=True)
    with pytest.raises(HTTPException) as caught:
        worker.evaluate_batch(group(), reuse_prefix=True)
    assert caught.value.status_code == 429 and worker.used == 4
    assert calls == [(1, 160)] and not worker.lock.locked()


@pytest.fixture(params=["qwen3", "llama", "llama3"])
def mixed_worker(worker, request):
    variant = request.param
    if variant != "qwen3":
        from transformers import LlamaConfig, LlamaForCausalLM

        rope = {"rope_type": "default"}
        if variant == "llama3":
            rope = {
                "rope_type": "llama3",
                "factor": 8.0,
                "high_freq_factor": 4.0,
                "low_freq_factor": 1.0,
                "original_max_position_embeddings": 128,
            }
        config = LlamaConfig(
            vocab_size=64,
            hidden_size=32,
            head_dim=8,
            intermediate_size=64,
            num_hidden_layers=2,
            num_attention_heads=4,
            num_key_value_heads=2,
            max_position_embeddings=256,
            pad_token_id=0,
            eos_token_id=None,
            attn_implementation=worker.limits.serving_attention,
            rope_parameters=rope,
            use_cache=True,
        )
        with worker.torch.random.fork_rng(devices=[]):
            worker.torch.manual_seed(251)
            worker.model = LlamaForCausalLM(config).eval()
    return worker


def test_interleaved_prefixes_and_singletons_share_one_decode(mixed_worker):
    worker = mixed_worker

    # One unique row, two repeated groups. The first row's prefix must not
    # leak into either of the other groups. The second pass changes all suffixes.
    requests = []
    for i, prefix in enumerate([7, 2, 7, 3, 2, 7, 2, 2]):
        text = f"{prefix} " * 160 + f"{i + 11} " * (i + 1)
        requests.append(ServingRequest(model="pilot", messages=[{"role": "user", "content": text}]))
    worker.limits.reuse_batch_prefix = True
    rows = [worker._inputs(q) for q in requests]
    assert worker._shared_prefix(rows, [r["input_ids"].shape[-1] for r in rows]) is None
    worker.limits.reuse_mixed_prefixes = True
    shapes = []

    def inspect_inputs(module, args, kwargs):
        shapes.append(tuple(kwargs["input_ids"].shape))

    worker.model.model.register_forward_pre_hook(inspect_inputs, with_kwargs=True)
    for turn in range(2):
        if turn:
            for row in requests:
                row.messages[0].content += "23"
            requests.reverse()
        expected = worker.evaluate_batch(requests)
        shapes.clear()
        actual = worker.evaluate_batch(requests, reuse_prefix=True)
        assert shapes[:2] == [(3, 160), (8, 8 + turn)]
        assert [r["choices"] for r in actual] == [r["choices"] for r in expected]
        assert [r["usage"] for r in actual] == [r["usage"] for r in expected]
        assert len({row["id"] for row in actual}) == len(actual)
    assert worker.used == 32


def test_short_prompt_keeps_its_last_token_and_does_not_block_the_long_groups(mixed_worker):
    worker = mixed_worker
    worker.limits.reuse_batch_prefix = True
    worker.limits.reuse_mixed_prefixes = "aligned"
    # One single-token input, two instructions of different lengths, and an
    # unrelated singleton. Zero is a valid token as well as the padding ID.
    prompts = [[0], [7] * 50]
    for i in range(3):
        prompts.extend(([2] * 160 + [i + 10] * 6, [3] * 112 + [i + 20] * 6))
    requests = [
        ServingRequest(model="pilot", messages=[{"role": "user", "content": " ".join(map(str, p))}])
        for p in prompts
    ]
    shapes = []
    masks = []

    def capture(_, args, kwargs):
        shapes.append(tuple(kwargs["input_ids"].shape))
        if len(shapes) == 2:
            masks.extend(kwargs["attention_mask"].tolist())

    for turn in range(2):
        if turn:
            requests.reverse()
            prompts.reverse()
        baseline = worker.evaluate_batch(requests)
        rows = [worker._inputs(r) for r in requests]
        lengths = list(map(len, prompts))
        worker.limits.reuse_mixed_prefixes = True
        assert worker._shared_prefix(rows, lengths) is None
        worker.limits.reuse_mixed_prefixes = "aligned"
        hook = worker.model.model.register_forward_pre_hook(capture, with_kwargs=True)
        shapes.clear()
        masks.clear()
        actual = worker.evaluate_batch(requests, reuse_prefix=True)
        hook.remove()
        assert shapes[:2] == [(4, 160), (8, 6)]
        assert [r["choices"] for r in actual] == [r["choices"] for r in baseline]
        assert [r["usage"] for r in actual] == [r["usage"] for r in baseline]
        for row, mask in zip(prompts, masks, strict=True):
            cut = len(row) - (6 if len(row) > 100 else 1)
            assert mask == [1] * cut + [0] * (166 - len(row)) + [1] * (len(row) - cut)


def test_expiry_during_prefill_charges_each_request_and_never_decodes(worker, monkeypatch):
    worker.limits.reuse_batch_prefix = True

    def expire(*args):
        worker.limits.expires_at = 1

    worker.model.model.register_forward_hook(expire)
    monkeypatch.setattr(worker.model, "generate", lambda **_: pytest.fail("Late decode"))
    with pytest.raises(HTTPException) as caught:
        worker.evaluate_batch(group(), reuse_prefix=True)
    assert caught.value.status_code == 504 and worker.used == 4
    assert not worker.lock.locked()


def test_short_exact_prefix_is_opt_in_and_keeps_traffic_separate(worker):
    prompts = group(prefix=30, tails=tuple(str(n) for n in range(3, 11)))
    inputs = [worker._inputs(r) for r in prompts]
    worker.limits.reuse_batch_prefix = True
    assert worker._shared_prefix(inputs, [31] * 8) is None
    worker.limits.reuse_mixed_prefixes = "short"
    plan = worker._shared_prefix(inputs, [31] * 8)
    assert plan.width == 30 and plan.sources == (0,)
    normal = worker.evaluate_batch(prompts)
    shared = worker.evaluate_batch(prompts, reuse_prefix=True)
    assert [r["choices"] for r in shared] == [r["choices"] for r in normal]
    assert [r["usage"] for r in shared] == [r["usage"] for r in normal]


def skewed_prompts():
    return group(
        prefix=0,
        tails=tuple(f"{i + 2} " * n for i, n in enumerate((12, 232, 18, 14, 213, 9, 13, 18))),
    )


def test_packed_skew_uses_shorter_prefills_without_reordering_results(mixed_worker, monkeypatch):
    worker = mixed_worker
    prompts = skewed_prompts()
    with monkeypatch.context() as patch:
        patch.setattr(
            "faraday_compute.trained_serving.prompt_groups",
            lambda lengths, maximum: (tuple(range(len(lengths))),),
        )
        baseline = worker.evaluate_batch(prompts)
    generate = worker.model.generate
    shapes = []

    def observe(**kw):
        shapes.append(tuple(kw["input_ids"].shape))
        return generate(**kw)

    monkeypatch.setattr(worker.model, "generate", observe)
    results = worker.evaluate_batch(prompts)
    assert shapes == [(6, 18), (2, 232)]
    assert [r["choices"] for r in results] == [r["choices"] for r in baseline]
    assert [r["usage"] for r in results] == [r["usage"] for r in baseline]
    assert len({r["id"] for r in results}) == 8
    assert worker.used == 16 and not worker.lock.locked()


def test_packed_skew_with_history_processor_stays_together(worker, monkeypatch):
    worker.model.generation_config.no_repeat_ngram_size = 2
    shapes = []
    generate = worker.model.generate

    def observe(**kw):
        shapes.append(tuple(kw["input_ids"].shape))
        return generate(**kw)

    monkeypatch.setattr(worker.model, "generate", observe)
    worker.evaluate_batch(skewed_prompts())
    assert shapes == [(8, 232)]


@pytest.mark.parametrize("failure", ["lease", "kernel"])
def test_split_invocation_has_one_deadline_and_charges_once(worker, monkeypatch, failure):
    prompts = skewed_prompts()
    worker.limits.max_requests = len(prompts)
    generate = worker.model.generate
    calls = []

    def interrupt(**kw):
        assert worker.lock.locked() and worker.used == len(prompts)
        calls.append(tuple(kw["input_ids"].shape))
        if len(calls) == 2:
            raise RuntimeError("second group failed")
        answers = generate(**kw)
        if failure == "lease":
            worker.limits.expires_at = 1
        return answers

    monkeypatch.setattr(worker.model, "generate", interrupt)
    with pytest.raises(HTTPException if failure == "lease" else RuntimeError) as exc:
        worker.evaluate_batch(prompts)
    if failure == "lease":
        assert exc.value.status_code == 504 and calls == [(6, 18)]
    else:
        assert calls == [(6, 18), (2, 232)]
        with pytest.raises(HTTPException) as exhausted:
            worker.evaluate_batch(prompts)
        assert exhausted.value.status_code == 429 and len(calls) == 2
    assert worker.used == len(prompts) and not worker.lock.locked()


def test_worker_batch_keeps_one_clock_even_when_split(worker, monkeypatch):
    from fastapi.testclient import TestClient

    from faraday_compute.sagemaker_worker import application

    clock = SimpleNamespace(now=100.0, time=time.time)
    clock.monotonic = lambda: clock.now
    monkeypatch.setattr("faraday_compute.trained_serving.time", clock)
    worker.lease_deadline = 200.0
    worker.limits.generation_timeout_seconds = 3
    actual = worker.model.generate
    timeouts = []

    def timed(**kwargs):
        timeouts.append(kwargs["max_time"])
        if len(timeouts) > 1:
            raise RuntimeError("private test failure")
        out = actual(**kwargs)
        clock.now += 2.5
        return out

    monkeypatch.setattr(worker.model, "generate", timed)
    cases = [
        {"id": f"{i:032x}", "request": r.model_dump(mode="json")}
        for i, r in enumerate(skewed_prompts())
    ]
    with TestClient(application(worker)) as client:
        failed = client.post("/invocations", json={"cases": cases})
    assert failed.status_code == 503 and "results" not in failed.json()
    assert "private test failure" not in failed.text
    assert timeouts == [3.0, 0.5] and worker.used == 8 and not worker.lock.locked()


def test_packed_split_never_bypasses_original_token_bound(worker, monkeypatch):
    monkeypatch.setattr("faraday_compute.trained_serving.MAX_PADDED_TOKENS", 1600)
    with pytest.raises(HTTPException) as error:
        worker.evaluate_batch(skewed_prompts())
    assert error.value.status_code == 422 and worker.used == 0 and not worker.lock.locked()


def test_packed_split_supports_a_long_singleton_in_first_position(worker, monkeypatch):
    requests = group(prefix=0, tails=("2 " * 230, *(str(i) for i in range(3, 10))))
    with monkeypatch.context() as patch:
        patch.setattr(worker, "_can_repad", lambda rows: False)
        expected = worker.evaluate_batch(requests)
    worker.model.generation_config.eos_token_id = int(
        expected[0]["choices"][0]["message"]["content"].split()[0]
    )
    with monkeypatch.context() as patch:
        patch.setattr(worker, "_can_repad", lambda rows: False)
        expected = worker.evaluate_batch(requests)
    actual = worker.evaluate_batch(requests)
    assert actual[0]["usage"]["completion_tokens"] == 1
    assert actual[0]["choices"][0]["finish_reason"] == "stop"
    assert [x["choices"] for x in actual] == [x["choices"] for x in expected]
    assert [x["usage"] for x in actual] == [x["usage"] for x in expected]


@pytest.mark.parametrize("mixed", [False, True])
@pytest.mark.parametrize("long_first", [False, True])
def test_prefill_once_then_split_only_the_suffix(mixed_worker, monkeypatch, mixed, long_first):
    worker = mixed_worker
    worker.limits.reuse_batch_prefix = True
    worker.limits.reuse_mixed_prefixes = "short"
    # One long outlier, two source prefixes. The outlier's owner can differ
    # from the first short row's and the initial request order must survive.
    requests = group(
        prefix=0,
        tails=tuple(
            f"{2 + (i % 2 if mixed else 0)} " * 30 + f"{i + 4} " * (200 if i == 3 else i + 1)
            for i in range(8)
        ),
    )
    if long_first:
        requests.insert(0, requests.pop(3))
    with monkeypatch.context() as patch:
        patch.setattr(
            "faraday_compute.trained_serving.prompt_groups", lambda *_: (tuple(range(8)),)
        )
        expected = worker.evaluate_batch(requests, reuse_prefix=True)
    generate = worker.model.generate
    shapes, prefixes = [], []

    def observe(**kw):
        shapes.append((tuple(kw["input_ids"].shape), kw["cache"].get_seq_length()))
        return generate(**kw)

    def count(model, args, kw):
        if kw.get("cache") is None:
            prefixes.append(tuple(kw["input_ids"].shape))

    worker.model.model.register_forward_pre_hook(count, with_kwargs=True)
    monkeypatch.setattr(worker.model, "generate", observe)
    results = worker.evaluate_batch(requests, reuse_prefix=True)
    assert prefixes == [(2 if mixed else 1, 30)]
    expected_shapes = [((7, 38), 30), ((1, 230), 30)]
    assert shapes == (expected_shapes[::-1] if long_first else expected_shapes)
    assert [r["choices"] for r in results] == [r["choices"] for r in expected]
    assert [r["usage"] for r in results] == [r["usage"] for r in expected]
    assert worker.used == 16 and not worker.lock.locked()


def test_internal_prefix_gaps_never_change_width(worker, monkeypatch):
    # A single-token row plus a long outlier would normally justify a split.
    # The aligned plan uses padding within the cache and must stay intact.
    requests = group(
        prefix=0,
        tails=("7", "3 " * 239, *("2 " * 90 + str(i) for i in range(8, 14))),
    )
    worker.limits.reuse_batch_prefix = True
    worker.limits.reuse_mixed_prefixes = "aligned"
    rows = [worker._inputs(q) for q in requests]
    sizes = [row["input_ids"].shape[-1] for row in rows]
    from faraday_compute.inference_capacity import prompt_groups

    assert len(prompt_groups(sizes, 4)) == 2
    assert worker._shared_prefix(rows, sizes).cuts
    monkeypatch.setattr(
        "faraday_compute.trained_serving.prompt_groups",
        lambda *_: pytest.fail("A padded prefix cannot be split"),
    )
    assert len(worker.evaluate_batch(requests, reuse_prefix=True)) == 8


def test_frozen_order_adapter_preserves_absolute_positions_and_cache(worker, monkeypatch):
    """Exercise real Qwen attention on CPU with uneven suffix lengths and repeated calls."""
    from pathlib import Path

    from peft import LoraConfig, get_peft_model

    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[1]))
    from deploy.qualification.replica import inference_kernels

    torch = worker.torch
    with torch.random.fork_rng(devices=[]):
        torch.manual_seed(147)
        net = get_peft_model(
            worker.model,
            LoraConfig(
                task_type="CAUSAL_LM",
                r=2,
                lora_alpha=2,
                target_modules=["q_proj", "v_proj"],
                init_lora_weights=False,
            ),
        ).eval()
    tok = SimpleNamespace(
        pad_token_id=0,
        encode=lambda label, **_: [4 if label == "ship" else 7],
        apply_chat_template=lambda messages, **_: list(map(int, messages[0]["content"].split())),
    )
    common = "1 2 3 4 5 6 7 8 "
    prompts = [common + last for last in ("9", "10 11", "12 13 14", "15 16 17 18")] * 4
    reference, candidate = inference_kernels(net, tok, prompts)
    assert reference is not candidate
    shapes = []
    vectors = []

    def record(_, args, kwargs, result):
        vectors.append(result.last_hidden_state[:, -1, :].clone())

    decoder = net.get_base_model().model
    mlp = decoder.layers[0].mlp

    def width(_, args):
        shapes.append(args[0].shape[1])

    with (
        decoder.register_forward_hook(record, with_kwargs=True),
        mlp.register_forward_pre_hook(width),
    ):
        # A default zero-B adapter would make a lost adapter indistinguishable from success.
        with net.disable_adapter():
            reference(prompts)
        reference(prompts)
        assert not torch.allclose(vectors[-2], vectors[-1])
        for group, lengths in [
            (prompts, [12, 12, 4]),
            (prompts[::-1], [12, 4]),
            (["31 32"] * 16, [2, 2]),
            ([common + "20 21"] * 16, [10, 10]),
            (prompts[:4], [12, 12]),
            ([row.replace("1 ", "2 ", 1) for row in prompts], [12, 12]),
            (prompts, [12, 4]),
        ]:
            shapes.clear()
            expected = reference(group)[0]
            original = vectors[-1]
            assert expected == candidate(group)[0]
            assert shapes == lengths
            torch.testing.assert_close(original, vectors[-1], atol=2e-5, rtol=2e-5)

        def interrupt(*args):
            raise RuntimeError("interrupted")

        with (
            mlp.register_forward_pre_hook(interrupt),
            pytest.raises(RuntimeError, match="interrupted"),
        ):
            candidate(prompts)
        shapes.clear()
        reference(prompts)
        assert shapes == [12]
