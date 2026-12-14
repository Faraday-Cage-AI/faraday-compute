"""Independent Harbor release gate for a single privately hosted LoRA policy."""

import math
import time
from threading import RLock
from types import SimpleNamespace

from . import harbor_rollouts
from .environment_data import EnvironmentStore
from .environment_runtime import ReplaySession, parse_action
from .environment_service import EnvironmentService
from .store import Conflict


def validate_workflow(settings, request):
    if request.source.kind != "environments":
        raise Conflict("Choose a reviewed workflow environment")
    contract = harbor_rollouts.execution_contract(settings)
    if contract["engine"] != "harbor":
        raise Conflict("Harbor is required for managed workflow training")
    if request.recipe.method == "grpo_env" and request.recipe.max_steps < 2:
        raise Conflict("Allow at least one demonstration step and one RL step")
    if request.recipe.max_completion_length != request.evaluation.max_tokens:
        raise Conflict("Use the same action length during training and evaluation")
    store = EnvironmentStore(settings.data_dir / settings.tenant / "sources")
    tasks = store.tasks(request.source.id, "test")
    check_allowance(tasks, request.evaluation.model_dump())


def check_allowance(tasks, evaluation):
    required = sum(1 + len(task["calls"]) for task in tasks)
    if not required or required > evaluation["max_samples"]:
        raise Conflict(f"Full Harbor test split requires {required} evaluation requests")
    if any(task["metric"] != evaluation["metric"] for task in tasks):
        raise Conflict("Use the environment's reviewed task metric")


class CandidateCase:
    def __init__(self, execution, model, task):
        self.execution, self.model, self.task = execution, model, task
        self.session = ReplaySession(task)
        self.steps, self.finished, self.row = 0, False, {}

    def advance(self):
        gate = self.execution
        gate.authorize()
        gate.service.eligibility.require(gate.manifest)
        started = time.monotonic()
        response = gate.complete({"messages": self.session.messages})
        gate.latencies.append(1000 * (time.monotonic() - started))
        usage = response.get("usage") or {}
        prompt, completion = usage.get("prompt_tokens"), usage.get("completion_tokens")
        if gate.tokens is not None and all(type(x) is int and x > 0 for x in (prompt, completion)):
            gate.tokens["prompt"] += prompt
            gate.tokens["completion"] += completion
        else:
            gate.tokens = None
        self.steps += 1
        choice = response["choices"][0]
        message, self.finish_reason = choice["message"], choice.get("finish_reason")
        try:
            if self.finish_reason in {"length", "content_filter", "error"}:
                raise ValueError("Incomplete action")
            self.session.step(parse_action(message["content"]))
        except (ValueError, TypeError, RecursionError):
            self.session.status = "invalid_action"
        self.finished = self.session.status != "running"
        return message


class GateDispatch(harbor_rollouts.Dispatch):
    def verify(self, result):
        # The managed journal persists the receipt. Do not write a comparison record.
        self.verify_trials(result)


class HarborGate:
    stopped = False

    def __init__(self, service, run, digest, complete, authorize):
        self.started, self.guard = time.monotonic(), RLock()
        self.service, self.complete, self.authorize = service, complete, authorize
        self.cases, self.latencies = {}, []
        self.evaluation = run["request"]["evaluation"]
        self.contract = harbor_rollouts.execution_contract(service.settings)
        self.manifest = service.detail(run["source"]["id"])
        if (
            self.contract["engine"] != "harbor"
            or self.manifest["files"]["test.tasks.jsonl"] != digest
        ):
            raise Conflict("The reviewed Harbor runtime or test split is unavailable")
        self.tasks = service.artifacts.tasks(self.manifest["id"], "test")
        check_allowance(self.tasks, self.evaluation)
        self.spec = SimpleNamespace(
            models=["managed-" + run["id"]],
            split="test",
            protocol="json_actions",
            concurrency=1,
            deadline_seconds=min(600, run["result"]["lease_expires_at"] - time.time()),
        )
        self.tokens = {"prompt": 0, "completion": 0}
        self.report = {"plan": {"execution_contract": self.contract}}

    def case(self, model, task, batch):
        key = model, task["id"], None
        if key in self.cases or batch is not None:
            raise ValueError("Cannot repeat a held-out workflow")
        self.cases[key] = CandidateCase(self, model, task)
        return self.cases[key]

    def abort(self, reason):
        self.stopped = True
        raise Conflict("Harbor evaluation stopped before verification")

    def evaluate(self):
        self.authorize()
        harbor_rollouts._run(self, GateDispatch(self))
        self.authorize()
        if len(self.cases) != len(self.tasks) or not all(
            case.row.get("harbor_verified") for case in self.cases.values()
        ):
            raise Conflict("Incomplete Harbor verification")
        passed = sum(case.row["passed"] for case in self.cases.values())
        score = passed / len(self.tasks)
        times = sorted(self.latencies)
        threshold = self.evaluation["min_score"]
        return {
            "execution_contract": self.contract,
            "model": self.spec.models[0],
            "dataset_sha256": self.manifest["files"]["test.tasks.jsonl"],
            "metric": self.evaluation["metric"],
            "total": len(self.tasks),
            "passed": passed,
            "errors": 0,
            "score": score,
            "min_score": threshold,
            "gate_passed": score >= threshold,
            "evaluation_elapsed_ms": round(1000 * (time.monotonic() - self.started)),
            "model_requests": len(times),
            **({"tokens": self.tokens} if self.tokens else {}),
            "latency_ms": {
                f"p{p}": round(times[math.ceil(len(times) * p / 100) - 1], 2) for p in (50, 95)
            },
        }


def evaluate_workflow(runs, run, digest, complete, authorize):
    service = EnvironmentService(runs.settings, runs.inference)
    return HarborGate(service, run, digest, complete, authorize).evaluate()
