"""Paired, exploratory uncertainty from saved workflow evidence. Never dispatches work."""

import math
import random
from collections import defaultdict
from decimal import Decimal

from .environment_metrics import money
from .environment_schedule import selected_tasks
from .portable_runtime import content_digest
from .workflow_cost_models import COST_FIELDS, WorkflowCostSpec
from .workflow_costs import cost_basis
from .workflow_economics import task_economics

RESAMPLES = 9999
MIN_GROUPS = 20  # A product floor, not a statistical guarantee of adequate sample size.
SEED = 20261210
KEYS = ("pass_rate", "rollout_p95_ms", "cost_per_pass_usd")


def percentile(values, fraction):
    """Linear-interpolated percentile, as used for percentile bootstrap bounds."""
    ordered = sorted(values)
    position = (len(ordered) - 1) * fraction
    low, high = math.floor(position), math.ceil(position)
    return ordered[low] + (ordered[high] - ordered[low]) * (position - low)


def statistics(trials, overhead):
    passed = sum(t[0] for t in trials)
    times = [t[1] for t in trials]
    charges = [t[2] for t in trials]
    return (
        passed / len(trials),
        sorted(times)[math.ceil(len(times) * 0.95) - 1]
        if all(t is not None for t in times)
        else None,
        (overhead * len(trials) + sum(charges)) / passed
        if overhead is not None and passed and all(c is not None for c in charges)
        else None,
    )


def metric_result(key, baseline, candidate, samples, groups, alpha):
    delta = candidate - baseline if baseline is not None and candidate is not None else None
    interval, direction = None, "inconclusive"
    if delta is None:
        reason = "missing_costs_or_no_passes" if key == "cost_per_pass_usd" else "missing_timings"
    elif groups < MIN_GROUPS:
        reason = "too_few_groups"
    elif len(samples) != RESAMPLES or any(x is None or not math.isfinite(x) for x in samples):
        # A resample with zero successes is undefined, not a draw we can silently discard.
        reason = "undefined_resamples"
    elif max(samples) - min(samples) <= 1e-12 * max(1.0, abs(delta)):
        reason = "insufficient_variation"
    else:
        low, high = percentile(samples, alpha / 2), percentile(samples, 1 - alpha / 2)
        if low == high:
            reason = "insufficient_variation"
        else:
            interval = {"low": low, "high": high}
            direction = "higher" if low > 0 else "lower" if high < 0 else "inconclusive"
            reason = "interval_crosses_zero" if direction == "inconclusive" else None
    return {
        "key": key,
        "baseline": baseline,
        "candidate": candidate,
        "difference": delta,
        "interval": interval,
        "direction": direction,
        "reason": reason,
    }


def paired_summary(grouped, baseline, overheads):
    """Resample whole groups with the same indices for every endpoint and metric."""
    groups = sorted(grouped)
    models = sorted(overheads)
    observed = {
        model: statistics([t for g in groups for t in grouped[g][model]], overheads[model])
        for model in models
    }
    candidates = [m for m in models if m != baseline]
    # Cover every possible baseline selection within this run, not just the displayed one.
    comparisons = math.comb(len(models), 2) * len(KEYS)
    alpha = 0.05 / comparisons
    draws = {model: [[] for _ in KEYS] for model in candidates}
    if len(groups) >= MIN_GROUPS:
        rng = random.Random(SEED)
        for _ in range(RESAMPLES):
            selected = [groups[rng.randrange(len(groups))] for _ in groups]
            values = {
                m: statistics([t for g in selected for t in grouped[g][m]], overheads[m])
                for m in models
            }
            for model in candidates:
                for i, (a, b) in enumerate(zip(values[baseline], values[model], strict=True)):
                    draws[model][i].append(b - a if a is not None and b is not None else None)
    return {
        "groups": len(groups),
        "trials_per_model": sum(len(grouped[g][baseline]) for g in groups),
        "rows": [
            {
                "candidate": model,
                "metrics": [
                    metric_result(
                        key,
                        observed[baseline][i],
                        observed[model][i],
                        draws[model][i],
                        len(groups),
                        alpha,
                    )
                    for i, key in enumerate(KEYS)
                ],
            }
            for model in candidates
        ],
        "method": {
            "name": "paired_group_percentile_bootstrap",
            "version": 1,
            "resamples": RESAMPLES if len(groups) >= MIN_GROUPS else 0,
            "seed": SEED,
            "minimum_groups": MIN_GROUPS,
            "family_confidence": 0.95,
            "individual_confidence": 1 - alpha,
            "comparisons": comparisons,
            "multiplicity": "bonferroni_all_model_pairs_and_three_metrics",
            "coverage": "approximate_not_guaranteed",
        },
    }


