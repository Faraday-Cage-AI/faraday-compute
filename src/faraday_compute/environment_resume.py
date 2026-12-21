"""Continue a single interrupted direct-answer comparison without replaying any dispatch."""

from . import environment_timeouts
from .environment_checks import ComparisonBlocked, issue
from .source_data import encode, sha


def unavailable():
    return ComparisonBlocked([issue("resume_unavailable")])


def remaining(report):
    """The request journal commits BEFORE dispatch. A missing response is never a retry signal."""
    if report.get("original_timeouts"):
        raise unavailable()
    plan = report["plan"]
    spec = plan["spec"]
    if (
        spec["protocol"] != "direct_answer"
        or spec["max_cases"] != "all"
        or spec.get("prompt_search")
    ):
        raise unavailable()
    attempts = report["request_attempts"]
    ids = [a["id"] for a in attempts]
    if ids != report["request_ids"] or len(ids) != len(set(ids)):
        raise unavailable()
    expected = {
        (b["id"], b["model"], task): (b["phase"], b["repetition"])
        for b in plan["batches"]
        for task in b["task_ids"]
    }
    if len(expected) != plan["maximum_model_requests"]:
        raise unavailable()
    used = set()
    for a in attempts:
        key = a["batch_id"], a["endpoint"], a["task_id"]
        if key in used or expected.get(key) != (a["phase"], a["repetition"]) or a["step"] != 1:
            raise unavailable()
        used.add(key)
    seen, retained = set(), []
    for case in report["cases"]:
        key = case["batch_id"], case["model"], case["task_id"]
        if key in seen or expected.get(key) != (case["phase"], case["repetition"]):
            raise unavailable()
        seen.add(key)
        if key in used:
            retained.append(case)
        elif case["status"] != "interrupted" or case["requests"] or case["passed"]:
            raise unavailable()
    if not used <= seen or len(used) == len(expected):
        raise unavailable()
    counts = {name: 0 for name in spec["models"]}
    pending = []
    for batch in plan["batches"]:
        name = batch["model"]
        tasks = [task for task in batch["task_ids"] if (batch["id"], name, task) not in used]
        if tasks:
            counts[name] += len(tasks)
            pending.append({**batch, "task_ids": tasks, "maximum_requests": len(tasks)})
    details = {
        "run_id": report["id"],
        "previous_requests": len(used),
        "unresolved_cases": sum(c["status"] == "interrupted" for c in retained),
        "remaining_by_model": counts,
        "remaining_requests": sum(counts.values()),
        "remaining_digest": sha(encode(pending)),
    }
    return details, pending, retained


def preview(service, db, identifier, spec, run_id, *, retry=False, include_budget_details=False):
    """Bind a new approval to the saved journal and recheck the original approval in full."""
    import json

    state = "completed" if retry else "interrupted"
    row = db.execute(
        "SELECT b.body AS report,r.body AS control FROM environment_benchmarks b "
        "JOIN environment_runs r ON b.id=r.id WHERE b.id=? AND r.state=?",
        (run_id, state),
    ).fetchone()
    if not row:
        raise unavailable()
    report, control = json.loads(row["report"]), json.loads(row["control"])
    original = report["plan"]
    if (
        report["id"] != run_id
        or report["status"] != state
        or report.get("original_timeouts")
        or control.get("reason") != (None if retry else "operator_restarted")
        or control.get("stop_requested_at")
        or report.get("stop_reason")
        or original["environment_id"] != identifier
        or control.get("approved_plan") != original["approval_digest"]
        or service.approval_digest(original) != original["approval_digest"]
        or original["spec"] != service.specification(spec)
    ):
        raise unavailable()
    if retry:
        details, _, retained = environment_timeouts.schedule(report, service, db)
    else:
        details, _, retained = remaining(report)
    current = service.plan(
        identifier,
        spec,
        remaining_by_model=details["remaining_by_model"],
        include_budget_details=include_budget_details,
    )
    if current["approval_digest"] != original["approval_digest"]:
        raise ComparisonBlocked([issue("choices_changed")])
    # Keep the original plan intact on disk and charge only the remaining work in this preview.
    current["resume"] = details
    current["spec"] = {**current["spec"], "resume_run_id": run_id}
    if retry:
        current["spec"]["retry_timeouts"] = True
    current["maximum_model_requests"] = details["remaining_requests"]
    current["approval_digest"] = sha(
        encode({"resume": details, "prior": report, "execution": control})
    )
    current["digest"] = sha(encode({k: v for k, v in current.items() if k != "digest"}))
    if retry:
        report["original_timeouts"] = [
            c
            for c in report["cases"]
            if c["phase"] == "measured" and c["status"] == environment_timeouts.FAILED
        ]
    report["cases"] = retained
    return current, report, control
