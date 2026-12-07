"""Reproducible scorecards over saved paired evaluations; no provider calls or routing."""

import json
import math

from .config import Settings
from .decision_models import DecisionPolicy, ModelEconomics
from .learning import LearningService
from .learning_models import ComparisonSpec, EvaluationSuite
from .portable_runtime import content_digest
from .store import Conflict, now


def wilson_interval(passed: int, total: int) -> list[float]:
    """95% Wilson interval. Descriptive only; cases need not be independent samples."""
    if total <= 0:
        return [0.0, 1.0]
    z = 1.959963984540054
    p, z2 = passed / total, z * z
    center = (p + z2 / (2 * total)) / (1 + z2 / total)
    half = z * math.sqrt(p * (1 - p) / total + z2 / (4 * total * total)) / (1 + z2 / total)
    return [max(0, center - half), min(1, center + half)]


def estimate_cost(summary: dict, arm: str, model: ModelEconomics, volume: int) -> dict:
    total = summary["total"]
    if total <= 0:
        raise ValueError("Cannot cost an empty evaluation")
    needs_tokens = model.input_usd_per_million > 0 or model.output_usd_per_million > 0
    usage_known = summary.get("usage_complete", False)
    token_cost = (
        (
            summary["tokens"]["prompt"] * model.input_usd_per_million
            + summary["tokens"]["completion"] * model.output_usd_per_million
        )
        / (1e6 * total)
        if usage_known or not needs_tokens
        else None
    )
    gpu = model.gpu_hourly_usd * model.gpu_count * model.provisioned_hours_per_month / volume
    idle = (
        model.gpu_hourly_usd
        * model.gpu_count
        * (model.provisioned_hours_per_month - model.productive_hours_per_month)
        / volume
    )
    review_minutes = getattr(model, f"review_minutes_{arm}")
    components = {
        "model_calls_usd": None if token_cost is None else token_cost * model.retry_factor,
        "scoring_usd": model.scoring_usd_per_attempt * model.retry_factor,
        "compute_usd": gpu,
        "other_operations_usd": model.other_monthly_usd / volume,
        "training_amortization_usd": model.training_usd / model.amortization_tasks,
        "human_review_usd": review_minutes * model.reviewer_hourly_usd / 60,
    }
    per_task = None if token_cost is None else sum(components.values())
    success_rate = summary["passed"] / total
    return {
        "components_per_task": components,
        "idle_compute_usd_per_task": idle,  # Already included in compute_usd; never add twice.
        "usd_per_task": per_task,
        "usd_per_success": per_task / success_rate
        if per_task is not None and success_rate
        else None,
        "monthly_usd": per_task * volume if per_task is not None else None,
        "review_minutes_per_task": review_minutes,
        "retry_factor": model.retry_factor,
        "usage_complete": usage_known,
        "missing": ["provider_token_usage"] if token_cost is None else [],
    }


def score_report(report: dict, policy_record: dict) -> dict:
    policy = DecisionPolicy.model_validate(policy_record["content"])
    if {m.target for m in policy.models} != set(report["targets"]):
        raise ValueError("Cost policy must cover exactly the report's model targets")
    evidence_reasons = []
    if report["transport"] != "http":
        evidence_reasons.append("simulated_evidence")
    if report["evidence_kind"] != "customer":
        evidence_reasons.append("not_customer_evidence")
    if report.get("evaluation_split") != "test":
        evidence_reasons.append("not_final_test")
    if report.get("decision_policy_digest") != policy_record["digest"]:
        evidence_reasons.append("policy_not_bound_before_comparison")
    rows = []
    for model in policy.models:
        target = report["targets"][model.target]
        if target["model"] != model.model:
            raise ValueError(f"Model identity mismatch for target {model.target}")
        revision_matches = target.get("model_revision") == model.model_revision
        for arm in ("baseline", "with_lessons"):
            summary = target[arm]
            interval = wilson_interval(summary["passed"], summary["total"])
            cost = estimate_cost(summary, arm, model, policy.monthly_tasks)
            reasons = []
            if summary["score"] < policy.min_score:
                reasons.append("below_minimum_score")
            if summary["total"] < policy.min_samples:
                reasons.append("too_few_cases")
            if interval[0] + 1e-12 < policy.min_confidence_lower_bound:
                reasons.append("confidence_bound_below_threshold")
            if summary["errors"]:
                reasons.append("request_errors")
            if summary["critical_failures"]:
                reasons.append("critical_case_failed")
            if any(s["score"] < policy.min_score for s in summary["slices"].values()):
                reasons.append("slice_below_threshold")
            if arm == "with_lessons":
                if target["new_failures"]:
                    reasons.append("guidance_introduced_regressions")
                reasons.extend(report["coverage"]["gate_reasons"])
            if not revision_matches:
                reasons.append("model_revision_not_verified")
            if cost["usd_per_success"] is None:
                reasons.append("cost_or_success_rate_unavailable")
            if policy.max_usd_per_success is not None and cost["usd_per_success"] is not None:
                if cost["usd_per_success"] > policy.max_usd_per_success:
                    reasons.append("cost_over_budget")
            if policy.max_p95_ms is not None and summary["latency_ms"]["p95"] > policy.max_p95_ms:
                reasons.append("latency_over_limit")
            rows.append(
                {
                    "target": model.target,
                    "model": model.model,
                    "model_revision": model.model_revision,
                    "category": model.category,
                    "arm": arm,
                    "score": summary["score"],
                    "passed": summary["passed"],
                    "total": summary["total"],
                    "confidence_interval_95": interval,
                    "latency_ms": summary["latency_ms"],
                    "critical_failures": summary["critical_failures"],
                    "slices": summary["slices"],
                    "cost": cost,
                    "criteria_passed": not reasons,
                    "reasons": reasons,
                }
            )
    eligible = [row for row in rows if row["criteria_passed"]]
    eligible.sort(
        key=lambda r: (r["cost"]["usd_per_success"], r["latency_ms"]["p95"], r["target"], r["arm"])
    )
    pick = eligible[0] if eligible else None
    selected = {key: pick[key] for key in ("target", "arm", "category")} if pick else None
    if evidence_reasons:
        recommendation = {
            "action": "collect_qualified_evidence",
            "selected": None,
            "reasons": evidence_reasons,
        }
    elif pick:
        recommendation = {
            "action": "use_" + pick["category"],
            "selected": selected,
            "reasons": ["lowest_estimated_cost_among_candidates_passing_policy"],
        }
    else:
        recommendation = {
            "action": "review_failures",
            "selected": None,
            "reasons": ["no_candidate_passes_quality_cost_and_latency_requirements"],
        }
    return {
        "report_id": report["id"],
        "report_digest": content_digest(report),
        "policy_id": policy_record["id"],
        "policy_digest": policy_record["digest"],
        "name": policy.name,
        "price_date": policy.price_date.isoformat(),
        "price_source": policy.price_source,
        "monthly_tasks": policy.monthly_tasks,
        "evidence_kind": report["evidence_kind"],
        "transport": report["transport"],
        "evaluation_split": report.get("evaluation_split", "unknown"),
        "rows": rows,
        "scenario_pick": selected,
        "recommendation": recommendation,
        "production_changed": False,
        "limitations": [
            "Cost inputs, categories and revisions are operator declarations, not attestation.",
            "Retry and review assumptions do not alter the observed single-attempt quality score.",
            "GPU costs include all provisioned hours; idle cost is a subset, not an extra charge.",
            "Failed requests may be billed. Such errors block a recommendation.",
            "Wilson intervals describe these cases, not guaranteed future performance.",
            "A test label asserts a holdout. Independent collection still needs verification.",
            "With-lessons means prompt guidance, not evidence that weights were trained.",
        ],
    }


