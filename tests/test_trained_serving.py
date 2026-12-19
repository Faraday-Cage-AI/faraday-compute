"""Actual optimizer → verified export → HTTP evaluation → governed inference.

The tiny synthetic CPU model qualifies integration, not business quality or GPU cost.
"""

import hashlib
import json
import socket
import threading
import time
from contextlib import contextmanager
from uuid import uuid4

import pytest
from fastapi import HTTPException
from fastapi.testclient import TestClient

from faraday_compute.trained_serving import ServingLimits, TrainedModel, serving_app, validate_token

TOKEN = "synthetic-candidate-token-" + "x" * 32


@contextmanager
def http_server(app):
    import uvicorn

    sock = socket.socket()
    sock.bind(("127.0.0.1", 0))
    server = uvicorn.Server(uvicorn.Config(app, access_log=False, log_level="error"))
    thread = threading.Thread(target=lambda: server.run(sockets=[sock]), daemon=True)
    thread.start()
    try:
        deadline = time.monotonic() + 10
        while not server.started and thread.is_alive() and time.monotonic() < deadline:
            time.sleep(0.01)
        assert server.started, "Candidate HTTP worker did not start"
        yield f"http://127.0.0.1:{sock.getsockname()[1]}/v1"
    finally:
        server.should_exit = True
        thread.join(10)
        sock.close()
        assert not thread.is_alive(), "Candidate HTTP worker did not stop"


@pytest.mark.parametrize("token", ["", "short", "x" * 4097, "x" * 32 + "\n", "é" * 32])
def test_candidate_credential_rejected_before_use(token):
    with pytest.raises(ValueError, match="candidate API token"):
        validate_token(token)


def test_clock_rollback_cannot_extend_a_candidate_lease(monkeypatch):
    runtime = object.__new__(TrainedModel)
    runtime.limits = ServingLimits(model="candidate", expires_at=1000)
    runtime.lease_deadline = 10
    monkeypatch.setattr("faraday_compute.trained_serving.time.time", lambda: 500)
    monkeypatch.setattr("faraday_compute.trained_serving.time.monotonic", lambda: 11)
    with pytest.raises(HTTPException) as caught:
        runtime._available()
    assert caught.value.status_code == 503


