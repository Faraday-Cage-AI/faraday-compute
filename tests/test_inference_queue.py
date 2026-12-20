"""Exercise admission with actual operator auth, HTTP dispatch and database holds."""

import asyncio
from concurrent.futures import ThreadPoolExecutor
from threading import Event
from uuid import uuid4

import pytest
from fastapi import HTTPException
from fastapi.testclient import TestClient
from test_inference import config, request
from test_inference import wire as _wire
from test_inference_aliases import create, promote
from test_inference_credentials import headers, issue

from faraday_compute.api import create_app
from faraday_compute.inference import InferenceService
from faraday_compute.inference_budget import InferenceBudget
from faraday_compute.inference_queue import InferenceQueue, _Waiter

wire = _wire
WAIT = "X-Faraday-Queue-Seconds"


@pytest.fixture
def shared(settings, wire, monkeypatch):
    service = InferenceService(settings)
    service.register(config(wire, limits={"max_requests": 100, "max_concurrency": 1}))
    service.register(config(wire, name="candidate-v2", model="changed"))
    entered = Event()
    original = InferenceQueue.pause

    async def pause(self, *args):
        entered.set()
        await original(self, *args)

    monkeypatch.setattr(InferenceQueue, "pause", pause)
    with TestClient(
        create_app(settings), headers={"Authorization": "Bearer " + settings.token}
    ) as api:
        yield service, api, wire, entered
    service.close()


def send(api, key=None, wait=0, model="test-model", identifier=None, stream=False):
    return api.post(
        "/v1/chat/completions",
        headers={
            **(headers(key) if key else {}),
            "Idempotency-Key": identifier or str(uuid4()),
            WAIT: str(wait),
        },
        json=request(model=model, stream=stream).model_dump(mode="json"),
    )


@pytest.mark.parametrize("action", ["complete", "revoke", "expire", "drain", "alias"])
def test_waiting_does_not_charge_or_change_the_destination(shared, action):
    service, api, wire, entered = shared
    first = issue(shared[:3])
    second = issue(shared[:3], name="warehouse")
    alias = create(service)
    identifier = str(uuid4())
    with ThreadPoolExecutor(2) as pool:
        wire["release"].clear()
        running = pool.submit(send, api, first)
        try:
            assert wire["entered"].wait(2)
            assert send(api, second).status_code == 429 and not entered.is_set()
            waiting = pool.submit(
                send, api, second, 1 if action == "expire" else 10, "orders", identifier
            )
            assert entered.wait(2)
            assert service.budgets.get("fixture-budget")["requests"] == 1
            assert service.credentials.get(second["id"])["used"] == 0
            if action == "revoke":
                service.credentials.revoke(second["id"], "operator")
            elif action == "drain":
                assert api.post("/v1/operator/drain").status_code == 200
            elif action == "alias":
                promote(service, alias)
            elif action == "expire":
                assert waiting.result(3).headers["X-Faraday-Request-Accepted"] == "false"
        finally:
            wire["release"].set()
        assert running.result(3).status_code == 200
        result = waiting.result(3)
    assert (
        result.status_code
        == {"complete": 200, "revoke": 401, "expire": 429, "drain": 503, "alias": 409}[action]
    )
    admitted = action == "complete"
    if admitted:
        assert result.json()["id"] == identifier
        path = "/v1/inference/requests/" + identifier
        assert api.get(path, headers=headers(second)).status_code == 200
        assert api.get(path, headers=headers(first)).status_code == 404
        assert send(api, second, 2, identifier=identifier).status_code == 409
    else:
        with pytest.raises(KeyError):
            service.request(identifier)
    assert len(wire["requests"]) == len(service.requests()) == 1 + admitted
    ledger = service.budgets.get("fixture-budget")
    assert ledger["requests"] == 1 + admitted and ledger["pending"] == 0
    assert service.credentials.get(second["id"])["used"] == int(admitted)


