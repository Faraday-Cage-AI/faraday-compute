"""Metadata-only comparison evidence from one request/charge ledger snapshot."""

from decimal import Decimal

from .comparison_traces import captured_trace
from .environment_checks import MESSAGES, issue
from .store import now


def failure_code(value):
    return value if isinstance(value, str) and value in MESSAGES else "request_failed"


def project_requests(inference, report, db):
    attempts = {a["id"]: a for a in report.get("request_attempts", [])}
    accounting = dict(
        reserved_attempts=0, pending=0, failed=0, completed=0, unknown=0, not_reserved=0
    )
    evidence, issues = [], []
    held, charged = Decimal(0), Decimal(0)
    unrecorded, awaiting_charge = 0, 0
    for request_id in report["request_ids"]:
        attempt = attempts.get(request_id, {})
        entry = {
            "id": request_id,
            "endpoint": attempt.get("endpoint"),
            "task_id": attempt.get("task_id"),
            "step": attempt.get("step"),
            "batch_id": attempt.get("batch_id"),
            "phase": attempt.get("phase"),
            "repetition": attempt.get("repetition"),
            "attempted_at": attempt.get("at"),
            "budget": None,
            "failure": None,
            "captured_trace": captured_trace(db, request_id),
        }
        try:
            request = inference.request(request_id, db)
        except KeyError:
            # Legacy not_reserved is a count of missing ledger records, not proof
            # that a request was blocked. Only an explicit rejection proves that.
            accounting["not_reserved"] += 1
            blocked = attempt.get("before_reservation") is True
            entry.update(status="blocked" if blocked else "not_recorded", ledger_recorded=False)
            unrecorded += not blocked
        else:
            entry.update(
                status=request["status"],
                ledger_recorded=True,
                endpoint=request["endpoint"],
                budget=request["budget"],
                started_at=request["started_at"],
                finished_at=request.get("finished_at"),
                usage=request.get("usage"),
                estimated_token_cost_usd=request.get("estimated_token_cost_usd"),
                token_cost_basis=request.get("token_cost_basis"),
                provider_request_id=request.get("provider_request_id"),
                response_model=request.get("response_model"),
                finish_reason=request.get("finish_reason"),
                unknown_review=request.get("unknown_review"),
            )
            accounting["reserved_attempts"] += 1
            if request["status"] in accounting:
                accounting[request["status"]] += 1
            budget = request["budget"]
            if budget:
                held += Decimal(budget["held_usd"])
                charge = budget["recorded_charge_usd"]
                charged += Decimal(charge or "0")
                awaiting_charge += charge is None
            else:
                unrecorded += 1  # Historical requests may predate the budget ledger.
            if request.get("failure_code") or request["status"] == "failed":
                entry["failure"] = issue(
                    failure_code(request.get("failure_code")), endpoint=entry["endpoint"]
                )
        if attempt.get("failure_code"):
            entry["failure"] = issue(
                failure_code(attempt["failure_code"]), endpoint=entry["endpoint"]
            )
        if entry["failure"]:
            issues.append(entry["failure"])
        contract = report["plan"].get("budget_contracts", {}).get(entry["endpoint"])
        entry["review_budget"] = (
            entry["budget"]["name"] if entry["budget"] else contract["name"] if contract else None
        )
        evidence.append(entry)
    return {
        "request_accounting": accounting,
        "request_evidence": evidence,
        "request_costs": {
            "held_usd": f"{held:.6f}",
            "recorded_charges_usd": f"{charged:.6f}",
            "awaiting_charge_review": awaiting_charge,
            "unrecorded_accounting": unrecorded,
            "provider_verified": False,
        },
        "request_issues": issues,
        "evidence_checked_at": now(),
    }
