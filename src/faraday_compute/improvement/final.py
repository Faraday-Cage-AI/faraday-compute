"""One explicit evaluation of a local recommendation, separate from model selection."""

import os
import signal
import subprocess
import sys
from pathlib import Path
from threading import Thread
from typing import Literal

from pydantic import Field, model_validator

from ..learning_models import Digest
from ..models import StrictModel
from ..source_data import encode, sha
from ..store import Conflict, now
from ..workflow_evaluations import WorkflowEvaluations
from .contracts import Request, Score
from .inputs import _rows
from .search import compare, gained


class TestPlan(StrictModel):
    run_id: Digest
    source_id: Digest
    test_sha256: Digest
    artifact_sha256: Digest
    base_model_sha256: Digest
    trial: int = Field(gt=0, strict=True)
    method: Literal["sft", "dpo", "grpo", "sft_env", "grpo_env"]
    metric: Literal["exact_match", "json_match", "replay"]
    evidence_kind: Literal["synthetic", "customer"]
    cases: int = Field(gt=0, strict=True)
    timeout_seconds: int = Field(gt=0, strict=True)
    min_accuracy_pct: int = Field(ge=0, le=100, strict=True)
    min_latency_reduction_pct: int | None = Field(
        default=None, strict=True, ge=1, le=99, exclude_if=lambda v: v is None
    )
    max_p95_ms: int | None = Field(gt=0, strict=True)

    def digest(self):
        return sha(encode(["local-final-test-v1", self.model_dump(mode="json")]))


class TestApproval(StrictModel):
    approved_test_id: Digest


class TestReport(StrictModel):
    plan: TestPlan
    state: Literal["running", "failed", "timed_out", "completed"]
    baseline: Score | None = None
    candidate: Score | None = None
    regressions: int | None = Field(default=None, ge=0, strict=True)
    decision: Literal["improved", "regression", "no_gain", "too_slow", "below_target"] | None = None

    @model_validator(mode="after")
    def check_scores(self):
        base, candidate, lost = self.baseline, self.candidate, self.regressions
        if self.state != "completed":
            if any(x is not None for x in (base, candidate, lost, self.decision)):
                raise ValueError("Incomplete tests cannot publish scores")
            return self
        n = self.plan.cases
        if (
            not base
            or not candidate
            or lost is None
            or base.total != n
            or candidate.total != n
            or max(0, base.correct - candidate.correct) > lost
            or lost > min(base.correct, n - candidate.correct)
        ):
            raise ValueError("Inconsistent paired scores")
        if lost:
            verdict = "regression"
        elif not gained(base, candidate, self.plan.min_latency_reduction_pct):
            verdict = "no_gain"
        elif self.plan.max_p95_ms is not None and candidate.p95_ms > self.plan.max_p95_ms:
            verdict = "too_slow"
        elif 100 * candidate.correct < self.plan.min_accuracy_pct * n:
            verdict = "below_target"
        else:
            verdict = "improved"
        if verdict != self.decision:
            raise ValueError("Final decision differs from measured evidence")
        return self


def reserved_file(metric):
    return "test.tasks.jsonl" if metric == "replay" else "test.eval.jsonl"


def prepare(service, key, synthetic_only):
    run = service.receipt(key)
    p = run.plan
    if (
        run.state != "recommended"
        or run.phase != "finished"
        or not run.recommended_trial
        or not run.artifact_sha256
        or not run.confirmation
        or run.confirmation.challenger != run.recommended_trial
        or run.confirmation.decision != "improved"
        or p.aws
        or p.method == "reward"
    ):
        raise Conflict("Choose a recommended local policy checkpoint")
    request = Request.model_validate(p.model_dump(include=set(Request.model_fields)))
    inputs = service.inputs(request, synthetic_only)
    if inputs.plan != p:
        raise Conflict("The reviewed source or profile has changed")
    kind = inputs.training.parent.parent.name
    manifest = service.drafts.artifacts.metadata(kind, p.source_id)
    filename = reserved_file(p.metric)
    plan = TestPlan(
        run_id=key,
        source_id=p.source_id,
        artifact_sha256=run.artifact_sha256,
        base_model_sha256=p.base_model_sha256,
        trial=run.recommended_trial,
        test_sha256=manifest["files"][filename],
        method=p.method,
        metric=p.metric,
        evidence_kind=p.evidence_kind,
        cases=manifest["counts"]["test"],
        timeout_seconds=p.timeout_seconds,
        min_accuracy_pct=p.min_accuracy_pct,
        min_latency_reduction_pct=p.min_latency_reduction_pct,
        max_p95_ms=p.max_p95_ms,
    )
    return plan, inputs, manifest, filename


