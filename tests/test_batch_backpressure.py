"""The client should absorb bursts, without retries or a larger pending limit."""

import asyncio
import json
from uuid import uuid4

import httpx
import pytest

from faraday_compute.efficiency import batching
from faraday_compute.efficiency.batching import BatchError, DecisionBatcher, StudentBatcher

PIN = dict(run_id=str(uuid4()), bits=4, sha256="d" * 64, evidence_kind="synthetic")


def answer(request):
    payload = json.loads(request.content)
    rows = payload.pop("rows")
    assert payload == PIN
    return httpx.Response(
        200,
        json={
            **payload,
            "execution": "operator_cpu",
            "provider_requests": 0,
            "predictions": ["yes" if row["n"] % 2 else "no" for row in rows],
        },
    )


def connect(handler):
    return httpx.AsyncClient(
        transport=httpx.MockTransport(handler), base_url="https://example.invalid"
    )


@pytest.mark.parametrize("bad", [False, 0, -1, 1.25, 1025])
def test_bad_limit(bad):
    with pytest.raises(ValueError, match="Concurrent"):
        StudentBatcher(None, **PIN, max_in_flight=bad)
    with pytest.raises(ValueError, match="Concurrent"):
        DecisionBatcher(None, "a" * 64, max_in_flight=bad)


@pytest.mark.parametrize("cap", [1, 2, 4])
def test_queue_is_bounded_and_drains_every_batch_on_close(cap):
    async def exercise():
        active = peak = 0
        seen = []
        entered = asyncio.Event()
        release = asyncio.Event()

        async def handle(req):
            nonlocal active, peak
            rows = json.loads(req.content)["rows"]
            assert 1 <= len(rows) <= 32
            seen.append([x["n"] for x in rows])
            active += 1
            peak = max(active, peak)
            if active == cap:
                entered.set()
            await release.wait()
            await asyncio.sleep(0)
            active -= 1
            return answer(req)

        async with connect(handle) as client:
            options = {} if cap == 1 else {"max_in_flight": cap}
            async with StudentBatcher(client, **PIN, wait_ms=0, max_pending=101, **options) as q:
                calls = [asyncio.create_task(q.predict({"n": i})) for i in range(101)]
                await entered.wait()
                await asyncio.sleep(0)
                assert len(seen) == cap
                with pytest.raises(asyncio.QueueFull):
                    await q.predict({"n": 102})
                calls[48].cancel()
                release.set()
            assert all(c.done() for c in calls)
            assert peak == cap
            assert [n for batch in seen for n in batch] == [i for i in range(101) if i != 48]
            assert len(seen) == cap + (100 - cap + 31) // 32
            for i, c in enumerate(calls):
                if i == 48:
                    assert c.cancelled()
                else:
                    assert c.result() == ("yes" if i % 2 else "no")

    asyncio.run(asyncio.wait_for(exercise(), timeout=3))


def test_waiting_rows_resume_after_failed_batch_without_retry():
    async def exercise():
        calls = []
        entered = asyncio.Event()
        release = asyncio.Event()

        async def handle(req):
            calls.append([r["n"] for r in json.loads(req.content)["rows"]])
            if len(calls) == 1:
                entered.set()
                await release.wait()
                raise httpx.ConnectError("private data")
            return answer(req)

        async with connect(handle) as client:
            async with StudentBatcher(client, **PIN, wait_ms=0) as q:
                a = asyncio.create_task(q.predict({"n": 0}))
                await entered.wait()
                b = asyncio.create_task(q.predict({"n": 1}))
                await asyncio.sleep(0)
                release.set()
                with pytest.raises(BatchError, match="^Could not verify this batch$"):
                    await a
                assert await b == "yes"
        assert calls == [[0], [1]]

    asyncio.run(asyncio.wait_for(exercise(), timeout=3))


def test_cancel_close_releases_queued_and_active_callers():
    async def exercise():
        entered = asyncio.Event()
        started = asyncio.Event()
        futures = []
        received = []

        async def hold(req):
            received.append(req.url.path)
            entered.set()
            await asyncio.Event().wait()

        async def session(client):
            async with StudentBatcher(client, **PIN, wait_ms=0) as q:
                futures.extend(asyncio.create_task(q.predict({"n": i})) for i in range(48))
                await entered.wait()
                started.set()

        async with connect(hold) as client:
            t = asyncio.create_task(session(client))
            await started.wait()
            t.cancel()
            with pytest.raises(asyncio.CancelledError):
                await t
            await asyncio.gather(*futures, return_exceptions=True)
        assert len(received) == 1 and all(f.cancelled() for f in futures)

    asyncio.run(asyncio.wait_for(exercise(), timeout=3))


def test_collection_timer_ends_while_slot_busy():
    async def exercise():
        calls = []
        entered = asyncio.Event()
        release = asyncio.Event()

        async def handle(req):
            calls.append([x["n"] for x in json.loads(req.content)["rows"]])
            entered.set()
            await release.wait()
            return answer(req)

        async with connect(handle) as client:
            async with StudentBatcher(client, **PIN, wait_ms=2) as q:
                a = asyncio.create_task(q.predict({"n": 1}))
                await entered.wait()
                b = asyncio.create_task(q.predict({"n": 2}))
                await asyncio.sleep(0.01)
                assert calls == [[1]]
                release.set()
                assert await asyncio.gather(a, b) == ["yes", "no"]
        assert calls == [[1], [2]]

    asyncio.run(asyncio.wait_for(exercise(), timeout=3))


def test_caller_deadline_includes_waiting_for_a_slot(monkeypatch):
    monkeypatch.setattr(batching, "_TIMEOUT", 0.05)

    async def exercise():
        entered = asyncio.Event()
        release = asyncio.Event()
        calls = []

        async def handle(req):
            calls.append(req.url.path)
            entered.set()
            try:
                await release.wait()
            except asyncio.CancelledError:
                # A slow transport is still cleaning up. No slot can be reused yet.
                await release.wait()
                raise

        async with connect(handle) as client:
            async with StudentBatcher(client, **PIN, wait_ms=0) as q:
                first = asyncio.create_task(q.predict({"n": 1}))
                await entered.wait()
                try:
                    with pytest.raises(BatchError):
                        await q.predict({"n": 3})
                    assert not q._queue and q._pending == 1
                    with pytest.raises(BatchError):
                        await first
                finally:
                    release.set()
        assert len(calls) == 1

    asyncio.run(asyncio.wait_for(exercise(), timeout=3))


def test_cancel_waiting_row_immediately_frees_slot():
    async def exercise():
        entered, release = asyncio.Event(), asyncio.Event()
        calls = []

        async def handle(req):
            calls.append([r["n"] for r in json.loads(req.content)["rows"]])
            entered.set()
            await release.wait()
            return answer(req)

        async with connect(handle) as client:
            async with StudentBatcher(client, **PIN, wait_ms=0, max_pending=2) as q:
                first = asyncio.create_task(q.predict({"n": 1}))
                await entered.wait()
                try:
                    waiting = asyncio.create_task(q.predict({"n": 2}))
                    await asyncio.sleep(0)
                    assert q._pending == 2
                    waiting.cancel()
                    with pytest.raises(asyncio.CancelledError):
                        await waiting
                    assert q._pending == 1 and not q._queue
                    replacement = asyncio.create_task(q.predict({"n": 3}))
                    await asyncio.sleep(0)
                    assert q._pending == 2
                finally:
                    release.set()
                assert await asyncio.gather(first, replacement) == ["yes", "yes"]
        assert calls == [[1], [3]] and q._pending == 0

    asyncio.run(asyncio.wait_for(exercise(), timeout=3))
