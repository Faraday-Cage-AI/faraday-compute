"""Per-model recorded-path measurements, never a price or deployment recommendation.

Use the report's single ledger snapshot. Missing timings/charges remain unknown;
holds and token estimates are not substitute bills. No provider calls occur here.
"""

import math
from decimal import Decimal, InvalidOperation

UNFINISHED = {"pending", "running", "awaiting_verification", "interrupted"}


def money(value):
    if value is None or isinstance(value, bool):
        return None
    try:
        amount = Decimal(str(value))
    except InvalidOperation:
        return None
    return amount if amount.is_finite() and amount >= 0 else None


def measurements(report):
    plan = report["plan"]
    planned = plan["cases_per_model"]
    models = plan["spec"]["models"]
    evidence = report.get("request_evidence", [])
    identifiers = [entry.get("id") for entry in evidence]
    # Historical journals can lack attribution. Never silently drop that cost
    # and present a different model as cheaper.
    attribution_known = (
        all(isinstance(identifier, str) and identifier for identifier in identifiers)
        and len(identifiers) == len(set(identifiers))
        and set(identifiers) == set(report["request_ids"])
        and all(entry.get("endpoint") in models for entry in evidence)
    )
    run_complete = report["status"] == "completed" and (
        not report.get("execution") or report["execution"]["state"] == "completed"
    )
    rows = []
    for summary in report["summary"]:
        name = summary["model"]
        cases = [case for case in report["cases"] if case["model"] == name]
        entries = [entry for entry in evidence if entry.get("endpoint") == name]
        complete = (
            run_complete
            and planned > 0
            and len(cases) == planned
            and len({case["task_id"] for case in cases}) == planned
            and all(
                case["status"] not in UNFINISHED and case.get("harbor_verified", True) is True
                for case in cases
            )
        )
        elapsed = sorted(
            value
            for case in cases
            if case["status"] not in UNFINISHED
            and type(value := case.get("elapsed_ms")) in {int, float}
            and math.isfinite(value)
            and value >= 0
        )
        timing_complete = complete and len(elapsed) == planned and planned > 0
        held, charged = Decimal(0), Decimal(0)
        missing_charges, unknown_requests = 0, 0
        for entry in entries:
            if entry["status"] == "blocked" and not entry.get("ledger_recorded"):
                continue  # Explicitly rejected before a reservation: no charge admitted.
            budget = entry.get("budget") or {}
            hold, charge = money(budget.get("held_usd")), money(budget.get("recorded_charge_usd"))
            held += hold or Decimal(0)
            charged += charge or Decimal(0)
            missing_charges += charge is None
            unknown_requests += (
                not entry.get("ledger_recorded")
                or entry["status"] in {"pending", "unknown", "not_recorded"}
                or hold is None
            )
        accounting_complete = (
            attribution_known
            and len(entries) >= sum(case["requests"] for case in cases)
            and not missing_charges
            and not unknown_requests
            and held == 0
        )
        cost_complete = complete and accounting_complete
        passed = summary["passed"]
        rows.append(
            {
                **summary,
                "complete": complete,
                "pass_rate": passed / planned if complete and planned else None,
                "rollout_ms": {
                    "samples": len(elapsed),
                    "complete": timing_complete,
                    "p50": elapsed[math.ceil(len(elapsed) * 0.5) - 1] if timing_complete else None,
                    "p95": elapsed[math.ceil(len(elapsed) * 0.95) - 1] if timing_complete else None,
                },
                "model_cost": {
                    "held_usd": f"{held:.6f}" if attribution_known else None,
                    "recorded_charges_usd": f"{charged:.6f}" if attribution_known else None,
                    "missing_charges": missing_charges,
                    "unknown_requests": unknown_requests,
                    "complete": cost_complete,
                    "usd_per_passed_task": f"{charged / passed:.6f}"
                    if cost_complete and passed
                    else None,
                },
            }
        )
    return {
        "version": 1,
        "scope": "recorded_path_rollout",
        "attribution_known": attribution_known,
        "provider_verified": False,
        "includes_full_operating_cost": False,
        "rows": rows,
    }