def test_cases(inputs, manifest, filename, plan):
    directory = inputs.training.parent
    rows = _rows(directory, manifest, filename)
    lineage = _rows(directory, manifest, "lineage.jsonl")
    reserved = {e.get("task_id", e.get("id")) for e in lineage if e["split"] == "test"}
    if (
        len(rows) != plan.cases
        or len(reserved) != plan.cases
        or {r["id"] for r in rows} != reserved
        or any(e.get("task_id", e.get("id")) in reserved for e in lineage if e["split"] != "test")
    ):
        raise Conflict("Reserved test lineage changed")
    if inputs.plan.order_balance:
        from ..local_lora.orders import format_order, require_order

        seen = {
            require_order(row["prompt"]).format_v1()
            for row in _rows(directory, manifest, inputs.training.name)
        }
        seen.update(
            require_order(r["input"]).format_v1() for r in inputs.search + inputs.confirmation
        )
        for row in rows:
            canonical = require_order(row["input"]).format_v1()
            if canonical in seen:
                raise Conflict("Duplicate reserved order")
            seen.add(canonical)
            row["input"] = format_order(row["input"], trained_grades=inputs.plan.order_grades)
    return rows


def verify_checkpoint(service, plan, inputs):
    """Check the approved model and receipt before and after each use."""
    from ..model_snapshot import inspect_model
    from ..training_artifact import verify_recommendation

    base = Path(inputs.profile.base_model_path)
    artifact = service.root / plan.run_id / f"trial-{plan.trial}"
    inspect_model(base, plan.base_model_sha256)
    receipt = verify_recommendation(artifact, plan.artifact_sha256)
    binding = receipt["binding"]
    if (
        binding["tenant"] != service.settings.tenant
        or binding["method"] != plan.method
        or binding["base_model_sha256"] != plan.base_model_sha256
        or binding["dataset_sha256"] != inputs.training_sha256
        or binding["max_steps"] != inputs.plan.steps_per_trial
        or receipt["training"]["steps"] != inputs.plan.steps_per_trial
        or binding.get("order_balance") != inputs.plan.order_balance
        or receipt["training"].get("order_grades") != inputs.plan.order_grades
    ):
        raise Conflict("Checkpoint does not match the approved trial")
    return artifact / "merged"


def evaluate(service, plan):
    from .local import release
    from .scoring import score

    def current():
        latest, inputs, manifest, filename = prepare(
            service, plan.run_id, plan.evidence_kind == "synthetic"
        )
        if latest != plan:
            raise Conflict("The approved final test changed")
        return inputs, manifest, filename

    inputs, manifest, filename = current()
    base = Path(inputs.profile.base_model_path)
    merged = verify_checkpoint(service, plan, inputs)
    rows = test_cases(inputs, manifest, filename, plan)
    reference = score(base, inputs.profile, plan.metric, rows)
    release()
    current()
    candidate = score(merged, inputs.profile, plan.metric, rows)
    verify_checkpoint(service, plan, inputs)
    current()
    decision, lost = compare(reference, candidate, plan.max_p95_ms, plan.min_latency_reduction_pct)
    if (
        decision == "improved"
        and 100 * candidate.score.correct < plan.min_accuracy_pct * plan.cases
    ):
        decision = "below_target"
    return TestReport(
        plan=plan,
        state="completed",
        baseline=reference.score,
        candidate=candidate.score,
        regressions=lost,
        decision=decision,
    )


