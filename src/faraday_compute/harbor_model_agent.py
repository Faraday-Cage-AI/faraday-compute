"""Fixed Harbor agent: model calls go through Faraday's private dispatch channel."""

import asyncio
import socket
from contextlib import suppress

from harbor.agents.base import BaseAgent
from harbor.models.verifier.result import VerifierResult
from harbor.verifier.base import BaseVerifier

from . import harbor_channel
from .environment_runtime import NativeReplaySession, ReplaySession, parse_action
from .harbor_recorded import RecordedEnvironment, source_task

_POOLS = {}


def channel_pool(descriptors):
    key = tuple(descriptors)
    if (
        not 1 <= len(key) <= 4
        or len(set(key)) != len(key)
        or any(type(fd) is not int for fd in key)
    ):
        raise ValueError("Use the inherited Faraday channels")
    if key not in _POOLS:
        queue = asyncio.Queue()
        for fd in key:
            queue.put_nowait(fd)
        _POOLS[key] = queue
    return _POOLS[key]


class ModelEnvironment(RecordedEnvironment):
    async def start(self, force_build=False):
        self._eligibility, self._manifest, task = source_task(self._binding)
        self._maximum_steps = len(task["calls"]) + 1
        self._protocol = self._binding["protocol"]
        self._session = (
            NativeReplaySession(task) if self._protocol == "native_tools" else ReplaySession(task)
        )

    def respond(self, message, finish_reason=None):
        if self._session is None:
            raise ValueError("Recorded environment is not running")
        self._eligibility.require(self._manifest)
        try:
            if finish_reason in {"length", "content_filter", "error"}:
                raise ValueError("Incomplete model response cannot complete a task")
            self._session.step(
                message if self._protocol == "native_tools" else parse_action(message["content"])
            )
        except (ValueError, TypeError, RecursionError):
            self._session.status = "invalid_action"


class ModelAgent(BaseAgent):
    def __init__(self, *, channel_fds, **kwargs):
        super().__init__(skip_model_parsing=True, **kwargs)
        self._channels = channel_pool(channel_fds)

    @staticmethod
    def name():
        return "faraday-governed-model"

    def version(self):
        return "0.2.0"

    async def setup(self, environment):
        if not self.model_name or type(environment) is not ModelEnvironment:
            raise ValueError("Use the fixed Faraday model environment")

    async def run(self, instruction, environment, context):
        # No provider client is created here. The parent constructs every prompt from
        # its own reviewed task/session and owns authorization, budgets and trace capture.
        fd = await self._channels.get()
        finished = False
        with socket.fromfd(fd, socket.AF_UNIX, socket.SOCK_STREAM) as channel:
            try:
                channel.settimeout(620)
                for step in range(1, environment._maximum_steps + 1):
                    await asyncio.to_thread(
                        harbor_channel.send,
                        channel,
                        {
                            "model": self.model_name,
                            "task_id": environment._binding["task_id"],
                            "step": step,
                        },
                    )
                    response = await asyncio.to_thread(harbor_channel.receive, channel)
                    if (
                        set(response) != {"message", "finished", "finish_reason"}
                        or type(response["finished"]) is not bool
                        or not isinstance(response["finish_reason"], (str, type(None)))
                    ):
                        raise ValueError("Invalid Faraday model response")
                    environment.respond(response["message"], response["finish_reason"])
                    if response["finished"] != (environment._session.status != "running"):
                        raise ValueError("Recorded workflow state diverged")
                    if response["finished"]:
                        finished = True
                        return
                raise ValueError("Recorded workflow did not terminate within its allowance")
            finally:
                if finished:
                    self._channels.put_nowait(fd)
                else:
                    # A cancelled read may still be running in a thread. Never lend
                    # this channel to another trial with an unread response on it.
                    with suppress(OSError):
                        channel.shutdown(socket.SHUT_RDWR)


class ModelVerifier(BaseVerifier):
    async def verify(self):
        source_task(self.environment._binding)
        session = self.environment._session
        if session is None or session.status == "running":
            raise ValueError("Recorded model rollout is incomplete")
        return VerifierResult(rewards={"reward": float(session.status == "passed")})
