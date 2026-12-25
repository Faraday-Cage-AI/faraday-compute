"""Bounded pre-dispatch waiting inside one operator process."""

import asyncio
import time
from dataclasses import dataclass, field
from uuid import uuid4

from fastapi import HTTPException
from starlette.concurrency import run_in_threadpool

from .inference_coalescing import WAIT_FOR_ENDPOINT, WarmBatches
from .inference_models import InferenceError
from .inference_packed import dispatch_batch


@dataclass(eq=False)
class _Waiter:
    owner: str
    endpoint: str
    wake: asyncio.Event = field(default_factory=asyncio.Event)
    batch_key: tuple | None = None
    regroup: bool = False
    rows: int = 1
    private_width: int = 0


class InferenceQueue:
    """Only the ASGI loop touches the wait list. The database admits every call."""

    max_waiting = 32
    per_owner = 2
    probe_seconds = 1.0

    def __init__(self, draining):
        self.draining = draining
        self.batches = WarmBatches()
        self.waiting: list[_Waiter] = []
        self.next_probe: dict[str, float] = {}

    @staticmethod
    def reject(message, status=429):
        raise HTTPException(
            status,
            message,
            headers={"Retry-After": "1", "X-Faraday-Request-Accepted": "false"},
        )

    def notify(self, endpoint):
        if endpoint in self.next_probe:
            self.next_probe[endpoint] = time.monotonic() + self.probe_seconds
        first = None
        waking = 0
        for waiter in self.waiting:
            if waiter.endpoint != endpoint or waiter.wake.is_set():
                continue
            if first is None:
                first = waiter
                waking = 1
                waiter.wake.set()
                if waiter.batch_key is None:
                    break
                continue
            # Reassemble adjacent compatible calls only. Never skip an earlier
            # waiter or count two requests as one slot against the owner's cap.
            if first.batch_key == waiter.batch_key:
                first.regroup = waiter.regroup = True
                waiter.wake.set()
                waking += 1
                if waking < first.private_width:
                    continue
            break

    async def pause(self, slot, deadline):
        # A waiting explicit batch occupies its owner's whole queue allowance.
        # Count every row against the shared bound, including cancelled callers
        # until their cleanup has run.
        owned = [w for w in self.waiting if w.owner == slot.owner]
        limit = self.per_owner
        # A staggered private order burst may have one row in flight. Hold
        # its remaining siblings only while the entire owner queue matches.
        if slot.private_width and all(w.batch_key == slot.batch_key for w in owned):
            limit = max(limit, slot.private_width - 1)
        if (
            sum(w.rows for w in self.waiting) + slot.rows > self.max_waiting
            or sum(w.rows for w in owned) + min(slot.rows, limit) > limit
        ):
            self.reject("The waiting list is full. No model call was made.")
        slot.wake.clear()
        slot.regroup = False
        self.waiting.append(slot)
        self.next_probe.setdefault(slot.endpoint, time.monotonic() + self.probe_seconds)
        try:
            # A stream or another process can free capacity silently. Only one
            # waiter per endpoint probes the ledger after a quiet interval.
            while not slot.wake.is_set() and not self.draining.is_set():
                now = time.monotonic()
                if now >= deadline:
                    return
                probe = self.next_probe[slot.endpoint]
                if now >= probe:
                    self.notify(slot.endpoint)
                    continue
                try:
                    await asyncio.wait_for(slot.wake.wait(), min(deadline, probe) - now)
                except TimeoutError:
                    pass
        finally:
            self.waiting.remove(slot)
            if not any(w.endpoint == slot.endpoint for w in self.waiting):
                self.next_probe.pop(slot.endpoint)

    def admission_check(self, principal, deadline):
        def check():
            if self.draining.is_set():
                self.reject("Workspace is restarting. No model call was made.", 503)
            if principal.get("expires_at") and principal["expires_at"] <= time.time():
                raise HTTPException(401, "Sign in again. No model call was made.")
            if time.monotonic() >= deadline:
                self.reject("The model is still busy. No model call was made.")

        return check

    async def complete_batch(self, service, request, body, seconds, parent):
        if not seconds:
            result = await run_in_threadpool(dispatch_batch, service, body, parent=parent)
            self.notify(body.model)
            return result

        deadline = time.monotonic() + seconds
        principal = request.state.principal
        slot = _Waiter(principal.get("email") or "operator", body.model, rows=len(body.items))
        check = self.admission_check(principal, deadline)
        while True:
            check()
            if await request.is_disconnected():
                raise HTTPException(499, "Client disconnected before admission")
            try:
                result = await run_in_threadpool(
                    dispatch_batch, service, body, parent=parent, admission_check=check
                )
            except InferenceError as exc:
                if not exc.before_reservation or exc.code not in ("endpoint_busy", "budget_busy"):
                    raise
                await self.pause(slot, deadline)
            else:
                self.notify(body.model)
                return result

    async def complete(self, service, request, body, identifier, seconds, *, window=0, **options):
        # Preserve one server clock across pre-admission retries, including worker scheduling.
        options["service_started"] = time.perf_counter()
        if not seconds:
            result = await run_in_threadpool(service.complete, body, identifier, **options)
            self.notify(result["faraday"]["endpoint"])
            return result

        deadline = time.monotonic() + seconds
        principal = request.state.principal
        owner = options["application"] or principal.get("email") or "operator"
        identifier = identifier or str(uuid4())
        target, alias = await run_in_threadpool(
            service.route_request, body, options["expected_alias_digest"], identifier
        )
        if alias:
            options["expected_alias_digest"] = alias["digest"]
        key = None if alias else self.batches.key(request, body, window, options)
        width = 1
        if key:
            width = await self.batches.width(service, body, options["application"])
            key = (*key, width) if width > 1 else None
        private_width = (
            min(width, 8)
            if key and options["application"] and body.model.startswith("orders-")
            else 0
        )
        if key and window == "auto":
            # Keep the stable "auto" grouping key. The leader owns each deadline.
            # Independent edge auth and SQL checks can stagger one burst.
            # Full groups dispatch immediately, even with a wider deadline.
            window = 180 if private_width else self.batches.window_ms(key, time.monotonic())
        slot = _Waiter(owner, target.model, batch_key=key, private_width=private_width)

        check = self.admission_check(principal, deadline)
        collect = key is not None
        while True:
            check()
            if collect:
                reply = await self.batches.offer(
                    service, request, body, identifier, window, options, check, key, width
                )
                if reply is WAIT_FOR_ENDPOINT:
                    check()
                    if await request.is_disconnected():
                        raise HTTPException(499, "Client disconnected before admission")
                    await self.pause(slot, deadline)
                    collect = slot.regroup
                    continue
                if reply is not None:
                    self.notify(target.model)
                    return reply
                check()
            if await request.is_disconnected():
                raise HTTPException(499, "Client disconnected before admission")
            try:
                result = await run_in_threadpool(
                    service.complete, body, identifier, admission_check=check, **options
                )
            except InferenceError as exc:
                # Only these two failures roll back before dispatch. Never repeat
                # a provider call, an ambiguous result or a denied allowance.
                if not exc.before_reservation or exc.code not in ("endpoint_busy", "budget_busy"):
                    raise
            else:
                self.notify(target.model)
                return result
            await self.pause(slot, deadline)
            collect = slot.regroup
