import asyncio
import json

import httpx
import pytest

from faraday_compute.efficiency.batching import BatchError, DecisionBatcher

KEY = "a" * 64


def row(i):
    return {"task": "available", "available": i, "required": 12}


def response(request, **override):
    request_body = json.loads(request.content)
    assert request.url.path == "/v1/operator/inference-study/predict-batch"
    assert request_body["archive"] == KEY
    result = dict(
        archive=KEY,
        model="test-model",
        method="expanded",
        source="local_candidate",
        provider_requests=0,
        execution="operator_cpu",
        predictions=[
            "ship" if item["available"] >= 12 else "hold" for item in request_body["examples"]
        ],
    )
    return httpx.Response(200, json=result | override)


def client(handler):
    return httpx.AsyncClient(
        transport=httpx.MockTransport(handler),
        base_url="https://example.invalid",
        follow_redirects=True,
    )


def test_one_model_per_queue_and_preserved_order():
    sizes = []

    async def run():
        async def handle(request):
            n = len(json.loads(request.content)["examples"])
            sizes.append(n)
            if n == 32:
                await asyncio.sleep(0.02)
            return response(request)

        async with client(handle) as http:
            async with DecisionBatcher(http, KEY, wait_ms=5) as batch:
                z = await asyncio.gather(*(batch.predict(row(i)) for i in range(36)))
                assert z == ["hold"] * 12 + ["ship"] * 24
                assert sorted(sizes) == [4, 32]
            assert not http.is_closed
            with pytest.raises(RuntimeError):
                await batch.predict(row(1))
            with pytest.raises(RuntimeError):
                await batch.__aenter__()

    asyncio.run(run())


def test_no_delivery_to_cancelled_callers_and_bounded_backlog():
    async def run():
        entered = asyncio.Event()
        finish = asyncio.Event()

        async def handler(request):
            entered.set()
            await finish.wait()
            return response(request)

        async with client(handler) as http:
            async with DecisionBatcher(http, KEY, max_pending=2) as batch:
                first = asyncio.create_task(batch.predict(row(0)))
                second = asyncio.create_task(batch.predict(row(45)))
                await asyncio.wait_for(entered.wait(), timeout=2)
                first.cancel()
                with pytest.raises(asyncio.QueueFull):
                    await batch.predict(row(3))
                finish.set()
                assert await second == "ship"
                with pytest.raises(asyncio.CancelledError):
                    await first
                assert await batch.predict(row(10)) == "hold"

    asyncio.run(run())


@pytest.mark.parametrize(
    "changed",
    [
        dict(archive="b" * 64),
        dict(predictions=[]),
        dict(predictions=["ship", "hold"]),
        dict(execution="remote"),
        dict(provider_requests=1),
        dict(predictions=["private"]),
        dict(predictions=["promote"]),
    ],
)
def test_unverified_batch_is_refused(changed):
    async def run():
        async with client(lambda req: response(req, **changed)) as http:
            async with DecisionBatcher(http, KEY, wait_ms=0) as batch:
                with pytest.raises(BatchError, match="^Could not verify this batch$"):
                    await batch.predict(row(5))

    asyncio.run(run())


def test_close_flushes_cancels_and_never_follows_redirects():
    async def run():
        calls = []

        def handler(request):
            calls.append(request.url.path)
            assert json.loads(request.content)["examples"] == [row(7)]
            return httpx.Response(307, headers={"Location": "/untrusted"})

        async with client(handler) as http:
            async with DecisionBatcher(http, KEY, wait_ms=50) as batch:
                task = asyncio.create_task(batch.predict(row(7)))
                other = asyncio.create_task(batch.predict(row(8)))
                await asyncio.sleep(0)
                other.cancel()
            with pytest.raises(BatchError):
                await task
            with pytest.raises(asyncio.CancelledError):
                await other
        assert calls == ["/v1/operator/inference-study/predict-batch"]

    asyncio.run(run())
