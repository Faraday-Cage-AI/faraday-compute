"""Bounded, request-scoped delivery for a single continuous Transformers decoder."""

import copy
import math
import threading
import time
from collections import deque
from dataclasses import dataclass
from uuid import uuid4

from fastapi import HTTPException

from .inference_batch import BatchOwner
from .inference_capacity import MAX_BATCH_SIZE, MAX_PADDED_TOKENS

_PAGE = 32


def _capacity(size, width):
    # Individual prompts cannot share a partial tail page. Round each row up,
    # but never allocate more than the worker's full token envelope.
    return min(width * math.ceil(size / _PAGE), MAX_PADDED_TOKENS // _PAGE)


def _start(runtime, width):
    # Load the training extra only on the GPU worker. SDPA keeps the existing
    # attention implementation for the separate packed evaluation path.
    from transformers import ContinuousBatchingConfig

    size = runtime.context_limit
    generation = copy.deepcopy(runtime.model.generation_config)
    generation.do_sample = False
    generation.use_cache = True
    # Explicitly size the cache. Never let a small candidate allocate the
    # remainder of the GPU or reuse prompt blocks across independent callers.
    config = ContinuousBatchingConfig(
        page_size=_PAGE,
        num_blocks=_capacity(size, width),
        max_batch_tokens=min(512, max(width, width * size)),
        max_requests_per_batch=width,
        max_queue_size=width,
        allow_block_sharing=False,
        auto_switch_to_flash=False,
        drop_unsupported_processors=False,
        use_async_batching=False,
        use_cuda_graph=False,
        default_compile_level=0,
    )
    with runtime.torch.inference_mode():
        manager = runtime.model.init_continuous_batching(
            generation_config=generation, continuous_batching_config=config
        )
        manager.start()
    return manager


@dataclass(eq=False)
class _Pending:
    prompt: list[int]
    limit: int
    deadline: float
    output: object | None = None

    @property
    def pages(self):
        return math.ceil((len(self.prompt) + self.limit) / _PAGE)


class ContinuousBatcher:
    """One warm decoder, one result reader and a private mailbox per caller.

    A waiting caller reads the next finished row on behalf of the cohort.
    No global FIFO response order, background request backlog or retries.
    """

    def __init__(self, width, *, owner):
        if not 2 <= width <= MAX_BATCH_SIZE:
            raise ValueError("Invalid continuous batch width")
        if owner.context_limit * 2 > MAX_PADDED_TOKENS or (
            owner.context_limit * width > MAX_PADDED_TOKENS
            and not owner.limits.continuous_page_admission
        ):
            raise ValueError("Continuous cache exceeds the worker limit")
        self._owner = BatchOwner(owner)
        self._capacity = _capacity(owner.context_limit, width)
        self._waiting: deque[_Pending] = deque()
        self.width = width
        self._slots = threading.BoundedSemaphore(width)
        self._ready = threading.Condition()
        self._pending: dict[str, _Pending] = {}
        self._manager = None
        self._reading = False
        self._draining = False
        self._closed = False

    def complete(self, runtime, request, limit):
        self._owner.check(runtime)
        if not self._slots.acquire(blocking=False):
            raise HTTPException(429, "Candidate is busy", headers={"Retry-After": "1"})
        try:
            deadline = min(
                time.monotonic() + runtime.limits.generation_timeout_seconds,
                runtime.lease_deadline,
            )
            with runtime.tokenizer_lock:
                self._owner.check(runtime)
                runtime._available()
                inputs = runtime._inputs(request)
            runtime.check_size(inputs["input_ids"].shape[-1], limit)
            if not runtime._can_repad([inputs]):
                raise HTTPException(422, "Unsupported continuous input or model configuration")
            row = _Pending(inputs["input_ids"][0].tolist(), limit, deadline)
            result = self._submit(runtime, row)
            self._owner.check(runtime)
            runtime._check_deadline(deadline)
            response = runtime._response(result, len(row.prompt))
            self._owner.check(runtime)
            runtime._check_deadline(deadline)
            return response
        finally:
            self._slots.release()

    def _admit(self, runtime, row):
        # The caller holds _ready and one of at most width slots. Waiting for
        # pages consumes the original deadline, never a generation allowance.
        self._waiting.append(row)
        try:
            while True:
                self._owner.check(runtime)
                if self._closed or self._draining:
                    raise HTTPException(503, "Continuous decoder unavailable")
                runtime._check_deadline(row.deadline)
                if runtime.used >= runtime.limits.max_requests:
                    raise HTTPException(429, "Candidate request allowance exhausted")
                if self._waiting[0] is row:
                    live = sum(other.pages for other in self._pending.values())
                    if live + row.pages <= self._capacity:
                        return
                self._ready.wait(row.deadline - time.monotonic())
        finally:
            self._waiting.remove(row)
            if self._waiting:
                self._ready.notify_all()

    def _submit(self, runtime, row):
        key = uuid4().hex
        with self._ready:
            self._admit(runtime, row)
            if not self._pending and not runtime.lock.acquire(blocking=False):
                raise HTTPException(429, "Candidate is busy", headers={"Retry-After": "1"})
            try:
                if self._manager is None:
                    self._manager = _start(runtime, self.width)
                # Initialization can outlive the worker that admitted this row.
                self._owner.check(runtime)
                runtime._check_deadline(row.deadline)
                self._pending[key] = row
                runtime.used += 1
                if (
                    self._manager.add_request(row.prompt, request_id=key, max_new_tokens=row.limit)
                    != key
                ):
                    raise RuntimeError("Request was not accepted")
                return self._wait(runtime, key, row)
            except HTTPException:
                raise
            except Exception:
                self._draining = True
                raise HTTPException(503, "Continuous generation failed") from None
            finally:
                self._pending.pop(key, None)
                if not self._pending:
                    try:
                        if self._draining:
                            self._stop()
                            self._draining = False
                    finally:
                        runtime.lock.release()
                self._ready.notify_all()

    def _wait(self, runtime, key, row):
        while row.output is None:
            remaining = min(row.deadline, runtime.lease_deadline) - time.monotonic()
            if remaining <= 0 or time.time() >= runtime.limits.expires_at:
                # Cancellation is asynchronous. Drain any unaffected requests
                # and retire this manager before admitting replacements.
                self._draining = True
                self._manager.cancel_request(key)
                raise HTTPException(504, "Candidate generation deadline reached")
            if self._closed or not self._manager.is_running():
                raise RuntimeError("Decoder stopped")
            wait = min(0.025, remaining)
            if self._reading:
                self._ready.wait(wait)
                continue
            self._reading = True
            try:
                # Allow new arrivals during every decode step. Route by an
                # internal ID, never by prompt, caller-supplied ID or position.
                self._ready.release()
                try:
                    answer = self._manager.get_result(timeout=wait)
                finally:
                    self._ready.acquire()
                if answer is not None:
                    target = self._pending.get(answer.request_id)
                    if target is not None:
                        target.output = answer
            finally:
                self._reading = False
                self._ready.notify_all()
        # get_result releases the condition. A concurrent shutdown may
        # have won even when the decoder returned a valid answer.
        if self._closed:
            raise RuntimeError("Decoder stopped")
        output = row.output
        if (
            output.error is not None
            or output.status.name != "FINISHED"
            or output.prompt_ids != row.prompt
            or not 1 <= len(output.generated_tokens) <= row.limit
        ):
            raise RuntimeError("Invalid decoder response")
        return output.generated_tokens

    def _stop(self):
        if self._manager is not None:
            self._manager.stop(hard_stop=True)
            self._manager = None

    def suspend(self, runtime):
        # Only called with the worker's exclusive generation lock held.
        self._owner.check(runtime)
        with self._ready:
            self._stop()

    def close(self, runtime):
        self._owner.check(runtime, closing=True)
        with self._ready:
            self._closed = True
            self._draining = True
            if not self._pending:
                self._stop()
            self._ready.notify_all()
