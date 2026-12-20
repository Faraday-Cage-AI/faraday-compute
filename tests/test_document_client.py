import asyncio
from types import SimpleNamespace
from uuid import uuid4

import pytest

from faraday_compute.mcp.document_client import DocumentBatcher

pytestmark = pytest.mark.benchmark

KEY = dict(run_id=str(uuid4()), sha256="a" * 64)


class Stub:
    def __init__(self):
        self.batches = []
        self.fail = False
        self.target = "default"

    async def call_tool(self, name, args):
        assert name == "predict_document_batch"
        assert args["evidence_kind"] == "synthetic"
        texts = args["prompts"]
        self.batches.append(texts)
        answers = [dict(id=t.split()[0], units=1, yes_no="yes") for t in texts]
        if self.fail:
            answers.reverse()
        data = dict(
            **KEY,
            workspace_id="home",
            compute_target=self.target,
            evidence_kind="synthetic",
            execution="operator_cpu",
            provider_requests=0,
            predictions=answers,
        )
        return SimpleNamespace(is_error=False, structured_content=data)


def test_grouping_timeout_order_and_shutdown():
    async def exercise():
        client = Stub()
        reader = DocumentBatcher(client, **KEY)
        items = [f"TR-{10320 + i} repair 2 passed 1" for i in range(18)]
        async with reader:
            results = await asyncio.gather(*(reader.predict(p) for p in items))
            assert [v.id for v in results] == [p.split()[0] for p in items]
            assert list(map(len, client.batches)) == [16, 2]
            task = asyncio.create_task(reader.predict(items[0]))
            await asyncio.sleep(0)
            task.cancel()
            with pytest.raises(asyncio.CancelledError):
                await task
            with pytest.raises(ValueError):
                await reader.predict("no fields")
            final = asyncio.create_task(reader.predict(items[1]))
            await asyncio.sleep(0)
        assert (await final).id == "TR-10321" and client.batches[-1] == [items[1]]
        with pytest.raises(RuntimeError):
            await reader.predict(items[2])

    asyncio.run(exercise())


def test_never_route_another_records_answer_or_retry_failed_batches():
    async def exercise():
        client = Stub()
        client.fail = True
        async with DocumentBatcher(client, size=2, **KEY) as reader:
            errors = await asyncio.gather(
                reader.predict("AB-12345 5 and 3"),
                reader.predict("AB-12346 9 and 6"),
                return_exceptions=True,
            )
            assert all(isinstance(e, RuntimeError) for e in errors)
            assert len(client.batches) == 1
            client.fail = False
            client.target = "other"
            with pytest.raises(RuntimeError):
                await reader.predict("AB-55555 10 and 5")
            client.target = "default"
            assert (await reader.predict("AB-55555 10 and 5")).id == "AB-55555"

    asyncio.run(exercise())
    for args in (dict(size=33), dict(wait_ms=-1), dict(size=True)):
        with pytest.raises(ValueError):
            DocumentBatcher(Stub(), **KEY, **args)


class Paused(Stub):
    def __init__(self):
        super().__init__()
        self.started = asyncio.Event()
        self.release = asyncio.Event()
        self.entered = 0

    async def call_tool(self, name, args):
        self.entered += 1
        self.started.set()
        await self.release.wait()
        return await super().call_tool(name, args)


def test_busy_reader_groups_arrivals_when_capacity_returns():
    async def exercise():
        client = Paused()
        prompts = [f"TR-{21000 + i} repair 2 passed 1" for i in range(9)]
        async with DocumentBatcher(client, size=3, wait_ms=0, **KEY) as reader:
            pending = [asyncio.create_task(reader.predict(prompts[0]))]
            await client.started.wait()
            for prompt in prompts[1:]:
                pending.append(asyncio.create_task(reader.predict(prompt)))
                await asyncio.sleep(0)
            pending[3].cancel()
            await asyncio.sleep(0)
            assert client.entered == 1
            client.release.set()
        answers = await asyncio.gather(*pending, return_exceptions=True)
        assert isinstance(answers[3], asyncio.CancelledError)
        expected = prompts[:3] + prompts[4:]
        assert [a.id for a in answers if not isinstance(a, BaseException)] == [
            row.split()[0] for row in expected
        ]
        assert [len(b) for b in client.batches] == [1, 3, 3, 1]
        assert [p for b in client.batches for p in b] == expected

    asyncio.run(exercise())


def test_busy_reader_bound_and_parallelism():
    async def exercise():
        client = Paused()
        async with DocumentBatcher(client, size=1, max_in_flight=2, **KEY) as reader:
            prompts = [f"TR-{21000 + i} repair 2 passed 1" for i in range(32)]
            pending = [asyncio.create_task(reader.predict(p)) for p in prompts]
            await client.started.wait()
            assert client.entered == 2
            with pytest.raises(asyncio.QueueFull):
                await reader.predict("TR-31000 repair 2 passed 1")
            client.release.set()
            assert len(await asyncio.gather(*pending)) == 32
        assert client.entered == 32

    asyncio.run(exercise())
    for limit in (0, 9, True, "1"):
        with pytest.raises(ValueError):
            DocumentBatcher(Stub(), max_in_flight=limit, **KEY)


def test_cancel_session_does_not_send_queued_records():
    async def exercise():
        client = Paused()
        pending = []

        async def owner():
            async with DocumentBatcher(client, size=1, **KEY) as reader:
                for i in range(3):
                    p = f"TR-{21000 + i} repair 2 passed 1"
                    pending.append(asyncio.create_task(reader.predict(p)))
                await client.started.wait()
                await asyncio.Event().wait()

        task = asyncio.create_task(owner())
        await client.started.wait()
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        results = await asyncio.wait_for(
            asyncio.gather(*pending, return_exceptions=True), timeout=1
        )
        assert all(isinstance(t, asyncio.CancelledError) for t in results)
        assert client.entered == 1

    asyncio.run(exercise())