def test_real_training_export_evaluation_and_inference(
    tmp_path, settings, monkeypatch, offline_model_kernels
):
    pytest.importorskip("trl")
    import torch
    from tokenizers import Tokenizer
    from tokenizers.models import WordLevel
    from tokenizers.pre_tokenizers import Whitespace
    from transformers import GPT2Config, GPT2LMHeadModel, PreTrainedTokenizerFast, set_seed

    from faraday_compute.api import create_app
    from faraday_compute.evaluator import evaluate
    from faraday_compute.inference import InferenceService
    from faraday_compute.inference_budget import InferenceBudget
    from faraday_compute.inference_models import InferenceEndpoint
    from faraday_compute.model_snapshot import inspect_model
    from faraday_compute.training import train
    from faraday_compute.training_artifact import binding_for

    set_seed(42)
    base = tmp_path / "base"
    base.mkdir()
    words = [
        "<pad>",
        "<eos>",
        "<unk>",
        "record",
        "one",
        "two",
        "three",
        "four",
        "five",
        "six",
        "result",
        "good",
        "bad",
    ]
    raw = Tokenizer(WordLevel({word: i for i, word in enumerate(words)}, unk_token="<unk>"))
    raw.pre_tokenizer = Whitespace()
    tokenizer = PreTrainedTokenizerFast(
        tokenizer_object=raw, pad_token="<pad>", eos_token="<eos>", unk_token="<unk>"
    )
    tokenizer.save_pretrained(base)
    initial = GPT2LMHeadModel(
        GPT2Config(
            vocab_size=len(words),
            n_positions=32,
            n_embd=32,
            n_layer=1,
            n_head=2,
            bos_token_id=1,
            eos_token_id=1,
            pad_token_id=0,
        )
    )
    initial.save_pretrained(base)
    dataset = tmp_path / "train.jsonl"
    dataset.write_text(
        "".join(
            json.dumps({"prompt": f"record {word} result ", "completion": "good <eos>"}) + "\n"
            for word in ("one", "two", "three", "four")
        )
    )
    contract = {
        "tenant": "demo",
        "method": "sft",
        "base_model_path": str(base),
        "base_model_sha256": inspect_model(base)["sha256"],
        "dataset_path": str(dataset),
        "dataset_sha256": hashlib.sha256(dataset.read_bytes()).hexdigest(),
        "max_steps": 60,
        "max_length": 16,
        "lora_rank": 4,
        "learning_rate": 0.03,
        "batch_size": 4,
        "gradient_accumulation_steps": 1,
    }
    binding = binding_for(uuid4().hex, contract)
    output = tmp_path / "trained"
    report = train(
        {**contract, "output_path": str(output), "artifact_binding": binding.model_dump()}
    )
    assert report["steps"] == contract["max_steps"]
    limits = ServingLimits(
        model="candidate",
        expires_at=int(time.time()) + 300,
        max_requests=7,
        max_input_tokens=16,
        max_output_tokens=4,
    )
    runtime = TrainedModel(output, binding, report["artifact_sha256"], limits)
    assert not torch.equal(
        initial.transformer.h[0].attn.c_attn.weight,
        runtime.model.transformer.h[0].attn.c_attn.weight,
    ), "Qualification must serve actual updated weights"
    app = serving_app(runtime, TOKEN)
    body = {
        "model": "candidate",
        "messages": [{"role": "user", "content": "record five result"}],
        "max_tokens": 1,
    }
    with TestClient(app) as client:
        assert client.get("/healthz").json() == {"status": "ok"}
        assert client.get("/v1/models").status_code == 401
        assert client.post("/v1/chat/completions", json=body).status_code == 401
        client.headers["Authorization"] = "Bearer " + TOKEN
        metadata = client.get("/v1/models")
        assert metadata.headers["cache-control"] == "no-store"
        assert metadata.json()["data"][0]["model_sha256"] == report["model_sha256"]
        assert metadata.json()["data"][0]["state"] == "candidate"
        for override in ({"stream": True}, {"temperature": 1}, {"unknown": "private-canary"}):
            response = client.post("/v1/chat/completions", json={**body, **override})
            assert response.status_code == 422
            assert "private-canary" not in response.text
        assert (
            client.post("/v1/chat/completions", json={**body, "model": "other"}).status_code == 404
        )
        assert (
            client.post("/v1/chat/completions", json={**body, "max_tokens": 5}).status_code == 422
        )
        long_prompt = [{"role": "user", "content": "record " * 17}]
        assert (
            client.post("/v1/chat/completions", json={**body, "messages": long_prompt}).status_code
            == 422
        )
        runtime.lock.acquire()
        try:
            busy = client.post("/v1/chat/completions", json=body)
            assert busy.status_code == 429 and busy.headers["retry-after"] == "1"
        finally:
            runtime.lock.release()
        assert runtime.used == 0

        def broken_accelerator(**kwargs):
            raise RuntimeError("private-prompt-canary in accelerator failure")

        with monkeypatch.context() as patch:
            patch.setattr(runtime.model, "generate", broken_accelerator)
            response = client.post("/v1/chat/completions", json=body)
            assert response.status_code == 503 and "private-prompt-canary" not in response.text
        assert runtime.used == 1
        original_generate = runtime.model.generate
        runtime.limits.generation_timeout_seconds = 1

        def late_generation(**kwargs):
            result = original_generate(**kwargs)
            time.sleep(1.05)  # A slow kernel can outlive Transformers' cooperative deadline.
            return result

        with monkeypatch.context() as patch:
            patch.setattr(runtime.model, "generate", late_generation)
            response = client.post("/v1/chat/completions", json=body)
            assert response.status_code == 504 and "choices" not in response.json()
        runtime.limits.generation_timeout_seconds = 30
        assert runtime.used == 2  # Failed generations consume allowance and release the lock.

    held_out = tmp_path / "held-out.jsonl"
    held_out.write_text(
        "".join(
            json.dumps({"id": word, "input": f"record {word} result", "expected": "good"}) + "\n"
            for word in ("five", "six")
        )
    )
    original = TrainedModel.from_base(base, contract["base_model_sha256"], limits.model_copy())
    assert torch.equal(
        initial.transformer.h[0].attn.c_attn.weight,
        original.model.transformer.h[0].attn.c_attn.weight,
    )
    with http_server(serving_app(original, TOKEN)) as url:
        untuned = evaluate(
            held_out,
            hashlib.sha256(held_out.read_bytes()).hexdigest(),
            url,
            "candidate",
            TOKEN,
            min_score=1,
            max_tokens=4,
        )
    assert original.used == untuned["total"] == 2
    original.close()
    with pytest.raises(ValueError, match="Base model SHA-256 mismatch"):
        TrainedModel.from_base(base, "a" * 64, limits.model_copy())

    with http_server(app) as url:
        truncated = evaluate(
            held_out,
            hashlib.sha256(held_out.read_bytes()).hexdigest(),
            url,
            "candidate",
            TOKEN,
            min_score=1,
            max_tokens=1,
            max_samples=1,
        )
        assert not truncated["gate_passed"] and truncated["errors"] == 1
        assert truncated["tokens"]["completion"] == 1
        measured = evaluate(
            held_out,
            hashlib.sha256(held_out.read_bytes()).hexdigest(),
            url,
            "candidate",
            TOKEN,
            min_score=1,
            max_tokens=4,  # Leave room for the learned EOS, not just the answer token.
        )
        assert measured["dataset_sha256"] == untuned["dataset_sha256"]
        assert measured["score"] > untuned["score"]
        assert measured["gate_passed"] and measured["score"] == 1, measured
        assert measured["total"] == 2 and measured["tokens"]["completion"] == 4
        # A completed optimizer must never be mistaken for a passing evaluation.
        rejected = tmp_path / "rejected.jsonl"
        rejected.write_text(
            json.dumps({"id": "wrong", "input": "record six result", "expected": "bad"}) + "\n"
        )
        failed = evaluate(
            rejected,
            hashlib.sha256(rejected.read_bytes()).hexdigest(),
            url,
            "candidate",
            TOKEN,
            min_score=1,
            max_tokens=4,
        )
        assert not failed["gate_passed"] and failed["errors"] == 0 and failed["score"] == 0
        service = InferenceService(settings)
        try:
            monkeypatch.setenv("QUALIFICATION_CANDIDATE_KEY", TOKEN)
            service.budgets.create(
                InferenceBudget(
                    name="qualification",
                    project="synthetic",
                    max_usd="1",
                    reserve_per_request_usd="0.01",
                    max_concurrency=1,
                    approval_ref="Local synthetic CPU qualification; no external spend",
                )
            )
            service.register(
                InferenceEndpoint.model_validate(
                    {
                        "name": "trained-model",
                        "budget": "qualification",
                        "provider": "custom",
                        "base_url": url,
                        "model": "candidate",
                        "model_revision": report["model_sha256"],
                        "api_key_env": "QUALIFICATION_CANDIDATE_KEY",
                        "data_policy_ref": "Local synthetic qualification only",
                        "limits": {"max_requests": 1, "max_output_tokens": 4},
                        "pricing": {
                            "input_usd_per_million": 0,
                            "output_usd_per_million": 0,
                            "reviewed_on": "2026-12-09",
                            "source": "Local fixture, not a commercial price",
                        },
                    }
                )
            )
            with TestClient(create_app(settings)) as operator:
                response = operator.post(
                    "/v1/chat/completions",
                    json={**body, "model": "trained-model"},
                    headers={"Authorization": f"Bearer {settings.token}"},
                )
                assert response.status_code == 200, response.text
                completion = response.json()
            assert completion["choices"][0]["message"]["content"] == "good"
            assert completion["usage"]["completion_tokens"] == 1
            assert completion["faraday"]["status"] == "completed"
        finally:
            service.close()
    assert runtime.used == limits.max_requests
    with TestClient(app) as client:
        client.headers["Authorization"] = "Bearer " + TOKEN
        assert client.post("/v1/chat/completions", json=body).status_code == 429
        runtime.lease_deadline = time.monotonic() - 1
        assert client.get("/healthz").status_code == 503
        assert client.post("/v1/chat/completions", json=body).status_code == 503
    check_batch_worker(output, binding, report["artifact_sha256"], limits, body, monkeypatch)
    # Reloading cannot substitute modified files or a different training run.
    with pytest.raises(ValueError, match="authorized run"):
        TrainedModel(
            output,
            binding.model_copy(update={"run_id": uuid4().hex}),
            report["artifact_sha256"],
            limits,
        )
    with (output / "merged/model.safetensors").open("ab") as handle:
        handle.write(b"tampered")
    with pytest.raises(ValueError, match="files changed"):
        TrainedModel(output, binding, report["artifact_sha256"], limits)


