import asyncio
import threading
from types import SimpleNamespace
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest
from test_managed_sagemaker import aws_managed as aws_managed
from test_managed_sagemaker import packed_model as packed_model

from faraday_compute.aws_inference import AwsCompleter
from faraday_compute.inference_credentials import InferenceCredentialSpec
from faraday_compute.inference_models import ChatRequest, InferenceError
from faraday_compute.inference_queue import InferenceQueue
from faraday_compute.trace_context import TraceContext


def application(service, model, concurrency=4):
    endpoint = service.endpoint(model)
    grant = InferenceCredentialSpec(
        request_id=uuid4(),
        name="batch-client",
        project=endpoint["budget"]["config"]["project"],
        models=[
            dict(
                endpoint=model,
                digest=endpoint["digest"],
                budget_digest=endpoint["budget"]["digest"],
            )
        ],
        approval_ref="Synthetic test",
        max_usd="5",
        max_concurrency=concurrency,
    )
    service.credentials.issue(grant, "tester")
    return str(grant.request_id)


def offer(queue, service, batch, item, credential, **options):
    request = SimpleNamespace(
        state=SimpleNamespace(
            principal={"method": "inference_credential", "credential_id": credential}
        ),
        is_disconnected=AsyncMock(return_value=False),
    )
    body = ChatRequest(
        model=batch.model,
        messages=[{"role": "user", "content": item.prompt}],
        max_tokens=batch.max_tokens,
    )
    return queue.complete(
        service,
        request,
        body,
        str(item.id),
        2,
        window=12,
        application=credential,
        parent=TraceContext.new(),
        expected_alias_digest=None,
        **options,
    )


def test_concurrent_chat_has_one_dispatch_and_independent_receipts(packed_model):
    service, batch, calls = packed_model
    app = application(service, batch.model)
    queue = InferenceQueue(threading.Event())

    async def execute():
        return await asyncio.gather(*(offer(queue, service, batch, i, app) for i in batch.items))

    results = asyncio.run(execute())
    assert len(calls) == 1 and len(calls[0]) == 4
    assert not queue.batches.collecting
    for reply, item in zip(results, batch.items, strict=True):
        assert reply["id"] == str(item.id)
        assert reply["choices"][0]["message"]["content"] == item.prompt
        assert service.request(str(item.id))["batch_size"] == 4
    assert len(service.requests()) == 4
    assert service.credentials.get(app)["used"] == 4


def test_no_replay_after_worker_error(packed_model, monkeypatch):
    service, batch, _ = packed_model
    queue = InferenceQueue(threading.Event())
    app = application(service, batch.model)
    calls = []

    def fail(*args):
        calls.append(1)
        raise ValueError("unusable output")

    monkeypatch.setattr(AwsCompleter, "evaluate_batch", fail)
    monkeypatch.setattr(service, "complete", lambda *a, **kw: pytest.fail("replayed"))

    async def execute():
        return await asyncio.gather(
            *(offer(queue, service, batch, i, app) for i in batch.items), return_exceptions=True
        )

    errors = asyncio.run(execute())
    assert calls == [1]
    for error, item in zip(errors, batch.items, strict=True):
        assert isinstance(error, InferenceError) and error.request_id == str(item.id)
        assert service.request(str(item.id))["status"] == "failed"


@pytest.mark.parametrize("separate", [True, False])
def test_never_mix_apps_or_bypass_per_app_concurrency(packed_model, monkeypatch, separate):
    service, batch, calls = packed_model
    queue = InferenceQueue(threading.Event())
    app = application(service, batch.model, 4 if separate else 1)
    other = application(service, batch.model) if separate else app
    singles = []

    def fallback(body, identifier, **kwargs):
        singles.append(identifier)
        return {"faraday": {"endpoint": body.model}}

    monkeypatch.setattr(service, "complete", fallback)

    async def execute():
        await asyncio.gather(
            offer(queue, service, batch, batch.items[0], app),
            offer(queue, service, batch, batch.items[1], other),
        )

    asyncio.run(execute())
    assert len(singles) == 2 and not calls and not service.requests()
    assert not queue.batches.collecting
