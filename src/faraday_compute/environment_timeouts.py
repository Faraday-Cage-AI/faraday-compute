"""One separately approved retry of confirmed, measured development timeouts."""

import math

from .environment_checks import ComparisonBlocked, issue
from .source_data import encode, sha

TIMEOUTS = {"aws_runtime_timeout", "provider_timeout"}
FAILED = "model_request_failed_or_blocked"


def eligible(spec):
    return (
        spec["split"] == "dev"
        and spec["protocol"] == "direct_answer"
        and not spec.get("prompt_search")
        and not spec.get("evaluation_policy_id")
    )


def unavailable():
    return ComparisonBlocked([issue("retry_unavailable")])


def _key(item):
    return item["batch_id"], item.get("endpoint", item.get("model")), item["task_id"]


def schedule(report, service=None, db=None):
    """Require a bijection of schedule, journal, cases and terminal receipts.

    At dispatch, reconstruct the approved subset from the retained original timeout
    rows, before accepting any additional intent. Never treat a missing receipt as a
    timeout, and never select a wrong answer or a completed repetition.
    """
    plan = report["plan"]
    if not eligible(plan["spec"]):
        raise unavailable()
    expected = {
        (b["id"], b["model"], task): (b["phase"], b["repetition"])
        for b in plan["batches"]
        for task in b["task_ids"]
    }
    attempts = report["request_attempts"]
    ids = [a["id"] for a in attempts]
    cases = [*report["cases"], *report.get("original_timeouts", [])]
    by_trial = {_key(c): c for c in cases}
    if (
        ids != report["request_ids"]
        or len(ids) != len(set(ids))
        or len(ids) != len(expected)
        or len(ids) != plan["maximum_model_requests"]
        or len(cases) != len(expected)
        or set(by_trial) != set(expected)
        or {_key(a) for a in attempts} != set(expected)
    ):
        raise unavailable()
    targets, selected = [], set()
    for a in attempts:
        key = _key(a)
        case = by_trial[key]
        if (
            any((r["phase"], r["repetition"]) != expected[key] for r in (a, case))
            or a["step"] != 1
            or a.get("before_reservation")
            or (
                plan["execution_contract"]["engine"] == "harbor" and not case.get("harbor_verified")
            )
        ):
            raise unavailable()
        failed = a.get("failure_code") in TIMEOUTS
        if failed:
            elapsed = case.get("elapsed_ms")
            if (
                case["status"] != FAILED
                or case["requests"]
                or case["passed"]
                or type(elapsed) not in (int, float)
                or not math.isfinite(elapsed)
                or elapsed < 0
            ):
                raise unavailable()
            if case["phase"] == "measured":
                targets.append(a["id"])
                selected.add(key)
        elif a.get("failure_code") or case["status"] == FAILED or case["requests"] != 1:
            raise unavailable()
        if service:
            receipt = service.inference.request(a["id"], db)
            if (
                receipt["id"] != a["id"]
                or receipt["status"] != ("failed" if failed else "completed")
                or receipt.get("failure_code") != a.get("failure_code")
                or receipt["endpoint"] != a["endpoint"]
                or receipt["endpoint_digest"] != plan["endpoint_digests"][a["endpoint"]]
                or not receipt.get("finished_at")
                or not receipt.get("budget")
            ):
                raise unavailable()
    if not selected or len(ids) + len(targets) > 256:
        raise unavailable()
    counts = dict.fromkeys(plan["spec"]["models"], 0)
    pending = []
    for b in plan["batches"]:
        tasks = [t for t in b["task_ids"] if (b["id"], b["model"], t) in selected]
        if tasks:
            counts[b["model"]] += len(tasks)
            pending.append({**b, "task_ids": tasks, "maximum_requests": len(tasks)})
    details = {
        "run_id": report["id"],
        "retry_timeouts": True,
        "failed_request_ids": targets,
        "previous_requests": len(ids),
        "remaining_requests": len(targets),
        "remaining_by_model": counts,
        "unresolved_cases": 0,
        "remaining_digest": sha(encode(pending)),
    }
    retained = [case for case in cases if _key(case) not in selected]
    return details, pending, retained


def check_dispatch(service, report):
    with service.store.connection() as db:
        db.execute("BEGIN")
        details, _, retained = schedule(report, service, db)
        if retained != report["cases"] or details != report["resume"]:
            raise unavailable()
        return details