class FinalTests:
    def __init__(self, service):
        self.service = service
        self.store = service.drafts.store
        self.tenant = service.settings.tenant

    def record(self, key):
        with self.store.connection() as db:
            row = db.execute(
                "SELECT * FROM improvement_final_tests WHERE run_id=? AND tenant=?",
                (key, self.tenant),
            ).fetchone()
        if not row:
            return None
        out = TestReport.model_validate_json(row["body"])
        if (
            out.plan.run_id != key
            or out.plan.digest() != row["test_id"]
            or row["source_id"] != out.plan.source_id
            or row["test_sha256"] != out.plan.test_sha256
        ):
            raise Conflict("Check the saved test record")
        return out

    def status(self, key):
        record = self.record(key)
        if record and record.state == "running":
            try:
                lock = self.service.lock()
            except Conflict:
                return record
            with lock:
                # If neither worker nor supervisor retains the lease, never retry.
                record = self.record(key)
                if record.state == "running":
                    return self.finish(TestReport(plan=record.plan, state="failed"))
        return record

    def reserved_digest(self, plan):
        # Training variants can keep the same test file. Look it up by the
        # immutable source ID, even after a draft edit or profile removal.
        for kind in ("datasets", "environments"):
            try:
                manifest = self.service.drafts.artifacts.metadata(kind, plan.source_id)
            except FileNotFoundError:
                continue
            except (OSError, ValueError):
                raise Conflict("Check the reserved test manifest") from None
            value = manifest["files"].get(reserved_file(plan.metric))
            if not isinstance(value, str):
                raise Conflict("Check the reserved test manifest")
            return value
        return None

    def history(self, key):
        report = self.status(key)
        if report:
            return {"test": report}
        run = self.service.receipt(key)
        source_id = run.plan.source_id
        reserved = self.reserved_digest(run.plan)
        with self.store.connection() as db:
            row = db.execute(
                "SELECT run_id FROM improvement_final_tests WHERE tenant=? "
                "AND (source_id=? OR test_sha256=?) ORDER BY (source_id=?) DESC LIMIT 1",
                (self.tenant, source_id, reserved, source_id),
            ).fetchone()
            used = WorkflowEvaluations.used(db, source_id)
        if row:
            other = self.status(row["run_id"])
            if not other or (
                other.plan.source_id != source_id and other.plan.test_sha256 != reserved
            ):
                raise Conflict("Check the saved test record")
            if other.plan.run_id == key:
                return {"test": other}
            return {"test": None, "test_used": True, "previous_test": other}
        return {"test": None, **({"test_used": True} if used else {})}

    def finish(self, report):
        with self.store.connection() as db:
            done = db.execute(
                "UPDATE improvement_final_tests SET body=? WHERE tenant=? AND run_id=? "
                "AND test_id=? AND json_extract(body,'$.state')='running'",
                (report.model_dump_json(), self.tenant, report.plan.run_id, report.plan.digest()),
            )
            if done.rowcount != 1:
                raise Conflict("The test record changed")
        return report

    def check_unused(self, db, plan):
        if (
            WorkflowEvaluations.used(db, plan.source_id)
            or db.execute(
                "SELECT 1 FROM improvement_final_tests WHERE tenant=? AND test_sha256=?",
                (self.tenant, plan.test_sha256),
            ).fetchone()
        ):
            raise Conflict("This test set was already used. Open its report or use fresh data.")

    def preview(self, key, synthetic_only):
        plan, *_ = prepare(self.service, key, synthetic_only)
        with self.store.connection() as db:
            self.check_unused(db, plan)
        return {"plan": plan, "test_id": plan.digest()}

    def supervise(self, process, plan, lock, path):
        with lock:
            result = TestReport(plan=plan, state="failed")
            try:
                code = process.wait(timeout=plan.timeout_seconds)
                if code == -signal.SIGALRM:
                    result = TestReport(plan=plan, state="timed_out")
                elif code == 0:
                    report = TestReport.model_validate_json(path.read_bytes())
                    if report.plan == plan and report.state == "completed":
                        result = report
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait()
                result = TestReport(plan=plan, state="timed_out")
            except (OSError, ValueError):
                pass
            self.finish(result)

    def start(self, key, approval, synthetic_only, actor):
        from .api import environment

        existing = self.status(key)
        if existing:
            if existing.plan.digest() != approval.approved_test_id:
                raise Conflict("Check the approved final test")
            return existing
        lock = self.service.lock()
        try:
            plan, *_ = prepare(self.service, key, synthetic_only)
            if plan.digest() != approval.approved_test_id:
                raise Conflict("Review the updated final test")
            directory = self.service.root / key
            path = directory / "final-scores.json"
            if path.exists():
                raise Conflict("Check the existing test result")
            record = TestReport(plan=plan, state="running")
            with self.store.connection() as db:
                db.execute("BEGIN IMMEDIATE")
                self.check_unused(db, plan)
                db.execute(
                    "INSERT INTO improvement_final_tests "
                    "(tenant,source_id,test_sha256,run_id,test_id,actor,started,body) "
                    "VALUES (?,?,?,?,?,?,?,?)",
                    (
                        self.tenant,
                        plan.source_id,
                        plan.test_sha256,
                        key,
                        plan.digest(),
                        actor,
                        now(),
                        record.model_dump_json(),
                    ),
                )
            try:
                process = subprocess.Popen(
                    [
                        os.environ.get("FARADAY_IMPROVEMENT_PYTHON", sys.executable),
                        "-P",
                        "-m",
                        "faraday_compute.improvement.final_worker",
                        str(self.service.data),
                        self.tenant,
                        key,
                    ],
                    env=environment(self.service.settings),
                    cwd=directory,
                    start_new_session=True,
                    pass_fds=(lock.fileno(),),
                    stdin=subprocess.DEVNULL,
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                )
                Thread(target=self.supervise, args=(process, plan, lock, path), daemon=True).start()
            except OSError:
                return self.finish(TestReport(plan=plan, state="failed"))
            lock = None
            return record
        finally:
            if lock:
                lock.close()
