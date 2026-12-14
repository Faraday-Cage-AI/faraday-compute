"""Exercise Qwen3 prefill and greedy decoding without downloading any weights."""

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


def test_only_exact_eligible_token_prefixes_in_one_invocation(worker):
    def prefix(rows):
        return worker._shared_prefix(rows, [r["input_ids"].shape[-1] for r in rows])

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


def test_independently_queued_requests_do_not_share_a_prefix(worker, monkeypatch):
    worker.limits.reuse_batch_prefix = True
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