def trial_charges(report):
    """Keep all attempts attached to their trial; missing attribution is never zero cost."""
    charges = defaultdict(lambda: Decimal(0))
    counts = defaultdict(int)
    cases = {(c["model"], c.get("batch_id"), c["task_id"]): c for c in report["cases"]}
    if not report["comparison_metrics"]["attribution_known"]:
        return {}
    for entry in report["request_evidence"]:
        key = (entry.get("endpoint"), entry.get("batch_id"), entry.get("task_id"))
        case = cases.get(key)
        if case is None or any(entry.get(k) != case.get(k) for k in ("phase", "repetition")):
            return {}
        counts[key] += 1
        charges[key]  # Initialize explicit pre-reservation rejections as zero.
        if entry["status"] == "blocked" and not entry["ledger_recorded"]:
            continue
        budget = entry.get("budget") or {}
        amount = money(budget.get("recorded_charge_usd"))
        if (
            not entry["ledger_recorded"]
            or entry["status"] not in {"completed", "failed"}
            or money(budget.get("held_usd")) != 0
            or amount is None
        ):
            charges[key] = None
        elif charges[key] is not None:
            charges[key] += amount
    return {
        key: float(amount)
        for key, amount in charges.items()
        if amount is not None and counts[key] >= cases[key]["requests"]
    }


