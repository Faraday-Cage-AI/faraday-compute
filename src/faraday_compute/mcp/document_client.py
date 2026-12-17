"""Async client for a single operator session and pinned synthetic reader."""

import asyncio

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
    ):
        if type(size) is not int or not 1 <= size <= 32:
            raise ValueError("Use a batch size between 1 and 32")
        if type(wait_ms) is not int or not 0 <= wait_ms <= 100:
            raise ValueError("Use a wait between 0 and 100 milliseconds")
        self._key = Key(run_id=run_id, sha256=sha256, evidence_kind="synthetic")
        if not isinstance(compute_target, str) or not compute_target:
            raise ValueError("Select one compute target")
        self._target = compute_target
        self._client = client
        self._size = size
        self._wait = wait_ms / 1000
        self._pending = []
        self._tasks = set()
        self._timer = None
        self._loop = None
        self._closed = False
        self._slots = asyncio.Semaphore(8)

    async def __aenter__(self):
        if self._loop is not None:
            raise RuntimeError("Use a fresh batcher per session")
        self._loop = asyncio.get_running_loop()
        return self

    async def __aexit__(self, *args):
        self._closed = True
        self._flush()
        if self._tasks:
            await asyncio.gather(*self._tasks)

    async def predict(self, prompt: str) -> Answer | None:
        """Validate before enqueueing so one malformed record cannot fail its neighbors."""
        if self._closed or self._loop is not asyncio.get_running_loop():
            raise RuntimeError("Use async with inside the connected MCP session")
        Record.parse(prompt)
        if len(self._tasks) >= 32:
            raise asyncio.QueueFull("Too many outstanding document batches")
        future = self._loop.create_future()
        self._pending.append((prompt, future))
        if len(self._pending) == self._size:
            self._flush()
        elif self._timer is None:
            self._timer = self._loop.call_later(self._wait, self._flush)
        return await future

    def _flush(self):
        if self._timer is not None:
            self._timer.cancel()
            self._timer = None
        batch, self._pending = self._pending, []
        if batch:
            task = asyncio.create_task(self._send(batch))
            self._tasks.add(task)
            task.add_done_callback(self._tasks.discard)

    async def _send(self, batch):
        try:
            async with self._slots:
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
        except asyncio.CancelledError:
            for _, future in batch:
                future.cancel()
            raise
        except Exception:
            for _, future in batch:
                if not future.done():
                    future.set_exception(RuntimeError("Document prediction failed"))
