"""Common gates for plan checks, supervised activation and managed releases."""

from .store import Conflict


def comparison_gate(report, baseline=None):
    reasons = [] if report["gate_passed"] else ["Evaluation threshold or error gate failed"]
    if baseline is not None:
        if any(report[k] != baseline[k] for k in ("dataset_sha256", "metric", "total")):
            raise Conflict("Baseline must use the same dataset, metric, and case count")
        if report["score"] < baseline["score"]:
            reasons.append("Candidate score regressed against baseline")
    return reasons


def require_customer_evidence(
    kind, passed, *, message="Activation requires HTTP evaluation on a customer-labeled suite"
):
    if not passed:
        raise Conflict("Comparison did not pass its quality and regression gates")
    if kind != "customer":
        raise Conflict(message)
