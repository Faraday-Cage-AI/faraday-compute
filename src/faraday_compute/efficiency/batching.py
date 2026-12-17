"""Coalesce live structured decisions for one operator and one pinned archive."""

import asyncio
from typing import TYPE_CHECKING

from pydantic import TypeAdapter

from ..learning_models import Digest
from .codec import LABELS
from .try_head import BatchPrediction, Trial

if TYPE_CHECKING:
    from httpx import AsyncClient


class BatchError(RuntimeError):
    """No valid decision was received. The client never retries automatically."""


class DecisionBatcher:
    """Pass a dedicated, pre-authenticated httpx client and an archive from /heads.

    Each instance belongs to one event loop, principal, workspace and model.
    The caller retains ownership of the HTTP client. Use as an async context manager.
    """

    def __init__(
        self, client: "AsyncClient", archive: str, *, wait_ms: int = 20, max_pending: int = 256
    ):
        if type(wait_ms) is not int or not 0 <= wait_ms <= 50:
            raise ValueError("Collection delay must be 0 to 50 ms")
        if type(max_pending) is not int or not 1 <= max_pending <= 1024:
            raise ValueError("Pending limit must be 1 to 1024 decisions")
        self._client = client
        self._archive = TypeAdapter(Digest).validate_python(archive)
        self._wait = wait_ms / 1000
        self._limit = max_pending
        self._pending = 0
        self._queue: list[tuple[dict, asyncio.Future]] = []
        self._timer: asyncio.TimerHandle | None = None
        self._jobs: set[asyncio.Task] = set()
        self._loop: asyncio.AbstractEventLoop | None = None
        self._closed = False

    async def __aenter__(self):
        if self._loop is not None:
            raise RuntimeError("Create a new batcher per session")
        self._loop = asyncio.get_running_loop()
        return self

    async def __aexit__(self, *exc):
        self._closed = True
        self._flush()
        if self._jobs:
            await asyncio.gather(*self._jobs)

    async def predict(self, example: dict):
        """Return the matching label or inventory list. Refuse excess work immediately."""
        loop = asyncio.get_running_loop()
        if self._closed or loop is not self._loop:
            raise RuntimeError("Call predict inside the batcher's async context")
        if self._pending >= self._limit:
            raise asyncio.QueueFull
        trial = Trial(archive=self._archive, example=example)
        future = loop.create_future()
        self._queue.append((trial.example.model_dump(mode="json"), future))
        self._pending += 1
        if not self._wait or len(self._queue) >= min(32, self._limit):
            self._flush()
        elif self._timer is None:
            self._timer = loop.call_later(self._wait, self._flush)
        return await future

    def _flush(self):
        if self._timer is not None:
            self._timer.cancel()
            self._timer = None
        if self._queue:
            batch, self._queue = self._queue, []
            task = asyncio.create_task(self._send(batch))
            self._jobs.add(task)
            task.add_done_callback(self._jobs.discard)

    async def _send(self, batch):
        live = [(row, f) for row, f in batch if not f.cancelled()]
        try:
            if not live:
                return
            async with asyncio.timeout(15):
                response = await self._client.post(
                    "/v1/operator/inference-study/predict-batch",
                    json={"archive": self._archive, "examples": [r for r, _ in live]},
                    follow_redirects=False,
                )
            raw = response.raise_for_status().json()
            if (
                raw.get("archive") != self._archive
                or raw.get("execution") != "operator_cpu"
                or raw.get("provider_requests") != 0
            ):
                raise BatchError
            result = BatchPrediction.model_validate(raw)
            answers = result.model_dump(mode="json")["predictions"]
            if len(answers) != len(live) or any(
                (not isinstance(answer, list))
                if row["task"] == "lookup"
                else answer not in LABELS[row["task"]]
                for (row, _), answer in zip(live, answers, strict=True)
            ):
                raise BatchError
            for (_, future), answer in zip(live, answers, strict=True):
                if not future.done():
                    future.set_result(answer)
        except asyncio.CancelledError:
            for _, future in live:
                future.cancel()
            raise
        except Exception:
            # A transport or validation error may contain private request or response text.
            for _, future in live:
                if not future.done():
                    future.set_exception(BatchError("Could not verify this batch"))
        finally:
            self._pending -= len(batch)
