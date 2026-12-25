"""Short, opt-in collection window for independent requests on one warm session."""

import asyncio
import re
from collections import OrderedDict
from collections.abc import Callable
from dataclasses import dataclass, field

from fastapi import HTTPException, Request
from starlette.concurrency import run_in_threadpool

from .inference_capacity import MAX_BATCH_SIZE
from .inference_credentials import InferenceCredentialError
from .inference_models import ChatRequest, InferenceError
from .inference_packed import dispatch_conversations
from .trace_context import TraceContext

# Only a busy endpoint before the admission transaction committed can wait.
WAIT_FOR_ENDPOINT = object()


@dataclass
class Member:
    body: ChatRequest
    parent: TraceContext | None
    check: Callable[[], None]
    request: Request
    future: asyncio.Future


@dataclass
class Group:
    application: str | None
    members: dict[str, Member] = field(default_factory=dict)
    admitted: bool = False
    full: asyncio.Event = field(default_factory=asyncio.Event)

    def check(self):
        for member in self.members.values():
            if member.future.cancelled():
                raise HTTPException(499, "A caller left before admission")
            member.check()


class WarmBatches:
    """One ASGI loop. A leader dispatches and routes replies by durable request UUID."""

    def __init__(self):
        self.collecting = {}
        self.widths = {}
        self.sizing = asyncio.Lock()
        self.arrivals = OrderedDict()

    def window_ms(self, key, now: float) -> int:
        """Limit sparse traffic to 2 ms. Give close arrivals up to 24 ms to fill.

        Keys are the existing application, principal, immutable endpoint and request
        constraints. Only initial arrivals count, never internal admission retries.
        """
        while self.arrivals and now - next(iter(self.arrivals.values())) > 0.024:
            self.arrivals.popitem(last=False)
        previous = self.arrivals.pop(key, None)
        self.arrivals[key] = now
        if len(self.arrivals) > 128:
            self.arrivals.popitem(last=False)
        return 2 if previous is None else 24

    @staticmethod
    def key(request, body, window, options):
        if (
            not window
            or not (
                re.fullmatch(r"managed-[a-f0-9]{32}", body.model)
                or (options.get("application") and body.model.startswith("orders-"))
            )
            or not body.max_tokens
            or body.stream
            or body.tools
            or any(m.tool_calls or m.role == "tool" for m in body.messages)
            or body.messages[-1].role != "user"
            or not body.messages[-1].content.strip()
            or options.get("provider_key")
            or options.get("expected_alias_digest")
        ):
            return None
        principal = request.state.principal
        return (
            options.get("application"),
            principal.get("method"),
            principal.get("email"),
            body.model,
            body.max_tokens,
            window,
        )

    async def width(self, service, body, application):
        # Read the immutable size limits once per session and application. Concurrent
        # lookups for every row can split a burst across separate collection windows.
        # Only the width is cached. Admission rechecks access and limits for each row.
        key = body.model, application
        if key not in self.widths:
            async with self.sizing:
                if key not in self.widths:
                    width = await run_in_threadpool(self._width, service, body, application)
                    if len(self.widths) >= 128:
                        del self.widths[next(iter(self.widths))]
                    self.widths[key] = width
        return self.widths[key]

    @staticmethod
    def _width(service, body, application):
        if application:
            with service.store.connection() as db:
                db.execute("BEGIN")
                _, spec, profile, _ = service.credentials._request(db, application, body)
            limit = spec.max_concurrency
        else:
            profile = service.endpoint(body.model, usage=False)
            limit = MAX_BATCH_SIZE
        if body.model.startswith("orders-"):
            from .order_session import LOCAL_KEY

            if profile["config"].get("api_key_env") != LOCAL_KEY:
                return 1
        if profile["budget"]:
            limit = min(limit, profile["budget"]["config"]["max_concurrency"])
        return min(limit, profile["config"]["limits"]["max_concurrency"])

    async def offer(self, service, request, body, identifier, window, options, check, key, width):
        group = self.collecting.get(key)
        leader = group is None
        if leader:
            if len(self.collecting) >= 32:
                return None
            group = self.collecting[key] = Group(options.get("application"))
        if identifier in group.members:
            raise InferenceError(409, "This request ID is already waiting", identifier)
        future = asyncio.get_running_loop().create_future()
        group.members[identifier] = Member(body, options.get("parent"), check, request, future)
        if len(group.members) == width:
            del self.collecting[key]
            group.full.set()
        if leader:
            await self._lead(service, key, group, window)
        result = await future
        if isinstance(result, InferenceError):
            raise result
        return result

    async def _lead(self, service, key, group, window):
        replies = {}
        dispatched = False
        try:
            try:
                async with asyncio.timeout(window / 1000):
                    await group.full.wait()
            except TimeoutError:
                pass
            if self.collecting.get(key) is group:
                del self.collecting[key]
            if len(group.members) < 2:
                return
            for member in group.members.values():
                if member.future.cancelled() or await member.request.is_disconnected():
                    return
            group.check()
            # If the leader is cancelled while the thread runs, treat the outcome
            # as unknown. Only a confirmed pre-admission rejection may fall back.
            dispatched = True
            result = await run_in_threadpool(
                dispatch_conversations,
                service,
                list(group.members),
                [m.body for m in group.members.values()],
                group=group,
            )
            mapped = {row["id"]: row.get("review", row) for row in result["items"]}
            if len(mapped) == len(result["items"]) and mapped.keys() == group.members.keys():
                replies = mapped
        except (InferenceError, InferenceCredentialError, HTTPException) as exc:
            dispatched = group.admitted
            if not dispatched and isinstance(exc, InferenceError) and exc.code == "endpoint_busy":
                replies = dict.fromkeys(group.members, WAIT_FOR_ENDPOINT)
        finally:
            if self.collecting.get(key) is group:
                del self.collecting[key]
            for identifier, member in group.members.items():
                if not member.future.done():
                    result = replies.get(identifier)
                    if result is None and dispatched:
                        result = InferenceError(
                            502, "Check this request receipt before retrying.", identifier
                        )
                    member.future.set_result(result)
