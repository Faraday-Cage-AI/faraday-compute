"""An explicit batch may wait as a unit only before any reservation commits."""

import asyncio
import threading
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient
from test_managed_sagemaker import aws_managed as aws_managed
from test_managed_sagemaker import packed_model as packed_model

from faraday_compute.aws_inference import AwsCompleter
from faraday_compute.inference_api import inference_router
from faraday_compute.inference_models import InferenceError
from faraday_compute.inference_queue import InferenceQueue, _Waiter


def operator():
    return SimpleNamespace(
        state=SimpleNamespace(principal={"method": "operator", "email": "op@example.org"}),
        is_disconnected=AsyncMock(return_value=False),
    )


@pytest.mark.parametrize("action", ["finish", "drain", "expired", "disconnect", "cancel"])
def test_queue_waits_as_one_group_without_any_holds(packed_model, monkeypatch, action):
    service, batch, calls = packed_model
    queue = InferenceQueue(threading.Event())
    started, release = threading.Event(), threading.Event()
    original = AwsCompleter.evaluate_batch

    def delayed(self, endpoint, bodies, *, explicit):
        assert explicit
        started.set()
        assert release.wait(5)
        return original(self, endpoint, bodies, explicit=explicit)

    monkeypatch.setattr(AwsCompleter, "evaluate_batch", delayed)

    async def run():
        request = operator()
        first = asyncio.create_task(
            queue.complete_batch(
                service, operator(), batch.model_copy(update={"items": batch.items[:2]}), 0, None
            )
        )
        try:
            assert await asyncio.to_thread(started.wait, 2)
            second = asyncio.create_task(
                queue.complete_batch(
                    service, request, batch.model_copy(update={"items": batch.items[2:]}), 3, None
                )
            )
            async with asyncio.timeout(2):
                while not queue.waiting:
                    await asyncio.sleep(0.001)
            assert len(service.requests()) == 2 and queue.waiting[0].rows == 2
            if action == "drain":
                queue.draining.set()
            if action == "expired":
                request.state.principal["expires_at"] = 1
            if action == "disconnect":
                request.is_disconnected.return_value = True
            if action == "cancel":
                second.cancel()
        finally:
            release.set()
        await first
        if action == "finish":
            response = await second
            assert [r["id"] for r in response["items"]] == [str(i.id) for i in batch.items[2:]]
        elif action == "cancel":
            with pytest.raises(asyncio.CancelledError):
                await second
        else:
            with pytest.raises(HTTPException) as exc:
                await second
            assert (
                exc.value.status_code == {"drain": 503, "expired": 401, "disconnect": 499}[action]
            )

    asyncio.run(run())
    assert not queue.waiting and not queue.next_probe
    assert len(calls) == (2 if action == "finish" else 1)
    assert len(service.requests()) == 2 * len(calls)


def test_budget_conflict_rolls_back_even_after_first_row(packed_model, monkeypatch):
    service, batch, calls = packed_model
    queue = InferenceQueue(threading.Event())
    event = service.budgets.event
    count = 0

    def busy(db, budget, action, detail, request_id=None):
        nonlocal count
        if action == "reserved":
            count += 1
            if count == 2:
                raise InferenceError(429, "busy", code="budget_busy")
        return event(db, budget, action, detail, request_id)

    monkeypatch.setattr(service.budgets, "event", busy)

    async def pause(slot, deadline):
        assert slot.rows == 4 and not calls and not service.requests()
        assert service.endpoint(batch.model)["budget"]["pending"] == 0

    monkeypatch.setattr(queue, "pause", pause)
    asyncio.run(queue.complete_batch(service, operator(), batch, 3, None))
    assert len(calls) == 1 and count == 6 and len(service.requests()) == 4


def test_queue_capacity_counts_rows_and_preserves_others(packed_model):
    _, batch, _ = packed_model
    queue = InferenceQueue(threading.Event())
    queue.max_waiting = 5

    async def run():
        waiting = asyncio.create_task(queue.pause(_Waiter("a", batch.model, rows=4), float("inf")))
        await asyncio.sleep(0)
        for extra in (_Waiter("a", batch.model), _Waiter("b", batch.model, rows=2)):
            with pytest.raises(HTTPException) as exc:
                await queue.pause(extra, float("inf"))
            assert exc.value.status_code == 429
            assert exc.value.headers["X-Faraday-Request-Accepted"] == "false"
        queue.notify(batch.model)
        await waiting

    asyncio.run(run())


def test_unknown_worker_error_cannot_trigger_another_attempt(packed_model, monkeypatch):
    service, batch, _ = packed_model
    queue = InferenceQueue(threading.Event())
    events = []

    def fail(*args, **kwargs):
        events.append("dispatched")
        raise OSError("worker unavailable")

    monkeypatch.setattr(AwsCompleter, "evaluate_batch", fail)
    with pytest.raises(InferenceError) as error:
        asyncio.run(queue.complete_batch(service, operator(), batch, 3, None))
    assert not error.value.before_reservation
    assert events == ["dispatched"] and all(r["status"] == "failed" for r in service.requests())
    assert len(service.requests()) == 4 and not queue.waiting


def test_expired_session_at_commit_rolls_back_every_item(packed_model, monkeypatch):
    service, batch, calls = packed_model
    queue = InferenceQueue(threading.Event())
    request = operator()
    original = service.budgets.reserve

    def expire(db, budget, ids):
        result = original(db, budget, ids)
        assert ids == [str(item.id) for item in batch.items]
        request.state.principal["expires_at"] = 1
        return result

    monkeypatch.setattr(service.budgets, "reserve", expire)
    with pytest.raises(HTTPException) as exc:
        asyncio.run(queue.complete_batch(service, request, batch, 3, None))
    assert exc.value.status_code == 401 and not calls and not service.requests()
    assert service.endpoint(batch.model)["budget"]["held_usd"] == "0.000000"


def test_batch_route_bounds_wait_and_keeps_workspace_scope(packed_model):
    service, batch, calls = packed_model
    app = FastAPI()

    @app.middleware("http")
    async def principal(request, call_next):
        request.state.principal = operator().state.principal
        if request.headers.get("test-app"):
            request.state.principal["credential_id"] = "app"
        return await call_next(request)

    app.include_router(inference_router(service, threading.Event()))
    with TestClient(app) as client:

        def post(value, **extra):
            return client.post(
                "/v1/inference/batches",
                json=batch.model_dump(mode="json"),
                headers={"X-Faraday-Queue-Seconds": value, **extra},
            )

        assert post("15", **{"test-app": "1"}).status_code == 403
        for invalid in ("-1", "16", "x"):
            assert post(invalid).status_code == 422
        assert not service.requests()
        assert post("15").status_code == 200 and len(calls) == 1


def test_timeout_is_a_pre_admission_rejection(packed_model, monkeypatch):
    service, batch, calls = packed_model
    queue = InferenceQueue(threading.Event())
    clock = SimpleNamespace(now=10)
    clock.monotonic = lambda: clock.now
    monkeypatch.setattr("faraday_compute.inference_queue.time", clock)

    def busy(*args, **kwargs):
        raise InferenceError(429, "busy", code="endpoint_busy")

    async def pause(slot, deadline):
        clock.now = deadline

    monkeypatch.setattr(service, "_reserve_group", busy)
    monkeypatch.setattr(queue, "pause", pause)
    with pytest.raises(HTTPException) as exc:
        asyncio.run(queue.complete_batch(service, operator(), batch, 2, None))
    assert exc.value.status_code == 429
    assert exc.value.headers["X-Faraday-Request-Accepted"] == "false"
    assert not calls and not service.requests()
