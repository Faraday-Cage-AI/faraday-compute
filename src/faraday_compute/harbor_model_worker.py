"""Pinned internal Harbor job for actual model-driven recorded workflow comparisons."""

import asyncio
import importlib.metadata
import json
import os
import socket
import sys
from pathlib import Path

from . import harbor_channel
from .harbor_bridge import HARBOR_VERSION
from .harbor_rollouts import ADAPTER_VERSION


async def run(root, channel_fds):
    os.environ["HARBOR_TELEMETRY"] = "off"
    os.environ["DO_NOT_TRACK"] = "1"
    if sys.version_info < (3, 12) or importlib.metadata.version("harbor") != HARBOR_VERSION:
        raise ValueError("Use the pinned Harbor worker runtime")
    from harbor.job import Job
    from harbor.models.job.config import JobConfig

    from .harbor_recorded import source_task

    request = json.loads((root / "request.json").read_text())
    if request["split"] not in {"dev", "test"} or request["protocol"] not in {
        "native_tools",
        "json_actions",
        "direct_answer",
    }:
        raise ValueError("Model comparisons must use a held-out partition and reviewed protocol")
    tasks = []
    for identifier in request["task_ids"]:
        binding = {k: v for k, v in request.items() if k not in {"task_ids", "models"}}
        binding["task_id"] = identifier
        source_task(binding)
        folder = root / "tasks" / identifier
        (folder / "environment").mkdir(parents=True)
        (folder / "tests").mkdir()
        (folder / "environment" / "source.json").write_text(json.dumps(binding))
        # The parent owns model prompts. Harbor needs a task instruction file, but
        # temporary job logs must not retain private inputs even after a host crash.
        (folder / "instruction.md").write_text("Complete the approved workflow through Faraday.")
        (folder / "task.toml").write_text(
            'schema_version = "1.4"\n[environment]\nnetwork_mode = "no-network"\n'
            "[agent]\ntimeout_sec = 600\n[verifier]\ntimeout_sec = 5\n"
        )
        (folder / "tests" / "test.sh").write_text("#!/bin/sh\nexit 1\n")
        tasks.append({"path": folder})
    config = JobConfig(
        job_name="model-comparison",
        jobs_dir=root / "jobs",
        n_concurrent_trials=request["concurrency"],
        n_samples=1,
        quiet=True,
        retry={"max_retries": 0},
        tasks=tasks,
        agents=[
            {
                "import_path": "faraday_compute.harbor_model_agent:ModelAgent",
                "model_name": model,
                "kwargs": {"channel_fds": channel_fds},
                "override_timeout_sec": 600,
                "override_setup_timeout_sec": 5,
            }
            for model in request["models"]
        ],
        environment={
            "import_path": "faraday_compute.harbor_model_agent:ModelEnvironment",
            "kwargs": {"enable_environment_dir_upload": False},
        },
        verifier={"import_path": "faraday_compute.harbor_model_agent:ModelVerifier"},
    )
    job = await Job.create(config)
    result = await asyncio.wait_for(job.run(), timeout=620)
    return {
        "harbor_version": HARBOR_VERSION,
        "adapter": ADAPTER_VERSION,
        "trials": [
            {
                "task_id": trial.task_name,
                "model": trial.config.agent.model_name,
                "error": trial.exception_info is not None,
                "reward": trial.verifier_result.rewards.get("reward")
                if trial.verifier_result
                else None,
            }
            for trial in result.trial_results
        ],
    }


if __name__ == "__main__":
    root, channel_fds = Path(sys.argv[1]), json.loads(sys.argv[2])
    try:
        result = asyncio.run(run(root, channel_fds))
    except Exception:
        result = {"error": "source_or_runtime_unavailable"}
    (root / "result.json").write_text(json.dumps(result))
    for descriptor in channel_fds:
        with socket.socket(fileno=descriptor) as channel:
            harbor_channel.send(channel, {"done": True})