def check_batch_worker(output, binding, digest, limits, body, monkeypatch):
    from concurrent.futures import ThreadPoolExecutor

    from faraday_compute.sagemaker_worker import application

    runtime = TrainedModel(output, binding, digest, limits.model_copy(update={"max_requests": 7}))
    prompts = ["record five result", "record six", "one"]
    requests = [
        {**body, "messages": [{"role": "user", "content": prompt}], "max_tokens": 4}
        for prompt in prompts
    ]
    cases = [{"id": uuid4().hex, "request": item} for item in requests]
    with TestClient(application(runtime)) as client:

        def batch(rows):
            return client.post("/invocations", json={"cases": rows})

        assert batch(cases).status_code == 422
        runtime.limits.evaluation_batch_size = 3
        assert batch([cases[0], cases[0]]).status_code == 422
        mixed = {"id": uuid4().hex, "request": {**requests[0], "max_tokens": 1}}
        assert batch([cases[0], mixed]).status_code == 422
        assert (
            batch([cases[0], {**mixed, "request": {**requests[0], "model": "other"}}]).status_code
            == 404
        )
        assert runtime.used == 0
        original = runtime.model.generate
        widths = []

        def capture(**kwargs):
            widths.append(kwargs["attention_mask"].sum(dim=1).tolist())
            return original(**kwargs)

        with monkeypatch.context() as patch:
            patch.setattr(runtime.model, "generate", capture)
            replies = batch(cases)
            assert replies.status_code == 200, replies.text
            assert widths == [[3, 2, 1]] and runtime.used == 3
        results = replies.json()["results"]
        assert [r["id"] for r in results] == [r["id"] for r in cases]
        for row, item in zip(results, requests, strict=True):
            single = client.post("/invocations", json=item).json()
            assert single["choices"] == row["response"]["choices"]
            assert single["usage"] == row["response"]["usage"]
        assert runtime.used == 6
        assert batch(cases).status_code == 429 and runtime.used == 6
        runtime.limits.max_requests = 9
        with monkeypatch.context() as patch:

            def fail(**kwargs):
                raise RuntimeError("private batch prompt")

            patch.setattr(runtime.model, "generate", fail)
            response = batch(cases)
            assert response.status_code == 503 and "private" not in response.text
            assert runtime.used == 9 and not runtime.lock.locked()
        runtime.lease_deadline = time.monotonic() - 1
        assert batch(cases).status_code == 503

    live = TrainedModel(
        output,
        binding,
        digest,
        limits.model_copy(update={"max_requests": 3, "inference_batch_size": 3}),
    )
    original = live.model.generate
    live.batcher.window_seconds = 1
    widths.clear()
    with TestClient(application(live)) as client, ThreadPoolExecutor(3) as pool:
        with monkeypatch.context() as patch:
            patch.setattr(live.model, "generate", capture)
            futures = [pool.submit(client.post, "/invocations", json=item) for item in requests]
            chats = [future.result(timeout=10).json() for future in futures]
            assert len(widths) == 1 and sorted(widths[0]) == [1, 2, 3]
        assert live.used == 3
        assert len({x["id"] for x in chats}) == 3
        for chat, evaluation in zip(chats, results, strict=True):
            assert chat["choices"] == evaluation["response"]["choices"]
            assert chat["usage"] == evaluation["response"]["usage"]
        assert client.post("/invocations", json=requests[0]).status_code == 429


