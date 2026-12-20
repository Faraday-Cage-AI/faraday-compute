"""Bounded Harbor reference checks for governed recorded workflow tasks."""

import importlib.metadata
import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path

from .db import child_environment

HARBOR_VERSION = "0.28.0"
MAX_CASES = 10


def runtime_available():
    try:
        return sys.version_info >= (3, 12) and (
            importlib.metadata.version("harbor") == HARBOR_VERSION
        )
    except importlib.metadata.PackageNotFoundError:
        return False


def worker_environment(root, settings):
    environment = {
        key: os.environ[key]
        for key in ("PATH", "SYSTEMROOT", "TMPDIR", "LANG")
        if key in os.environ
    }
    environment.update(
        HARBOR_TELEMETRY="off",
        DO_NOT_TRACK="1",
        # Harbor imports LiteLLM in every worker. The parent prices requests from
        # the approved endpoint, so workers never need to fetch a pricing file.
        LITELLM_LOCAL_MODEL_COST_MAP="True",
        HF_HUB_OFFLINE="1",
        HF_HUB_DISABLE_TELEMETRY="1",
        PYTHONPATH=str(Path(__file__).resolve().parent.parent),
        HOME=str(root),
        XDG_CACHE_HOME=str(root / "cache"),
        XDG_CONFIG_HOME=str(root / "config"),
    )
    environment.update(child_environment(settings))
    return environment


def reference_check(service, identifier, *, split="dev", max_cases=3):
    """Exercise Harbor's real task/job lifecycle, without a model or live tools."""
    if split not in {"train", "dev", "test"}:
        raise ValueError("Choose train, dev or test")
    if type(max_cases) is not int or not 1 <= max_cases <= MAX_CASES:
        raise ValueError("Check between 1 and 10 Harbor tasks at a time")
    manifest = service.detail(identifier)
    if manifest["policy"]["tenant"] != service.tenant:
        raise ValueError("Harbor tasks must belong to this workspace")
    service.eligibility.require(manifest)
    tasks = service.artifacts.tasks(identifier, split)[:max_cases]
    if not tasks:
        raise ValueError("The selected partition has no tasks")
    if not runtime_available():
        raise ValueError(
            f"Use Python 3.12+ with the pinned harbor=={HARBOR_VERSION} worker runtime"
        )

    # This is an internal worker, not an arbitrary Harbor config or plugin endpoint.
    # Drop ambient provider/auth variables. No hosted Harbor or model client is used.
    with tempfile.TemporaryDirectory(prefix="faraday-harbor-") as temporary:
        root = Path(temporary)
        request = {
            "data_dir": str(service.settings.data_dir.resolve()),
            "tenant": service.tenant,
            "environment_id": identifier,
            "split": split,
            "dataset_sha256": manifest["files"][f"{split}.tasks.jsonl"],
            "task_ids": [task["id"] for task in tasks],
        }
        (root / "request.json").write_text(json.dumps(request))
        try:
            process = subprocess.run(
                [sys.executable, "-m", "faraday_compute.harbor_worker", str(root)],
                env=worker_environment(root, service.settings),
                capture_output=True,
                timeout=75,
                check=False,
            )
        except subprocess.TimeoutExpired:
            raise ValueError(
                "Harbor reference check timed out; no model work was started"
            ) from None
        result_path = root / "result.json"
        if process.returncode or not result_path.is_file():
            # Keep runtime/import traces and source data out of API/CLI errors.
            raise ValueError(
                f"Harbor check unavailable. Use Python 3.12+ with harbor=={HARBOR_VERSION}; "
                "check the local worker runtime. No model work was started."
            )
        result = json.loads(result_path.read_text())
        if result.get("error"):
            raise ValueError("Harbor source or runtime check failed; review permissions and inputs")
        if (
            result.get("harbor_version") != HARBOR_VERSION
            or result.get("task_ids") != request["task_ids"]
            or result.get("model_requests") != 0
            or len(result.get("trials", [])) != len(tasks)
            or [trial.get("task_id") for trial in result["trials"]] != request["task_ids"]
        ):
            raise ValueError("Harbor returned an incomplete reference check")
        # Withdrawal or tampering during execution invalidates the returned check.
        current = service.detail(identifier)
        service.eligibility.require(current)
        if current["files"] != manifest["files"]:
            raise ValueError("Workflow data changed during the Harbor check")
        return {
            **result,
            "environment_id": identifier,
            "split": split,
            "dataset_sha256": request["dataset_sha256"],
            "evidence_kind": manifest["evidence_kind"],
            "available_tasks": manifest["counts"][split],
            "checked": len(tasks),
            "meaning": "Harbor reference-path consistency only; not model performance, "
            "training, general tool coverage or verified hosted inference.",
        }
