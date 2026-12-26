"""Per-model recorded-path measurements, never a price or deployment recommendation.

Use the report's single ledger snapshot. Missing timings/charges remain unknown;
holds and token estimates are not substitute bills. No provider calls occur here.
"""

import math
from collections import Counter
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


def attributed_trials(report):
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


def request_spend(entries, *, tokens):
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


def per_pass(charged, passed):
    # A recorded microdollar split over several successes must not look free.
    price = charged / passed
    rounded = f"{price:.6f}"
    return rounded if Decimal(rounded) == price else f"{price:.12f}"


def batch_measurements(report, model, complete, passed, measured_count):
    planned = [
        batch
        for batch in report["plan"].get("batches", [])
        if batch["model"] == model and batch["phase"] == "measured"
    ]
    rows = [
        batch
        for batch in report.get("batches", [])
        if batch.get("model") == model and batch.get("phase") == "measured"
    ]
    known = {batch["id"]: batch for batch in planned}
    valid = (
        bool(planned) and len(rows) == len(planned) and len({b["id"] for b in rows}) == len(rows)
    )
    seconds = 0
    for row in rows:
        expected = known.get(row["id"], {})
        elapsed = row.get("elapsed_ms")
        if (
            not expected
            or any(
                row.get(key) != expected[key]
                for key in ("model", "phase", "repetition", "task_ids")
            )
            or row.get("status") != "completed"
            or type(elapsed) not in {int, float}
            or not math.isfinite(elapsed)
            or elapsed <= 0
        ):
            valid = False
        else:
            seconds += elapsed / 1000
    valid = complete and valid and seconds > 0
    return {
        "complete": valid,
        "seconds": seconds if valid else None,
        "trials_per_second": measured_count / seconds if valid else None,
        "passed_per_second": passed / seconds if valid else None,
        "includes_orchestration": True,
    }


def measurements(report):
    plan = report["plan"]
    total_planned = plan["cases_per_model"]
    planned = plan.get("measured_cases_per_model", total_planned)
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
        all_cases = [case for case in report["cases"] if case["model"] == name]
        cases = [case for case in all_cases if case.get("phase", "measured") == "measured"]
        schedule = [batch for batch in plan.get("batches", []) if batch["model"] == name]
        expected = {
            (batch["id"], task): (batch["phase"], batch["repetition"])
            for batch in schedule
            for task in batch["task_ids"]
        }
        identities = [(case.get("batch_id"), case["task_id"]) for case in all_cases]
        identity_complete = (
            (
                set(identities) == set(expected)
                and all(
                    (case.get("phase"), case.get("repetition")) == expected.get(identity)
                    for case, identity in zip(all_cases, identities, strict=True)
                )
            )
            if schedule
            else len({case["task_id"] for case in all_cases}) == total_planned
        )
        entries = [entry for entry in evidence if entry.get("endpoint") == name]
        request_failures = sum(
            case["status"] == "model_request_failed_or_blocked" for case in cases
        )
        complete = (
            run_complete
            and not request_failures
            and planned > 0
            and len(all_cases) == total_planned
            and len(cases) == planned
            and len(set(identities)) == total_planned
            and identity_complete
            and all(
                case["status"] not in UNFINISHED and case.get("harbor_verified", True) is True
                for case in all_cases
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
        estimated, missing_estimates = Decimal(0), 0
        missing_charges, unknown_requests = 0, 0
        for entry in entries:
            if entry["status"] == "blocked" and not entry.get("ledger_recorded"):
                continue  # Explicitly rejected before a reservation: no charge admitted.
            budget = entry.get("budget") or {}
            estimate = money(entry.get("estimated_token_cost_usd"))
            estimated += estimate or Decimal(0)
            missing_estimates += estimate is None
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
            and len(entries) >= sum(case["requests"] for case in all_cases)
            and not missing_charges
            and not unknown_requests
            and held == 0
        )
        cost_complete = complete and accounting_complete
        passed = (
            sum(case["passed"] for case in cases if case["status"] not in UNFINISHED)
            if schedule
            else summary["passed"]
        )
        estimate_complete = (
            complete
            and attribution_known
            and not missing_estimates
            and len(entries) >= sum(case["requests"] for case in all_cases)
        )
        rows.append(
            {
                **summary,
                "planned_cases": planned,
                "completed_cases": sum(case["status"] not in UNFINISHED for case in cases),
                "passed": passed,
                "coverage_gaps": sum(case["status"] == "out_of_coverage" for case in cases),
                "request_failures": request_failures,
                "unique_tasks": plan.get("unique_tasks_per_model", total_planned),
                "warmup_trials": total_planned - planned,
                "complete": complete,
                "pass_rate": passed / planned if complete and planned else None,
                "throughput": batch_measurements(report, name, complete, passed, planned),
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
                    "usd_per_passed_task": per_pass(charged, passed)
                    if cost_complete and passed
                    else None,
                },
                "token_estimate": {
                    "complete": estimate_complete,
                    "unknown_requests": missing_estimates,
                    "total_usd": str(estimated) if estimate_complete else None,
                    "usd_per_passed_task": str(estimated / passed)
                    if estimate_complete and passed
                    else None,
                    "includes_full_operating_cost": False,
                    "provider_verified": False,
                },
            }
        )
    return {
        "version": 2 if plan.get("batches") else 1,
        "scope": "recorded_path_rollout",
        "attribution_known": attribution_known,
        "provider_verified": False,
        "includes_full_operating_cost": False,
        "rows": rows,
    }