class WorkflowComparisons:
    def __init__(self, environments):
        self.environments = environments

    def costs(self, report, source, db):
        """Prefer pre-test assumptions; otherwise use this run's current reviewed worksheet."""
        service = self.environments
        planner = service.evaluations.costs
        binding = report["plan"].get("evaluation_policy")
        if binding:
            record = service.evaluations.get(binding["id"], db)
            if record["cost_spec"] and report.get("evaluation", {}).get("state") == "assessed":
                return WorkflowCostSpec.model_validate(record["cost_spec"]), {
                    "kind": "frozen_evaluation_rules",
                    "id": record["id"],
                    "digest": record["digest"],
                    "state": "current",
                }
        basis = cost_basis(report, source)
        record = planner._latest(report["id"], db)
        view = planner._view(basis, record)
        if record is None:
            return None, {"state": "missing"}
        reference = {
            "kind": "run_cost_plan",
            "revision": record["revision"],
            "digest": record["digest"],
            "state": "stale" if view["stale"] else "current",
        }
        return (
            None if view["stale"] else WorkflowCostSpec.model_validate(record["spec"])
        ), reference

    def get(self, run_id, baseline=None, *, deadline_ms=None):
        service = self.environments
        with service.store.connection() as db:
            db.execute("BEGIN")
            report = service.report(run_id, db)
            plan = report["plan"]
            models = plan["spec"]["models"]
            baseline = baseline or models[0]
            if baseline not in models or len(models) < 2:
                raise ValueError("Choose a baseline from a comparison with at least two models")
            result = {
                "schema_version": 1,
                "run_id": run_id,
                "baseline": baseline,
                "models": models,
                "environment_id": plan["environment_id"],
                "partition": plan["spec"]["split"],
                "evidence_kind": plan["evidence_kind"],
                "scope": "recorded_path",
                "exploratory": True,
                "recommendation": None,
                "production_changed": False,
                "model_requests_made": 0,
                "checked_at": report["evidence_checked_at"],
                "rows": [],
            }
            try:
                manifest = service.artifacts.load("environments", plan["environment_id"])
                source = service.eligibility.inspect(manifest, db)
                tasks = selected_tasks(
                    service.artifacts.tasks(plan["environment_id"], plan["spec"]["split"]),
                    plan["spec"]["max_cases"],
                )
                if not source["usable"]:
                    return {**result, "state": "unavailable", "reason": "source_unavailable"}
                if (
                    not plan.get("batches")
                    or plan.get("approval_digest") != service.approval_digest(plan)
                    or set(c["model"] for c in report["cases"]) - set(models)
                    or not all(m["complete"] for m in report["comparison_metrics"]["rows"])
                    or report.get("evaluation", {}).get("state") == "unavailable"
                    or (
                        plan["execution_contract"]["engine"] == "harbor"
                        and any(c.get("harbor_verified") is not True for c in report["cases"])
                    )
                ):
                    return {**result, "state": "unavailable", "reason": "incomplete_comparison"}
                spec, cost_reference = self.costs(report, source, db)
            except (KeyError, ValueError, OSError):
                return {**result, "state": "unavailable", "reason": "evidence_unavailable"}
        # The database snapshot is closed before resampling; no worker/charge writes are held up.
        by_task = {t["id"]: content_digest(t["group"]) for t in tasks}
        expected = {(t, r) for t in by_task for r in range(1, plan["spec"]["repetitions"] + 1)}
        measured = [c for c in report["cases"] if c.get("phase") == "measured"]
        if any(
            {(c["task_id"], c.get("repetition")) for c in measured if c["model"] == m} != expected
            for m in models
        ) or any(
            type(c.get("passed")) is not bool or c["passed"] != (c["status"] == "passed")
            for c in measured
        ):
            return {**result, "state": "unavailable", "reason": "unpaired_trials"}
        if deadline_ms is not None:
            return task_economics(
                result,
                report,
                deadline_ms,
                len(set(by_task.values())),
                cost_basis(report, source),
                spec,
                cost_reference,
            )
        overheads, included = dict.fromkeys(models), set()
        if spec:
            for model in spec.models:
                if any(getattr(model, key) is None for key, _, _ in COST_FIELDS):
                    continue
                volume = spec.monthly_tasks_expected
                overheads[model.endpoint] = float(
                    sum(
                        (
                            getattr(model, key) / spec.amortization_months / volume
                            if unit == "setup"
                            else getattr(model, key) / volume
                            if unit == "monthly"
                            else getattr(model, key)
                        )
                        for key, _, unit in COST_FIELDS
                    )
                )
                if model.inference_billing == "included_in_hosting":
                    included.add(model.endpoint)
            cost_reference = {**cost_reference, "monthly_tasks": spec.monthly_tasks_expected}
        charges = trial_charges(report)
        unknown_costs = {
            m["model"]
            for m in report["comparison_metrics"]["rows"]
            if not m["model_cost"]["complete"]
        }
        grouped = defaultdict(lambda: defaultdict(list))
        for case in sorted(measured, key=lambda c: (c["task_id"], c["repetition"], c["model"])):
            model = case["model"]
            timing = case.get("elapsed_ms")
            valid_time = type(timing) in {int, float} and math.isfinite(timing) and timing >= 0
            grouped[by_task[case["task_id"]]][model].append(
                (
                    int(case["passed"]),
                    timing if valid_time else None,
                    0.0
                    if model in included
                    else None
                    if model in unknown_costs
                    else charges.get((model, case["batch_id"], case["task_id"])),
                )
            )
        summary = paired_summary(grouped, baseline, overheads)
        return {
            **result,
            **summary,
            "state": "analysed",
            "cost_assumptions": cost_reference,
            "warmup_excluded": True,
            "basis_digest": content_digest(
                {
                    "plan": plan["approval_digest"],
                    "groups": grouped,
                    "cost": cost_reference,
                    "charges": cost_basis(report, source)["digest"],
                    "method": summary["method"],
                    "baseline": baseline,
                }
            ),
        }