@pytest.mark.parametrize("thinking", [None, False, True])
def test_reviewed_thinking_setting_reaches_template_without_changing_default(thinking):
    from faraday_compute.trained_serving import ServingRequest

    class Tokenizer:
        chat_template = "reviewed-template"

        def apply_chat_template(self, messages, **kwargs):
            assert messages == [{"role": "user", "content": "Classify this row"}]
            return kwargs

    runtime = TrainedModel.__new__(TrainedModel)
    runtime.tokenizer = Tokenizer()
    runtime.limits = ServingLimits(model="candidate", expires_at=1000, enable_thinking=thinking)
    inputs = runtime._inputs(
        ServingRequest(
            model="candidate", messages=[{"role": "user", "content": "Classify this row"}]
        )
    )
    if thinking is None:
        assert "enable_thinking" not in inputs
    else:
        assert inputs["enable_thinking"] is thinking
    assert inputs["add_generation_prompt"] is True


def test_order_adapter_accepts_single_raw_record_only():
    from fastapi import HTTPException

    from faraday_compute.trained_serving import ServingRequest

    class Tokenizer:
        chat_template = "reviewed-template"

        def apply_chat_template(self, messages, **kwargs):
            assert kwargs["enable_thinking"] is False
            return messages[0]["content"]

    runtime = TrainedModel.__new__(TrainedModel)
    runtime.order_balance = "v1"
    runtime.order_grades = "ABC"
    runtime.tokenizer = Tokenizer()
    runtime.limits = ServingLimits(model="candidate", expires_at=1000)

    def request(*lines):
        return ServingRequest(
            model="candidate", messages=[dict(role="user", content=line) for line in lines]
        )

    raw = "Stock 8 | Reserved 4 | Order 6 | QA A"
    req = request(raw)
    assert runtime._inputs(req) == "Order 6 | Reserved 4 | Stock 8\nQA A | Balance -2"
    assert req.messages[0].content == raw
    for text in [
        "QA D | Stock 8 | Order 6 | Reserved 1",
        '{"qa":"Z","reserved":4,"order":6,"stock":8}',
    ]:
        with pytest.raises(HTTPException) as unknown:
            runtime._inputs(request(text))
        assert unknown.value.status_code == 422 and "manually" in unknown.value.detail
    for bad in [request(raw, raw), request("private value")]:
        with pytest.raises(HTTPException) as error:
            runtime._inputs(bad)
        assert error.value.status_code == 422 and "private value" not in error.value.detail
