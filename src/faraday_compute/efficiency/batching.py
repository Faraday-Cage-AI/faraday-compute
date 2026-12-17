"""Coalesce live structured decisions for one operator and one pinned archive."""

import asyncio
from abc import ABC, abstractmethod
from typing import TYPE_CHECKING, Literal
from uuid import UUID

from pydantic import TypeAdapter

from ..learning_models import Digest
from . import distill
from .codec import LABELS
from .try_head import BatchPrediction, Trial

if TYPE_CHECKING:
    from httpx import AsyncClient


class BatchError(RuntimeError):
    """No valid decision was received. The client never retries automatically."""


_TIMEOUT = 15.0
_Batch = list[tuple[dict, asyncio.Future]]


class _Batcher(ABC):
    def __init__(self, client: "AsyncClient", wait_ms: int, max_pending: int, max_in_flight: int):
        if type(wait_ms) is not int or not 0 <= wait_ms <= 50:
            raise ValueError("Collection delay must be 0 to 50 ms")
        if type(max_pending) is not int or not 1 <= max_pending <= 1024:
            raise ValueError("Pending limit must be 1 to 1024 decisions")
        if type(max_in_flight) is not int or not 1 <= max_in_flight <= 1024:
            raise ValueError("Concurrent batches must be 1 to 1024")
        self._max_in_flight = max_in_flight
        self._ready = False
        self._client = client
        self._wait = wait_ms / 1000
        self._limit = max_pending
        self._pending = 0
        self._queue: _Batch = []
        self._timer: asyncio.TimerHandle | None = None
        self._jobs: dict[asyncio.Task, _Batch] = {}
        self._loop: asyncio.AbstractEventLoop | None = None
        self._closed = False

    _url: str

    @abstractmethod
    def _row(self, example: dict) -> dict: ...

    @abstractmethod
    def _payload(self, rows: list[dict]) -> dict: ...

    @abstractmethod
    def _answers(self, rows: list[dict], raw: dict) -> list: ...

    async def __aenter__(self):
        if self._loop is not None:
            raise RuntimeError("Create a new batcher per session")
        self._loop = asyncio.get_running_loop()
        return self

    async def __aexit__(self, *exc):
        self._closed = True
        self._flush()
        try:
            while self._jobs:
                # Yield even when every task is done but completion callbacks are queued.
                await asyncio.wait(self._jobs)
        except BaseException:
            self._ready = False
            for _, future in self._queue:
                future.cancel()
            self._pending -= len(self._queue)
            self._queue.clear()
            for task, batch in self._jobs.items():
                # A task cancelled before its first tick never enters _send.
                for _, future in batch:
                    future.cancel()
                task.cancel()
            if self._jobs:
                await asyncio.gather(*self._jobs, return_exceptions=True)
            raise

    async def predict(self, example: dict):
        """Return the matching label or inventory list. Refuse excess work immediately."""
        loop = asyncio.get_running_loop()
        if self._closed or loop is not self._loop:
            raise RuntimeError("Call predict inside the batcher's async context")
        if self._pending >= self._limit:
            raise asyncio.QueueFull
        row = self._row(example)
        future = loop.create_future()
        self._queue.append((row, future))
        self._pending += 1
        if not self._wait or len(self._queue) >= min(32, self._limit):
            self._flush()
        elif self._timer is None and not self._ready:
            self._timer = loop.call_later(self._wait, self._flush)
        # Backpressure must not renew the timeout for every wave of requests.
        # Give each caller its own clock so an old row cannot time out newer ones.
        try:
            async with asyncio.timeout(self._wait + _TIMEOUT):
                return await future
        except TimeoutError:
            raise BatchError("Could not verify this batch") from None
        finally:
            if future.cancelled():
                # Rows already handed to a POST keep their slots until it ends.
                for i, (_, waiting) in enumerate(self._queue):
                    if waiting is future:
                        del self._queue[i]
                        self._pending -= 1
                        if not self._queue:
                            self._flush()  # Clear readiness and the collection timer.
                        break

    def _flush(self):
        if self._timer is not None:
            self._timer.cancel()
            self._timer = None
        # Under load leave rows together until a transport slot opens. This
        # lets the next request absorb the backlog instead of dispatching
        # many small POSTs that compete for the same operator CPU.
        while self._queue and len(self._jobs) < self._max_in_flight:
            batch, self._queue = self._queue[:32], self._queue[32:]
            task = asyncio.create_task(self._send(batch))
            self._jobs[task] = batch
            task.add_done_callback(self._finished)
        self._ready = bool(self._queue)

    def _finished(self, task):
        del self._jobs[task]
        if self._ready:
            self._flush()

    async def _send(self, batch):
        live = [(row, future) for row, future in batch if not future.done()]
        try:
            if not live:
                return
            rows = [r for r, _ in live]
            async with asyncio.timeout(_TIMEOUT):
                response = await self._client.post(
                    self._url,
                    json=self._payload(rows),
                    follow_redirects=False,
                )
            raw = response.raise_for_status().json()
            if (
                raw.get("execution") != "operator_cpu"
                or type(raw.get("provider_requests")) is not int
                or raw["provider_requests"] != 0
            ):
                raise BatchError
            answers = self._answers(rows, raw)
            if len(answers) != len(rows):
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


