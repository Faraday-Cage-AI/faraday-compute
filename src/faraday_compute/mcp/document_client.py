"""Async client for a single operator session and pinned synthetic reader."""

import asyncio
from collections import deque

from ..efficiency.record_cpu import Answer, Key, Prediction, Trial
from ..efficiency.records import Record


class DocumentBatcher:
    """Group concurrent predictions for one client. Do not share across sessions."""

    def __init__(
        self,
        client,
        *,
        run_id: str,
        sha256: str,
        compute_target: str = "default",
        wait_ms: int = 8,
        size: int = 16,
        max_in_flight: int = 1,
    ):
        if type(size) is not int or not 1 <= size <= 32:
            raise ValueError("Use a batch size between 1 and 32")
        if type(wait_ms) is not int or not 0 <= wait_ms <= 100:
            raise ValueError("Use a wait between 0 and 100 milliseconds")
        if type(max_in_flight) is not int or not 1 <= max_in_flight <= 8:
            raise ValueError("Use 1 to 8 simultaneous calls per reader")
        self._key = Key(run_id=run_id, sha256=sha256, evidence_kind="synthetic")
        if not isinstance(compute_target, str) or not compute_target:
            raise ValueError("Select one compute target")
        self._target = compute_target
        self._client = client
        self._size = size
        self._wait = wait_ms / 1000
        self._pending = deque()
        self._tasks = {}
        self._timer = None
        self._loop = None
        self._closed = False
        self._max_in_flight = max_in_flight

    async def __aenter__(self):
        if self._loop is not None:
            raise RuntimeError("Use a fresh batcher per session")
        self._loop = asyncio.get_running_loop()
        return self

    async def __aexit__(self, exc_type, exc, tb):
        self._closed = True
        if isinstance(exc, asyncio.CancelledError):
            await self._cancel()
            return
        self._dispatch()
        try:
            while self._tasks:
                await asyncio.wait(self._tasks)
        except asyncio.CancelledError:
            await self._cancel()
            raise

    async def _cancel(self):
        if self._timer is not None:
            self._timer.cancel()
            self._timer = None
        while self._pending:
            self._pending.popleft()[1].cancel()
        for task in self._tasks:
            task.cancel()
        await asyncio.gather(*self._tasks, return_exceptions=True)

    async def predict(self, prompt: str) -> Answer | None:
        """Validate before enqueueing so one malformed record cannot fail its neighbors."""
        if self._closed or self._loop is not asyncio.get_running_loop():
            raise RuntimeError("Use async with inside the connected MCP session")
        Record.parse(prompt)
        if len(self._pending) >= (32 - len(self._tasks)) * self._size:
            raise asyncio.QueueFull("Too many outstanding document batches")
        future = self._loop.create_future()
        self._pending.append((prompt, future, self._loop.time() + self._wait))
        if self._timer is None or len(self._pending) >= self._size:
            self._dispatch()
        return await future

    def _dispatch(self):
        # A full transport must not turn partial groups into a backlog of tiny
        # tool calls. Keep arrivals together until a call can actually start.
        if self._timer is not None:
            self._timer.cancel()
            self._timer = None
        while self._pending and len(self._tasks) < self._max_in_flight:
            deadline = self._pending[0][2]
            if (
                not self._closed
                and len(self._pending) < self._size
                and deadline > self._loop.time()
            ):
                self._timer = self._loop.call_at(deadline, self._dispatch)
                return
            batch = []
            while self._pending and len(batch) < self._size:
                prompt, future, _ = self._pending.popleft()
                if not future.cancelled():
                    batch.append((prompt, future))
            if batch:
                task = asyncio.create_task(self._send(batch))
                self._tasks[task] = batch
                task.add_done_callback(self._finished)

    def _finished(self, task):
        batch = self._tasks.pop(task)
        # A task cancelled before its first event-loop turn never enters _send.
        if task.cancelled():
            for _, future in batch:
                future.cancel()
        self._dispatch()

    async def _send(self, batch):
        try:
            active = [(text, f) for text, f in batch if not f.cancelled()]
            if not active:
                return
            args = Trial(**self._key.model_dump(), prompts=[p for p, _ in active])
            response = await self._client.call_tool(
                "predict_document_batch",
                dict(**args.model_dump(mode="json"), compute_target=self._target),
            )
            if response.is_error:
                raise ValueError("Reader refused the batch")
            data = dict(response.structured_content)
            if data.pop("workspace_id") != "home" or data.pop("compute_target") != self._target:
                raise ValueError("Unexpected operator response")
            result = Prediction.model_validate(data)
            if (
                result.run_id != self._key.run_id
                or result.sha256 != self._key.sha256
                or len(result.predictions) != len(active)
                or any(
                    answer and answer.id != Record.parse(prompt).ref
                    for (prompt, _), answer in zip(active, result.predictions, strict=True)
                )
            ):
                raise ValueError("Unexpected reader response")
            for (_, f), answer in zip(active, result.predictions, strict=True):
                if not f.done():
                    f.set_result(answer)
        except Exception:
            for _, future in batch:
                if not future.done():
                    future.set_exception(RuntimeError("Document prediction failed"))
