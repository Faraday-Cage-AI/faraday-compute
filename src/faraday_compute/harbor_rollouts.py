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
from concurrent.futures import FIRST_EXCEPTION, ThreadPoolExecutor, wait
from contextlib import ExitStack, suppress
from pathlib import Path

from . import harbor_bridge, harbor_channel
from .environment_checks import ComparisonBlocked, issue
from .environment_execution import synchronized
from .source_data import encode, sha
from .source_eligibility import SourceBlocked

ADAPTER_VERSION = "faraday-harbor-rollout-v3"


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
        "environment_resume.py",
        "environment_timeouts.py",
        "comparison_protocol.py",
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
    def __init__(self, execution, batch=None):
        self.execution = execution
        execution.verify_externally = True
        self.batch = batch
        self.models = [batch["model"]] if batch else execution.spec.models
        tasks = {task["id"]: task for task in execution.tasks}
        self.tasks = {key: tasks[key] for key in batch["task_ids"]} if batch else tasks
        self.active = {}

    def __call__(self, request, slot=0):
        with self.execution.guard:
            case = self._case(request, slot)
        return case.advance()

    def _case(self, request, slot):
        if set(request) != {"model", "task_id", "step"} or type(request["step"]) is not int:
            raise ValueError("Invalid Harbor dispatch request")
        model, task_id, step = request["model"], request["task_id"], request["step"]
        if not isinstance(model, str) or not isinstance(task_id, str):
            raise ValueError("Invalid Harbor case")
        if model not in self.models or task_id not in self.tasks:
            raise ValueError("Harbor case is outside the approved comparison")
        key = model, task_id
        active = self.active.get(slot)
        if active is None or key != (active.model, active.task["id"]):
            if (active and not active.finished) or step != 1:
                raise ValueError("Harbor must run one sequential case at a time")
            active = self.execution.case(model, self.tasks[task_id], self.batch)
            self.active[slot] = active
        case = active
        if case.finished or step != case.steps + 1:
            raise ValueError("Harbor cannot repeat or skip a model request")
        return case

    @synchronized
    def verify(self, result):
        self.verify_trials(result)
        self.execution.service._save(self.execution.report)

    def verify_trials(self, result):
        batch_id = self.batch["id"] if self.batch else None
        expected = {(name, task_id, batch_id) for name in self.models for task_id in self.tasks}
        if (
            not isinstance(result, dict)
            or result.get("harbor_version") != harbor_bridge.HARBOR_VERSION
            or result.get("adapter") != ADAPTER_VERSION
            or not isinstance(result.get("trials"), list)
            or len(result["trials"]) != len(expected)
            or {key for key in self.execution.cases if key[2] == batch_id} != expected
        ):
            raise ValueError("Incomplete Harbor verification")
        seen = set()
        verified = []
        for trial in result["trials"]:
            if not isinstance(trial, dict):
                raise ValueError("Invalid Harbor trial result")
            key = trial.get("model"), trial.get("task_id"), batch_id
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


def run(execution):
    try:
        for batch in execution.batches:
            if execution.stopped or execution.target_met:
                break
            row, started = execution.begin_batch(batch)
            try:
                _run(execution, Dispatch(execution, batch))
            except SourceBlocked:
                execution.abort("source_permission_blocked")
            except (ValueError, TypeError, KeyError, OSError, EOFError, subprocess.TimeoutExpired):
                # No exception/provider text or temporary paths are retained in reports.
                # Withdrawal can close a child channel while its verifier checks the
                # source. Establish that cause from the parent's own source ledger.
                try:
                    execution.service.eligibility.require(execution.manifest)
                except SourceBlocked:
                    execution.abort("source_permission_blocked")
                else:
                    execution.abort("workflow_runtime_failed")
            except BaseException:
                execution.abort("workflow_runtime_failed")
                raise
            finally:
                execution.end_batch(row, started)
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
            "models": dispatch.models,
            "protocol": spec.protocol,
            "concurrency": spec.concurrency,
        }
        (root / "request.json").write_text(json.dumps(request))
        with ExitStack() as resources:
            parents, children = [], []
            for _ in range(spec.concurrency):
                parent, child = socket.socketpair()
                parents.append(resources.enter_context(parent))
                children.append(resources.enter_context(child))
                parent.settimeout(spec.deadline_seconds + 120)
            descriptors = [child.fileno() for child in children]
            process = subprocess.Popen(
                [
                    sys.executable,
                    "-m",
                    "faraday_compute.harbor_model_worker",
                    str(root),
                    json.dumps(descriptors),
                ],
                env=harbor_bridge.worker_environment(root, service.settings),
                pass_fds=tuple(descriptors),
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
            for child in children:
                child.close()
            pool = ThreadPoolExecutor(max_workers=spec.concurrency)

            def serve(parent, slot):
                while not execution.stopped:
                    message = harbor_channel.receive(parent, limit=4096)
                    if message == {"done": True}:
                        return
                    response = dispatch(message, slot)
                    if execution.stopped:
                        return
                    case = dispatch.active[slot]
                    harbor_channel.send(
                        parent,
                        {
                            "message": response,
                            "finished": case.finished,
                            "finish_reason": case.finish_reason,
                        },
                    )

            try:
                futures = [pool.submit(serve, parent, slot) for slot, parent in enumerate(parents)]
                while not execution.stopped:
                    remaining = spec.deadline_seconds - (time.monotonic() - execution.started)
                    if remaining <= 0:
                        execution.abort("run_deadline")
                        return
                    done, pending = wait(
                        futures, timeout=min(remaining, 0.1), return_when=FIRST_EXCEPTION
                    )
                    for future in done:
                        future.result()
                    if not pending:
                        break
                if execution.stopped:
                    return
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
                # Close private channels to wake idle handlers; authorized HTTP calls
                # finish and retain their ledger outcomes before the report is final.
                for parent in parents:
                    with suppress(OSError):
                        parent.shutdown(socket.SHUT_RDWR)
                try:
                    if process.poll() is None:
                        process.terminate()
                        try:
                            process.wait(timeout=3)
                        except subprocess.TimeoutExpired:
                            process.kill()
                            process.wait(timeout=3)
                finally:
                    pool.shutdown(wait=True, cancel_futures=True)
