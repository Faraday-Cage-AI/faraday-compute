"""Short, opt-in collection window for independent requests on one warm session."""

import asyncio
import re
from collections.abc import Callable
from dataclasses import dataclass, field

from fastapi import HTTPException, Request
from starlette.concurrency import run_in_threadpool

from .inference_credentials import InferenceCredentialError
from .inference_models import InferenceError
from .inference_packed import PromptBatch, dispatch_batch
from .trace_context import TraceContext

# Only a busy endpoint before the admission transaction committed can wait.
WAIT_FOR_ENDPOINT = object()


@dataclass
class Member:
    prompt: str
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

    @staticmethod
    def key(request, body, window, options):
        if (
            not window
            or not re.fullmatch(r"managed-[a-f0-9]{32}", body.model)
            or not body.max_tokens
            or body.tools
            or len(body.messages) != 1
            or body.messages[0].role != "user"
            or not body.messages[0].content.strip()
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

    async def offer(self, service, request, body, identifier, window, options, check, key):
        group = self.collecting.get(key)
        leader = group is None
        if leader:
            if len(self.collecting) >= 32:
                return None
            group = self.collecting[key] = Group(options.get("application"))
        if identifier in group.members:
            raise InferenceError(409, "This request ID is already waiting", identifier)
        future = asyncio.get_running_loop().create_future()
        group.members[identifier] = Member(
            body.messages[0].content, options.get("parent"), check, request, future
        )
        if len(group.members) == 4:
            del self.collecting[key]
            group.full.set()
        if leader:
            await self._lead(service, body, key, group, window)
        result = await future
        if isinstance(result, InferenceError):
            raise result
        return result

    async def _lead(self, service, body, key, group, window):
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
            batch = PromptBatch(
                model=body.model,
                max_tokens=body.max_tokens,
                items=[{"id": i, "prompt": m.prompt} for i, m in group.members.items()],
            )
            # If the leader is cancelled while the thread runs, treat the outcome
            # as unknown. Only a confirmed pre-admission rejection may fall back.
            dispatched = True
            result = await run_in_threadpool(dispatch_batch, service, batch, group=group)
            mapped = {row["id"]: row for row in result["items"]}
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