class DecisionBatcher(_Batcher):
    """Pass a dedicated, pre-authenticated httpx client and an archive from /heads.

    Each instance belongs to one event loop, principal, workspace and model.
    The caller retains ownership of the HTTP client. Use as an async context manager.
    """

    _url = "/v1/operator/inference-study/predict-batch"

    def __init__(
        self,
        client: "AsyncClient",
        archive: str,
        *,
        wait_ms: int = 20,
        max_pending: int = 256,
        max_in_flight: int | None = None,
    ):
        super().__init__(
            client, wait_ms, max_pending, max_pending if max_in_flight is None else max_in_flight
        )
        self._archive = TypeAdapter(Digest).validate_python(archive)

    def _row(self, example):
        return Trial(archive=self._archive, example=example).example.model_dump(mode="json")

    def _payload(self, rows):
        return {"archive": self._archive, "examples": rows}

    def _answers(self, rows, raw):
        if raw.get("archive") != self._archive:
            raise BatchError
        result = BatchPrediction.model_validate(raw)
        answers = result.model_dump(mode="json")["predictions"]
        if any(
            (not isinstance(answer, list))
            if row["task"] == "lookup"
            else answer not in LABELS[row["task"]]
            for row, answer in zip(rows, answers, strict=True)
        ):
            raise BatchError
        return answers


_ROW = TypeAdapter(distill.Row)


class StudentBatcher(_Batcher):
    """One completed synthetic student per dedicated, authenticated operator client.

    Copy the run ID, teacher precision and SHA-256 from the same Studio result.
    Each decision costs one queue slot, even after a request has been dispatched.
    Allow one outstanding POST by default. Pending rows form the next batch
    while the server is busy. Increase max_in_flight for a high-latency link.
    """

    _url = "/v1/operator/inference-study/predict-student"

    def __init__(
        self,
        client: "AsyncClient",
        *,
        run_id: UUID | str,
        bits: Literal[4, 8, 16],
        sha256: str,
        evidence_kind: Literal["synthetic"],
        wait_ms: int = 20,
        max_pending: int = 256,
        max_in_flight: int = 1,
    ):
        super().__init__(client, wait_ms, max_pending, max_in_flight)
        self._pin = distill.Student(
            run_id=run_id, bits=bits, sha256=sha256, evidence_kind=evidence_kind
        ).model_dump(mode="json")

    def _row(self, example):
        return _ROW.validate_python(example)

    def _payload(self, rows):
        return {**self._pin, "rows": rows}

    def _answers(self, rows, raw):
        if any(raw.get(k) != v for k, v in self._pin.items()):
            raise BatchError
        return distill.Prediction.model_validate(raw).predictions
