"""Harbor orchestration with model dispatch and accounting owned by Faraday.

The child may request only the next step of an approved (model alias, task) pair.
It cannot supply a URL, prompt, credential, request ID, budget or arbitrary plugin.
"""

import json
import os
import socket
import subprocess
import sys
import tempfile
import time
from pathlib import Path

from . import harbor_bridge, harbor_channel
from .environment_checks import ComparisonBlocked, issue
from .source_data import encode, sha
from .source_eligibility import SourceBlocked

ADAPTER_VERSION = "faraday-harbor-rollout-v1"


def execution_contract(settings):
    if settings.workflow_engine == "recorded":
        return {"engine": "recorded", "version": "recorded-path-v1"}
    if os.name != "posix" or not harbor_bridge.runtime_available():
        raise ComparisonBlocked([issue("workflow_runtime_unavailable")])
    sources = (
        "harbor_rollouts.py",
        "harbor_bridge.py",
        "harbor_channel.py",
        "harbor_model_worker.py",
        "harbor_model_agent.py",
        "harbor_recorded.py",
        "environment_execution.py",
    )
    return {
        "engine": "harbor",
        "version": harbor_bridge.HARBOR_VERSION,
        "adapter": ADAPTER_VERSION,
        "adapter_sha256": sha(
            encode({name: sha(Path(__file__).with_name(name).read_bytes()) for name in sources})
        ),
    }


class Dispatch:
    def __init__(self, execution):
        self.execution = execution
        execution.verify_externally = True
        self.tasks = {task["id"]: task for task in execution.tasks}
        self.active = None

    def __call__(self, request):
        if set(request) != {"model", "task_id", "step"} or type(request["step"]) is not int:
            raise ValueError("Invalid Harbor dispatch request")
        model, task_id, step = request["model"], request["task_id"], request["step"]
        if not isinstance(model, str) or not isinstance(task_id, str):
            raise ValueError("Invalid Harbor case")
        if model not in self.execution.spec.models or task_id not in self.tasks:
            raise ValueError("Harbor case is outside the approved comparison")
        key = model, task_id
        if self.active is None or key != (self.active.model, self.active.task["id"]):
            if (self.active and not self.active.finished) or step != 1:
                raise ValueError("Harbor must run one sequential case at a time")
            self.active = self.execution.case(model, self.tasks[task_id])
        case = self.active
        if case.finished or step != case.steps + 1:
            raise ValueError("Harbor cannot repeat or skip a model request")
        return case.advance()

    def verify(self, result):
        expected = {
            (name, task_id) for name in self.execution.spec.models for task_id in self.tasks
        }
        if (
            not isinstance(result, dict)
            or result.get("harbor_version") != harbor_bridge.HARBOR_VERSION
            or result.get("adapter") != ADAPTER_VERSION
            or not isinstance(result.get("trials"), list)
            or len(result["trials"]) != len(expected)
            or set(self.execution.cases) != expected
        ):
            raise ValueError("Incomplete Harbor verification")
        seen = set()
        verified = []
        for trial in result["trials"]:
            if not isinstance(trial, dict):
                raise ValueError("Invalid Harbor trial result")
            key = trial.get("model"), trial.get("task_id")
            if key not in expected or key in seen:
                raise ValueError("Harbor returned an unexpected or repeated trial")
            seen.add(key)
            case = self.execution.cases[key]
            reward = float(case.session.status == "passed")
            if (
                not case.finished
                or trial.get("error") is not False
                or type(trial.get("reward")) not in {int, float}
                or trial.get("reward") != reward
            ):
                raise ValueError("Harbor verifier did not agree with the recorded workflow")
            verified.append(case)
        # Accept only a complete, matching job. Never trust child-reported costs or usage.
        for case in verified:
            case.row.update(
                status=case.session.status,
                passed=case.session.status == "passed",
                harbor_verified=True,
            )
        self.execution.service._save(self.execution.report)


def run(execution):
    dispatch = Dispatch(execution)
    try:
        _run(execution, dispatch)
    except SourceBlocked:
        execution.abort("source_permission_blocked")
    except (ValueError, TypeError, KeyError, OSError, EOFError, subprocess.TimeoutExpired):
        # No exception/provider text or temporary paths are retained in reports.
        execution.abort("workflow_runtime_failed")
    finally:
        if execution.stopped:
            for case in execution.cases.values():
                if case.row["status"] in {"pending", "running", "awaiting_verification"}:
                    case.end(
                        "source_permission_blocked"
                        if execution.report.get("stop_reason") == "source_permission_blocked"
                        else "verification_incomplete"
                    )
                    case.row["harbor_verified"] = False


def _run(execution, dispatch):
    service, spec, manifest = execution.service, execution.spec, execution.manifest
    # Recheck exact runtime before starting; a configured Harbor run never falls back.
    if execution_contract(service.settings) != execution.report["plan"]["execution_contract"]:
        raise ValueError("Harbor runtime changed after approval")
    with tempfile.TemporaryDirectory(prefix="faraday-harbor-model-") as temporary:
        root = Path(temporary)
        request = {
            "data_dir": str(service.settings.data_dir.resolve()),
            "tenant": service.tenant,
            "environment_id": manifest["id"],
            "split": spec.split,
            "dataset_sha256": manifest["files"][f"{spec.split}.tasks.jsonl"],
            "task_ids": list(dispatch.tasks),
            "models": spec.models,
            "protocol": spec.protocol,
        }
        (root / "request.json").write_text(json.dumps(request))
        parent, child = socket.socketpair()
        with parent, child:
            process = subprocess.Popen(
                [
                    sys.executable,
                    "-m",
                    "faraday_compute.harbor_model_worker",
                    str(root),
                    str(child.fileno()),
                ],
                env=harbor_bridge.worker_environment(root),
                pass_fds=(child.fileno(),),
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
            child.close()
            try:
                while not execution.stopped:
                    remaining = 600 - (time.monotonic() - execution.started)
                    if remaining <= 0:
                        execution.abort("run_deadline")
                        return
                    parent.settimeout(remaining)
                    message = harbor_channel.receive(parent, limit=4096)
                    if message == {"done": True}:
                        break
                    response = dispatch(message)
                    if execution.stopped:
                        return
                    harbor_channel.send(
                        parent, {"message": response, "finished": dispatch.active.finished}
                    )
                if process.wait(timeout=10):
                    raise ValueError("Harbor worker failed")
                result_path = root / "result.json"
                if result_path.stat().st_size > 65536:
                    raise ValueError("Harbor result exceeds its limit")
                result = json.loads(result_path.read_text())
                current = service.detail(manifest["id"])
                service.eligibility.require(current)
                if current["files"] != manifest["files"]:
                    raise ValueError("Workflow data changed during Harbor execution")
                dispatch.verify(result)
            finally:
                if process.poll() is None:
                    process.terminate()
                    try:
                        process.wait(timeout=3)
                    except subprocess.TimeoutExpired:
                        process.kill()
                        process.wait(timeout=3)
