"""Pinned, optional Harbor worker. Only internal recorded-path classes are allowed."""

import asyncio
import importlib.metadata
import json
import os
import sys
from pathlib import Path

from .harbor_bridge import HARBOR_VERSION


async def check(root):
    # Set before importing Harbor, which enables usage telemetry by default.
    os.environ["HARBOR_TELEMETRY"] = "off"
    os.environ["DO_NOT_TRACK"] = "1"
    if sys.version_info < (3, 12) or importlib.metadata.version("harbor") != HARBOR_VERSION:
        raise ValueError("Use the pinned Harbor worker runtime")
    from harbor.job import Job
    from harbor.models.job.config import JobConfig

    from .harbor_recorded import source_task

    request = json.loads((root / "request.json").read_text())
    tasks = []
    for identifier in request["task_ids"]:
        binding = {k: v for k, v in request.items() if k != "task_ids"}
        binding["task_id"] = identifier
        _, _, task = source_task(binding)
        folder = root / "tasks" / identifier
        (folder / "environment").mkdir(parents=True)
        (folder / "tests").mkdir()
        (folder / "environment" / "source.json").write_text(json.dumps(binding))
        # No reference answer or recorded tool response is included in the instruction.
        from .environment_runtime import instruction

        (folder / "instruction.md").write_text(instruction(task))
        (folder / "task.toml").write_text(
            'schema_version = "1.4"\n[environment]\nnetwork_mode = "no-network"\n'
            "[agent]\ntimeout_sec = 10\n[verifier]\ntimeout_sec = 5\n"
        )
        # Fail closed if someone uses this internal task with a default shell verifier.
        (folder / "tests" / "test.sh").write_text("#!/bin/sh\nexit 1\n")
        tasks.append({"path": folder})
    config = JobConfig(
        job_name="reference-check",
        jobs_dir=root / "jobs",
        n_concurrent_trials=1,
        n_samples=1,
        quiet=True,
        retry={"max_retries": 0},
        tasks=tasks,
        agents=[
            {
                "import_path": "faraday_compute.harbor_recorded:ReferenceAgent",
                "override_timeout_sec": 10,
                "override_setup_timeout_sec": 5,
            }
        ],
        environment={
            "import_path": "faraday_compute.harbor_recorded:RecordedEnvironment",
            "kwargs": {"enable_environment_dir_upload": False},
        },
        verifier={"import_path": "faraday_compute.harbor_recorded:RecordedVerifier"},
    )
    job = await Job.create(config)
    result = await asyncio.wait_for(job.run(), timeout=60)
    trials = [
        {
            "task_id": trial.task_name,
            "passed": trial.exception_info is None
            and trial.verifier_result is not None
            and trial.verifier_result.rewards == {"reward": 1.0},
            "error": trial.exception_info is not None,
        }
        for trial in result.trial_results
    ]
    trials.sort(key=lambda trial: request["task_ids"].index(trial["task_id"]))
    return {
        "harbor_version": HARBOR_VERSION,
        "task_ids": request["task_ids"],
        "trials": trials,
        "passed": len(trials) == len(tasks) and all(trial["passed"] for trial in trials),
        "model_requests": 0,
        "runtime": "harbor-recorded-path-v1",
    }


if __name__ == "__main__":
    root = Path(sys.argv[1])
    try:
        result = asyncio.run(check(root))
    except Exception:
        result = {"error": "source_or_runtime_unavailable"}
    (root / "result.json").write_text(json.dumps(result))