class DecisionService:
    def __init__(self, settings: Settings):
        self.learning = LearningService(settings)
        self.store = self.learning.store
        with self.store.connection() as db:
            db.execute(
                "CREATE TABLE IF NOT EXISTS decision_records ("
                "id TEXT PRIMARY KEY, kind TEXT NOT NULL, body TEXT NOT NULL)"
            )

    def _save(self, kind: str, content: dict) -> dict:
        digest = content_digest(content)
        identifier = content_digest(
            {"kind": kind, "tenant": self.learning.settings.tenant, "content_digest": digest}
        )
        record = {
            "id": identifier,
            "kind": kind,
            "digest": digest,
            "created_at": now(),
            "content": content,
        }
        with self.store.connection() as db:
            db.execute(
                "INSERT OR IGNORE INTO decision_records VALUES (?, ?, ?)",
                (identifier, kind, json.dumps(record)),
            )
        return self.get(kind, identifier)

    def get(self, kind: str, identifier: str) -> dict:
        with self.store.connection() as db:
            row = db.execute(
                "SELECT body FROM decision_records WHERE id=? AND kind=?", (identifier, kind)
            ).fetchone()
        if row is None:
            raise KeyError(identifier)
        value = json.loads(row["body"])
        digest = content_digest(value["content"])
        expected = content_digest(
            {"kind": kind, "tenant": self.learning.settings.tenant, "content_digest": digest}
        )
        if digest != value["digest"] or expected != identifier:
            raise Conflict("Decision record integrity check failed")
        return value

    def list(self, kind: str) -> list[dict]:
        with self.store.connection() as db:
            rows = db.execute(
                "SELECT id FROM decision_records WHERE kind=? ORDER BY rowid DESC LIMIT 200",
                (kind,),
            ).fetchall()
        return [self.get(kind, row["id"]) for row in rows]

    def create_policy(self, policy: DecisionPolicy) -> dict:
        return self._save("policies", policy.model_dump(mode="json"))

    def assess(self, report_id: str, policy_id: str) -> dict:
        return self._save(
            "scorecards",
            score_report(self.learning.report(report_id), self.get("policies", policy_id)),
        )

    def bind(self, policy_id: str, spec: ComparisonSpec, suite: EvaluationSuite) -> ComparisonSpec:
        record = self.get("policies", policy_id)
        policy = DecisionPolicy.model_validate(record["content"])
        actual = {t.name: (t.model, t.model_revision) for t in spec.targets}
        expected = {t.target: (t.model, t.model_revision) for t in policy.models}
        if actual != expected:
            raise ValueError(
                "Comparison targets and revisions must match the frozen decision policy"
            )
        if spec.min_score < policy.min_score or len(suite.cases) < policy.min_samples:
            raise ValueError(
                "Comparison score threshold and case count must meet the frozen policy"
            )
        return spec.model_copy(update={"decision_policy_digest": record["digest"]})
