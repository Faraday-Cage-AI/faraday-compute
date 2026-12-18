import hashlib
import json
import uuid

from .compute_policy import require_local_compute
from .config import Settings
from .kubernetes import Kubernetes
from .models import EvaluationSpec, ModelSpec, Spec, TrainingSpec
from .render import namespace_for, render
from .source_eligibility import SourceEligibility
from .store import Conflict, Store, now


def digest_for(spec: dict, manifests: list[dict], context: str, provenance=None) -> str:
    body = {"spec": spec, "manifests": manifests, "context": context}
    if provenance is not None:
        body["provenance"] = provenance
    payload = json.dumps(
        body,
        sort_keys=True,
        separators=(",", ":"),
    )
    return hashlib.sha256(payload.encode()).hexdigest()


class Service:
    def __init__(self, settings: Settings, driver: Kubernetes | None = None):
        self.settings = settings
        self.store = Store(settings.data_dir)
        self.eligibility = SourceEligibility(settings, self.store)
        self.driver = driver or Kubernetes(settings)

    def create(self, spec: Spec) -> dict:
        return self.store.create(self.prepare(spec))

    def prepare(self, spec: Spec, *, provenance=None) -> dict:
        """Render an unapproved plan in memory. Does not access the cluster or store."""
        if spec.tenant != self.settings.tenant:
            raise Conflict("Spec tenant must match FARADAY_TENANT for this installation")
        plan_id = uuid.uuid4().hex
        manifests = render(spec, plan_id)
        namespace = namespace_for(spec, plan_id)
        return {
            "id": plan_id,
            "created_at": now(),
            "namespace": namespace,
            "target_context": self.settings.context,
            "spec": spec.model_dump(),
            "manifests": manifests,
            "digest": digest_for(spec.model_dump(), manifests, self.settings.context, provenance),
            "endpoint": f"http://{spec.name}.{namespace}.svc.cluster.local:8000/v1"
            if isinstance(spec, ModelSpec)
            else None,
            **({"provenance": provenance} if provenance is not None else {}),
        }

    def get(self, plan_id: str) -> dict:
        plan = self.store.get(plan_id)
        if plan["spec"]["tenant"] != self.settings.tenant:
            raise KeyError(plan_id)
        return plan

    def list(self) -> list[dict]:
        return [p for p in self.store.list() if p["spec"]["tenant"] == self.settings.tenant]

    def approve(self, plan_id: str, digest: str) -> dict:
        plan = self.get(plan_id)
        self._verify(plan)
        if digest != plan["digest"]:
            raise Conflict("Approval digest does not match the exact plan")
        with self.store.connection() as db:
            db.execute("BEGIN IMMEDIATE")
            self.eligibility.require_plan(plan, db)
            current = db.execute("SELECT status FROM plans WHERE id=?", (plan_id,)).fetchone()
            if current["status"] != "approved":
                self.store.transition_in(db, plan_id, "draft", "approved", digest=digest)
        return self.get(plan_id)

    def _verify(self, plan: dict):
        if plan["target_context"] != self.settings.context:
            raise Conflict("Cluster context changed; create and review a new plan")
        if (
            digest_for(
                plan["spec"], plan["manifests"], plan["target_context"], plan.get("provenance")
            )
            != plan["digest"]
        ):
            raise Conflict("Plan integrity check failed")

    def apply(self, plan_id: str) -> dict:
        plan = self.get(plan_id)
        self._verify(plan)
        if plan["status"] == "submitted":
            return plan  # Never recreate an expired evaluation Job on request retry.
        if plan["status"] != "approved":
            raise Conflict("Only an approved plan can be applied")
        if plan["spec"]["kind"] == "training":
            require_local_compute()
            spec = TrainingSpec.model_validate(plan["spec"])
            if spec.compute_budget is None:
                raise Conflict("Set a training compute budget in a new plan before submitting")
        self.eligibility.require_plan(plan)
        self.driver.preflight(plan)  # Read-only checks; a failure keeps the approval usable.
        with self.store.connection() as db:
            db.execute("BEGIN IMMEDIATE")
            # Authorize and claim together. Withdrawal after this point does not
            # cancel an already-authorized cluster operation or a running workload.
            self.eligibility.require_plan(plan, db)
            self.store.transition_in(db, plan_id, "approved", "applying")
        try:
            self.driver.apply(plan)
        except Exception as exc:
            # A timeout may have created resources. Do not automatically replay the workload.
            self.store.transition(plan_id, "applying", "failed", error=type(exc).__name__)
            raise
        return self.store.transition(plan_id, "applying", "submitted")

    def observe(self, plan_id: str) -> dict:
        plan = self.get(plan_id)
        self._verify(plan)
        if plan["status"] == "deletion_requested":
            phase = "deleting" if self.driver.check_ownership(plan) else "deleted"
            return {"plan_status": plan["status"], "observed_at": now(), "phase": phase}
        return {"plan_status": plan["status"], "observed_at": now(), **self.driver.observe(plan)}

    def delete(self, plan_id: str) -> dict:
        plan = self.get(plan_id)
        self._verify(plan)
        if plan["status"] == "deletion_requested":
            return plan
        if plan["status"] in ("applying", "deleting"):
            raise Conflict("Operation in progress; inspect cluster state before recovery")
        self.driver.require_writes()
        self.store.transition(plan_id, plan["status"], "deleting")
        try:
            self.driver.delete(plan)
        except Exception as exc:
            self.store.transition(plan_id, "deleting", "delete_failed", error=type(exc).__name__)
            raise
        # This records accepted deletion, not confirmation that namespace finalizers finished.
        return self.store.transition(plan_id, "deleting", "deletion_requested")

    def results(self, plan_id: str) -> dict:
        plan = self.get(plan_id)
        self._verify(plan)
        if plan["spec"]["kind"] != "evaluation":
            raise Conflict("Results are available for evaluation plans")
        cached = self.store.report(plan_id)
        return (
            cached
            if cached is not None
            else self.store.save_report(plan_id, self.driver.report(plan))
        )

    def release_check(self, model_id: str, evaluation_id: str, baseline_id: str | None = None):
        model, evaluation = self.get(model_id), self.get(evaluation_id)
        if model["spec"]["kind"] != "model" or evaluation["spec"]["kind"] != "evaluation":
            raise Conflict("Release check requires a model and evaluation plan")
        spec = EvaluationSpec.model_validate(evaluation["spec"])
        if (spec.target_namespace, spec.target_service, spec.served_model_name) != (
            model["namespace"],
            model["spec"]["name"],
            model["spec"]["served_model_name"],
        ):
            raise Conflict("Evaluation does not target this model candidate")
        report = self.results(evaluation_id)
        reasons = [] if report["gate_passed"] else ["Evaluation threshold or error gate failed"]
        if baseline_id:
            baseline = self.results(baseline_id)
            if any(report[k] != baseline[k] for k in ("dataset_sha256", "metric", "total")):
                raise Conflict("Baseline must use the same dataset, metric, and case count")
            if report["score"] < baseline["score"]:
                reasons.append("Candidate score regressed against baseline")
        if self.observe(model_id)["phase"] != "ready":
            reasons.append("Model candidate is not currently ready")
        return {
            "eligible": not reasons,
            "reasons": reasons,
            "model_plan_id": model_id,
            "evaluation_plan_id": evaluation_id,
            "baseline_evaluation_id": baseline_id,
            "production_changed": False,
            "score": report["score"],
        }
