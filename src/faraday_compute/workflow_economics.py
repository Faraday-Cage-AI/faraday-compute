"""Descriptive cost per correct, on-time trial from one matched report snapshot."""

import math
from collections import Counter
from decimal import Decimal
from fractions import Fraction

from .environment_metrics import money
from .portable_runtime import content_digest
from .workflow_cost_models import COST_FIELDS
from .workflow_costs import project


def _attributed(report):
    """Every request, including additional attempts, must belong to the right trial."""
    if not report["comparison_metrics"]["attribution_known"]:
        return False
    fields = ("batch_id", "task_id", "phase", "repetition")
    counts = Counter(
        (entry["endpoint"], *(entry.get(k) for k in fields)) for entry in report["request_evidence"]
    )
    for case in report["cases"]:
        key = (case["model"], *(case.get(k) for k in fields))
        if counts.pop(key, 0) < max(1, case["requests"]):
            return False
    return not counts


def _spend(entries, *, tokens):
    amount = Decimal(0)
    for entry in entries:
        if entry["status"] == "blocked" and not entry["ledger_recorded"]:
            continue
        if not entry["ledger_recorded"] or entry["status"] not in {"completed", "failed"}:
            return None
        budget = entry.get("budget") or {}
        if not tokens and money(budget.get("held_usd")) != 0:
            return None
        cost = money(
            entry.get("estimated_token_cost_usd") if tokens else budget.get("recorded_charge_usd")
        )
        if cost is None:
            return None
        amount += cost
    return amount


def _price(spend, successes, warmup=None):
    return {
        "total_usd": str(spend) if spend is not None else None,
        "warmup_usd": str(warmup) if warmup is not None else None,
        "usd_per_success": str(spend / successes) if spend is not None and successes else None,
    }


def _crossover(model, observed, months, successes):
    """Fixed and per-attempt components divided by the observed joint success rate."""
    fixed = variable = Fraction()
    for key, _, unit in COST_FIELDS:
        value = Fraction(getattr(model, key))
        if unit == "per_task":
            variable += value
        else:
            fixed += value / months if unit == "setup" else value
    trials = observed["measured_trials"]
    if model.inference_billing == "request_charges":
        variable += Fraction(observed["measured_charges_usd"]) / trials
    return fixed * trials / successes, variable * trials / successes


def _break_even(current, other):
    # Smallest whole monthly volume with strictly lower unit cost from there on.
    if current is None or other is None:
        return None
    extra_fixed = other[0] - current[0]
    saving = current[1] - other[1]
    if saving == 0 and extra_fixed < 0:
        return 1
    return max(1, math.floor(extra_fixed / saving) + 1) if saving > 0 else None


def task_economics(result, report, deadline_ms, groups, basis, spec, reference):
    """The caller has checked source permissions, plan integrity and matched trial identities."""
    if type(deadline_ms) is not int or not 1 <= deadline_ms <= 600_000:
        raise ValueError("Choose a task time limit between 1 and 600000 milliseconds")
    metrics = {row["model"]: row for row in report["comparison_metrics"]["rows"]}
    if any(not metrics[m]["rollout_ms"]["complete"] for m in result["models"]):
        return {**result, "state": "unavailable", "reason": "missing_timings"}
    if not _attributed(report):
        return {**result, "state": "unavailable", "reason": "incomplete_accounting"}
    plan = report["plan"]
    measured = [c for c in report["cases"] if c["phase"] == "measured"]
    successes = {name: set() for name in result["models"]}
    for case in measured:
        if case["passed"] and case["elapsed_ms"] <= deadline_ms:
            successes[case["model"]].add((case["task_id"], case["repetition"]))
    baseline = result["baseline"]
    observed = {m["endpoint"]: m for m in basis["models"]}
    assumptions = {m.endpoint: m for m in spec.models} if spec else {}
    projected = {m["endpoint"]: m for m in project(spec, basis)["rows"]} if spec else {}
    curves = {}
    rows = []
    for name in [baseline, *(m for m in result["models"] if m != baseline)]:
        row = metrics[name]
        qualified = len(successes[name])
        attempts = row["planned_cases"]
        requests = [e for e in report["request_evidence"] if e["endpoint"] == name]
        trials = [e for e in requests if e["phase"] == "measured"]
        warmup = [e for e in requests if e["phase"] == "warmup"]
        prices = {
            key: _price(_spend(trials, tokens=tokens), qualified, _spend(warmup, tokens=tokens))
            for key, tokens in (("recorded", False), ("tokens", True))
        }
        estimate = projected.get(name)
        monthly = None
        if estimate and estimate["complete"]:
            monthly = next(s for s in estimate["scenarios"] if s["name"] == "expected")
            if qualified:
                curves[name] = _crossover(
                    assumptions[name], observed[name], spec.amortization_months, qualified
                )
        prices["plan"] = (
            _price(
                Decimal(monthly["monthly_usd"]),
                Decimal(monthly["monthly_attempts"]) * qualified / attempts,
            )
            if monthly
            else _price(None, 0)
        )
        for key, price in prices.items():
            current = money(rows[0]["prices"][key]["usd_per_success"]) if rows else None
            cost = money(price["usd_per_success"])
            price["savings_pct"] = (
                float(100 * (current - cost) / current) if current and cost is not None else None
            )
        lost = successes[baseline] - successes[name]
        rows.append(
            {
                "model": name,
                "correct": row["passed"],
                "correct_late": row["passed"] - qualified,
                "correct_on_time": qualified,
                "missed": attempts - row["passed"],
                "gained": len(successes[name] - successes[baseline]),
                "lost": len(lost),
                "regressions": [
                    {
                        "task_id": c["task_id"],
                        "repetition": c["repetition"],
                        "reason": "late" if c["passed"] else c["status"],
                    }
                    for c in measured
                    if c["model"] == name and (c["task_id"], c["repetition"]) in lost
                ],
                "p50_ms": row["rollout_ms"]["p50"],
                "p95_ms": row["rollout_ms"]["p95"],
                "prices": prices,
                "cheaper_from_monthly_attempts": _break_even(
                    curves.get(baseline), curves.get(name)
                ),
            }
        )
    target = plan["spec"].get("task_deadline_ms")
    data = {
        "groups": groups,
        "trials_per_model": plan["measured_cases_per_model"],
        "tasks_per_model": plan["unique_tasks_per_model"],
        "deadline_ms": deadline_ms,
        "planned_deadline_ms": target,
        "matches_plan": target == deadline_ms,
        "cost_assumptions": reference,
        "monthly_attempts": spec.monthly_tasks_expected if spec else None,
        "warmup_excluded": True,
        "provider_verified": False,
        "rows": rows,
        "baseline": baseline,
    }
    return {
        **result,
        **data,
        "state": "analysed",
        "basis_digest": content_digest({"report": basis["digest"], "analysis": data}),
    }
