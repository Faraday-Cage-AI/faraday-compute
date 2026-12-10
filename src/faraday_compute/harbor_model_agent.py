"""Fixed Harbor agent: model calls go through Faraday's private dispatch channel."""

import asyncio
import socket

from harbor.agents.base import BaseAgent
from harbor.models.verifier.result import VerifierResult
from harbor.verifier.base import BaseVerifier

from . import harbor_channel
from .environment_runtime import NativeReplaySession, ReplaySession, parse_action
from .harbor_recorded import RecordedEnvironment, source_task


class ModelEnvironment(RecordedEnvironment):
    async def start(self, force_build=False):
        self._eligibility, self._manifest, task = source_task(self._binding)
        self._maximum_steps = len(task["calls"]) + 1
        self._protocol = self._binding["protocol"]
        self._session = (
            NativeReplaySession(task) if self._protocol == "native_tools" else ReplaySession(task)
        )

    def respond(self, message):
        if self._session is None:
            raise ValueError("Recorded environment is not running")
        self._eligibility.require(self._manifest)
        try:
            self._session.step(
                message if self._protocol == "native_tools" else parse_action(message["content"])
            )
        except (ValueError, TypeError, RecursionError):
            self._session.status = "invalid_action"


class ModelAgent(BaseAgent):
    def __init__(self, *, channel_fd, **kwargs):
        super().__init__(skip_model_parsing=True, **kwargs)
        self._channel_fd = channel_fd

    @staticmethod
    def name():
        return "faraday-governed-model"

    def version(self):
        return "0.1.0"

    async def setup(self, environment):
        if not self.model_name or type(environment) is not ModelEnvironment:
            raise ValueError("Use the fixed Faraday model environment")

    async def run(self, instruction, environment, context):
        # No provider client is created here. The parent constructs every prompt from
        # its own reviewed task/session and owns authorization, budgets and trace capture.
        with socket.fromfd(self._channel_fd, socket.AF_UNIX, socket.SOCK_STREAM) as channel:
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
                    set(response) != {"message", "finished"}
                    or type(response["finished"]) is not bool
                ):
                    raise ValueError("Invalid Faraday model response")
                environment.respond(response["message"])
                if response["finished"] != (environment._session.status != "running"):
                    raise ValueError("Recorded workflow state diverged")
                if response["finished"]:
                    return
        raise ValueError("Recorded workflow did not terminate within its allowance")


class ModelVerifier(BaseVerifier):
    async def verify(self):
        source_task(self.environment._binding)
        session = self.environment._session
        if session is None or session.status == "running":
            raise ValueError("Recorded model rollout is incomplete")
        return VerifierResult(rewards={"reward": float(session.status == "passed")})
