"""Harbor environment, reference agent and verifier for approved recorded workflows.

The environment exposes structured actions only. It is not a shell/container sandbox,
does not run customer code, and cannot call a live customer system. The reference agent
checks scaffolding consistency; it is deliberately not a model-performance benchmark.
"""

import json
from pathlib import Path

from harbor.agents.base import BaseAgent
from harbor.environments.base import BaseEnvironment
from harbor.environments.capabilities import EnvironmentCapabilities
from harbor.models.verifier.result import VerifierResult
from harbor.verifier.base import BaseVerifier

from .config import Settings
from .environment_data import EnvironmentStore
from .environment_runtime import ReplaySession
from .source_eligibility import SourceEligibility


def source_task(binding):
    settings = Settings(data_dir=Path(binding["data_dir"]), tenant=binding["tenant"])
    artifacts = EnvironmentStore(settings.data_dir / settings.tenant / "sources")
    manifest = artifacts.load("environments", binding["environment_id"])
    if (
        manifest["policy"]["tenant"] != settings.tenant
        or binding["split"] not in {"train", "dev", "test"}
        or manifest["files"].get(f"{binding['split']}.tasks.jsonl") != binding["dataset_sha256"]
    ):
        raise ValueError("Harbor source boundary changed")
    eligibility = SourceEligibility(settings)
    eligibility.require(manifest)
    tasks = artifacts.tasks(binding["environment_id"], binding["split"])
    matches = [task for task in tasks if task["id"] == binding["task_id"]]
    if len(matches) != 1:
        raise ValueError("Harbor task is not in the selected source partition")
    return eligibility, manifest, matches[0]


class RecordedEnvironment(BaseEnvironment):
    @staticmethod
    def type():
        return "faraday-recorded-path"

    @property
    def capabilities(self):
        return EnvironmentCapabilities(disable_internet=True)

    def _validate_definition(self):
        self._binding = json.loads((self.environment_dir / "source.json").read_text())
        self._session = None

    async def start(self, force_build=False):
        self._eligibility, self._manifest, task = source_task(self._binding)
        self._session = ReplaySession(task)

    def act(self, action):
        if self._session is None:
            raise ValueError("Recorded environment is not running")
        self._eligibility.require(self._manifest)
        result = self._session.step(action)
        # Correctness and reference answers never enter model-visible observations.
        return {key: result[key] for key in ("observation", "terminated")}

    async def stop(self, delete=True):
        self._session = None

    def is_path_mounted(self, environment_path, host_path):
        # The only logs are written directly by our host-side agent. No remote files exist.
        return (
            str(environment_path) == "/logs/agent" and Path(host_path) == self.trial_paths.agent_dir
        )

    async def exec(self, *args, **kwargs):
        raise ValueError("Recorded workflows do not execute shell commands")

    async def upload_file(self, *args, **kwargs):
        raise ValueError("Recorded workflows do not accept file transfers")

    upload_dir = upload_file
    download_file = upload_file
    download_dir = upload_file


class ReferenceAgent(BaseAgent):
    @staticmethod
    def name():
        return "faraday-reference-consistency"

    def version(self):
        return "0.1.0"

    async def setup(self, environment):
        if self.model_name or type(environment) is not RecordedEnvironment:
            raise ValueError("Reference checks accept no model or external environment")

    async def run(self, instruction, environment, context):
        _, _, task = source_task(environment._binding)
        for call in task["calls"]:
            environment.act({"tool": call["name"], "arguments": call["arguments"]})
        environment.act({"final": task["expected"]})
        (self.logs_dir / "reference.json").write_text(
            json.dumps(
                {
                    "task_id": task["id"],
                    "actions": len(task["calls"]) + 1,
                    "kind": "reference-consistency",
                    "model_requests": 0,
                }
            )
        )


class RecordedVerifier(BaseVerifier):
    async def verify(self):
        source_task(self.environment._binding)
        if self.environment._session is None:
            raise ValueError("Recorded environment is not running")
        return VerifierResult(rewards={"reward": self.environment._session.reward})
