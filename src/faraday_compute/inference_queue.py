"""Bounded pre-dispatch waiting inside one operator process."""

import asyncio
import time
from dataclasses import dataclass, field
from uuid import uuid4

from fastapi import HTTPException
from starlette.concurrency import run_in_threadpool

from .inference_models import InferenceError


@dataclass(eq=False)
class _Waiter:
    owner: str
    endpoint: str
    wake: asyncio.Event = field(default_factory=asyncio.Event)


class InferenceQueue:
    """Only the ASGI loop touches the wait list. The database admits every call."""

    max_waiting = 32
    per_owner = 2

    def __init__(self, draining):
        self.draining = draining
        self.waiting: list[_Waiter] = []

    @staticmethod
    def reject(message, status=429):
        raise HTTPException(
            status,
            message,
            headers={"Retry-After": "1", "X-Faraday-Request-Accepted": "false"},
        )

    def notify(self, endpoint):
        for waiter in self.waiting:
            if waiter.endpoint == endpoint and not waiter.wake.is_set():
                waiter.wake.set()
                break

    async def pause(self, slot, deadline):
        if (
            len(self.waiting) >= self.max_waiting
            or sum(w.owner == slot.owner for w in self.waiting) >= self.per_owner
        ):
            self.reject("The waiting list is full. No model call was made.")
        slot.wake.clear()
        self.waiting.append(slot)
        try:
            # A stream or another process can free capacity without notifying us.
            # Stagger fallback checks and bound them to avoid a burst of writers.
            delay = 0.5 + 0.05 * (len(self.waiting) - 1)
            try:
                await asyncio.wait_for(slot.wake.wait(), min(delay, deadline - time.monotonic()))
            except TimeoutError:
                pass
        finally:
            self.waiting.remove(slot)

    async def complete(self, service, request, body, identifier, seconds, **options):
        if not seconds:
            result = await run_in_threadpool(service.complete, body, identifier, **options)
            self.notify(result["faraday"]["endpoint"])
            return result

        deadline = time.monotonic() + seconds
        principal = request.state.principal
        owner = options["application"] or principal.get("email") or "operator"
        identifier = identifier or str(uuid4())
        target, alias = await run_in_threadpool(
            service.route_request, body, options["expected_alias_digest"]
        )
        if alias:
            options["expected_alias_digest"] = alias["digest"]
        slot = _Waiter(owner, target.model)

        def check():
            if self.draining.is_set():
                self.reject("Workspace is restarting. No model call was made.", 503)
            if principal.get("expires_at") and principal["expires_at"] <= time.time():
                raise HTTPException(401, "Sign in again. No model call was made.")
            if time.monotonic() >= deadline:
                self.reject("The model is still busy. No model call was made.")

        while True:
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
