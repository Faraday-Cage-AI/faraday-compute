"""Coalesce synchronous calls on one loaded model without a background runner."""

import threading
import time
from dataclasses import dataclass

from fastapi import HTTPException

from .inference_capacity import MAX_BATCH_SIZE


@dataclass(eq=False)
class _Ticket:
    limit: int
    request: object
    inputs: object
    deadline: float
    close_at: float
    response: dict | None = None
    error: int | None = None


class InferenceBatcher:
    """The oldest waiter drives one generation. Each caller owns exactly one row."""

    # Separate gateway reservations can stagger callers in the same burst.
    # Start as soon as the batch fills. Single-request profiles bypass this.
    window_seconds = 0.050

    def __init__(self, width):
        if not 2 <= width <= MAX_BATCH_SIZE:
            raise ValueError(f"Inference batches require 2 to {MAX_BATCH_SIZE} slots")
        self.width = width
        self.slots = threading.BoundedSemaphore(width)
        self.ready = threading.Condition()
        self.queue: list[_Ticket] = []
        self.running = False

    def complete(self, runtime, request, limit):
        if not self.slots.acquire(blocking=False):
            raise HTTPException(429, "Candidate is busy", headers={"Retry-After": "1"})
        try:
            start = time.monotonic()
            deadline = min(
                runtime.lease_deadline, start + runtime.limits.generation_timeout_seconds
            )
            # A malformed or oversized prompt must never reject unrelated rows.
            with runtime.tokenizer_lock:
                inputs = runtime._inputs(request)
            runtime.check_size(inputs["input_ids"].shape[-1], limit)
            row = _Ticket(limit, request, inputs, deadline, start + self.window_seconds)
            group = self._join(row)
            if group:
                self._run(runtime, group)
            if row.error:
                raise HTTPException(row.error, "Candidate generation did not complete")
            return row.response
        finally:
            self.slots.release()

    def _join(self, row):
        with self.ready:
            self.queue.append(row)
            self.ready.notify_all()
            while row.response is None and row.error is None:
                now = time.monotonic()
                if row not in self.queue:
                    # The leader has already claimed this request. Never submit it twice.
                    self.ready.wait()
                    continue
                if now >= row.deadline:
                    self.queue.remove(row)
                    self.ready.notify_all()
                    raise HTTPException(504, "Request expired before generation")
                wait = row.deadline - now
                if not self.running and self.queue[0] is row:
                    if now >= row.close_at or len(self.queue) == self.width:
                        group = [r for r in self.queue if r.limit == row.limit and r.deadline > now]
                        group = self._group(group)
                        self.queue = [r for r in self.queue if r not in group]
                        self.running = True
                        return group
                    wait = min(wait, row.close_at - now)
                self.ready.wait(wait)
        return []

    @staticmethod
    def _group(group):
        """Split skewed prompts only when padding dominates a second decode."""
        if len(group) < 2:
            return group
        # A single long row can force every request to process its full width.
        # For a cut after n short prompts, savings are n * (longest - cutoff).
        lengths = [r.inputs["input_ids"].shape[-1] for r in group]
        width = max(lengths)
        saved, cutoff = max((n * (width - size), size) for n, size in enumerate(sorted(lengths), 1))
        # Keep small batches, similar lengths and long completions together.
        # These are conservative heuristics in token positions, not GPU timings.
        if saved < max(1024, 16 * group[0].limit) or saved * 4 < len(group) * width:
            return group
        # Serve the oldest eligible caller first. Others stay in the original
        # queue with their existing slots, deadlines and response ownership.
        short_first = lengths[0] <= cutoff
        return [
            r for r, length in zip(group, lengths, strict=True) if (length <= cutoff) == short_first
        ]

    def _run(self, runtime, group):
        responses = None
        error = 503
        try:
            result = runtime._generate(
                [r.request for r in group],
                prepared=[r.inputs for r in group],
                deadline=min(r.deadline for r in group),
            )
            if len(result) == len(group) and all(isinstance(r, dict) for r in result):
                responses = result
        except HTTPException as exc:
            error = exc.status_code
        except Exception:
            # Never forward a kernel or tokenizer exception to other callers.
            pass
        finally:
            with self.ready:
                for index, ticket in enumerate(group):
                    if responses is not None:
                        ticket.response = responses[index]
                    else:
                        ticket.error = error
                self.running = False
                self.ready.notify_all()