def test_shared_budget_wakes_without_waiting_for_a_different_endpoint(shared):
    service, api, wire, entered = shared
    service.budgets.create(
        InferenceBudget(
            name="shared",
            project="fixture",
            max_usd="0.02",
            reserve_per_request_usd="0.01",
            max_concurrency=1,
            approval_ref="synthetic",
        )
    )
    for name in ("one", "two"):
        service.register(config(wire, name=name, budget="shared"))
    with ThreadPoolExecutor(2) as pool:
        wire["release"].clear()
        running = pool.submit(send, api, model="one")
        try:
            assert wire["entered"].wait(2)
            waiting = pool.submit(send, api, wait=5, model="two")
            assert entered.wait(2)
            assert service.budgets.get("shared")["requests"] == 1
        finally:
            wire["release"].set()
        assert running.result(3).status_code == waiting.result(3).status_code == 200
    entered.clear()
    assert send(api, wait=5, model="two").status_code == 429
    assert not entered.is_set() and len(wire["requests"]) == 2


def test_queue_never_repeats_a_provider_call_or_waits_on_explicit_limits(shared):
    service, api, wire, entered = shared
    app = issue(shared[:3], max_requests=1)
    for value in ("-1", "16", "a"):
        assert send(api, app, value).status_code == 422
    assert send(api, app, 15, stream=True).status_code == 422
    assert not service.requests()
    wire["status"] = 429
    assert send(api, app, 15).status_code == 502
    assert send(api, app, 15).status_code == 429
    assert len(wire["requests"]) == len(service.requests()) == 1
    assert not entered.is_set()


def test_queue_bounds_and_cancelled_waiters():
    async def exercise():
        q = InferenceQueue(Event())
        q.max_waiting = 3

        async def wait(owner):
            await q.pause(_Waiter(owner, "test-model"), float("inf"))

        tasks = [asyncio.create_task(wait(owner)) for owner in ["a", "a"]]
        await asyncio.sleep(0)
        with pytest.raises(HTTPException) as err:
            await wait("a")
        assert err.value.status_code == 429
        tasks.append(asyncio.create_task(wait("b")))
        await asyncio.sleep(0)
        with pytest.raises(HTTPException) as err:
            await wait("c")
        assert err.value.status_code == 429
        q.notify("test-model")
        await tasks[0]
        for t in tasks[1:]:
            t.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        assert not q.waiting and not q.next_probe

    asyncio.run(exercise())


def test_paired_wake_preserves_queue_order_and_caller_limits():
    async def exercise():
        queue = InferenceQueue(Event())
        key = ("tenant", "model", 8)
        slots = [
            _Waiter("a", "shared", batch_key=key),
            _Waiter("b", "shared", batch_key=("other", "model", 8)),
            _Waiter("a", "shared", batch_key=key),
        ]
        tasks = [asyncio.create_task(queue.pause(s, float("inf"))) for s in slots]
        await asyncio.sleep(0)
        with pytest.raises(HTTPException, match="full"):
            await queue.pause(_Waiter("a", "shared", batch_key=key), float("inf"))
        for index in range(3):
            queue.notify("shared")
            await tasks[index]
            assert sum(s.wake.is_set() for s in slots) == index + 1
            assert not any(s.regroup for s in slots)
        assert not queue.waiting and not queue.next_probe

    asyncio.run(exercise())


def test_shared_capacity_check_wakes_only_one_waiter_per_endpoint():
    async def exercise():
        q = InferenceQueue(Event())
        q.probe_seconds = 10
        slots = [_Waiter(str(i), "shared") for i in range(5)]
        tasks = [asyncio.create_task(q.pause(s, float("inf"))) for s in slots]
        await asyncio.sleep(0)
        assert len(q.next_probe) == 1
        q.notify("shared")
        await tasks[0]
        assert sum(s.wake.is_set() for s in slots) == 1
        q.notify("shared")
        await tasks[1]
        assert sum(s.wake.is_set() for s in slots) == 2
        for task in tasks[2:]:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        assert not q.next_probe

    asyncio.run(exercise())
