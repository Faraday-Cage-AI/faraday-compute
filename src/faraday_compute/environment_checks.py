"""Safe comparison diagnostics. Never persist exception or provider response text."""

from .source_eligibility import SourceBlocked
from .store import Conflict

MESSAGES = {
    "native_tools": (
        "Register native tool support and a template reference.",
        "Use a reviewed endpoint that supports native tools, or preview JSON actions.",
    ),
    "endpoint_paused": ("This endpoint is paused.", "Review its state in Inference."),
    "request_allowance": (
        "The endpoint has insufficient request allowance.",
        "Reduce tasks or use a reviewed endpoint with enough remaining requests.",
    ),
    "missing_budget": (
        "No inference budget is attached.",
        "Attach an approved budget in Inference.",
    ),
    "credential_missing": (
        "The host credential is not configured.",
        "Ask the operator to configure the approved endpoint credential on the host.",
    ),
    "context_limit": (
        "Recorded context exceeds the endpoint conversation limit.",
        "Choose an endpoint that can accept this workflow's full recorded context.",
    ),
    "budget_paused": ("This budget is paused.", "Review the budget in Inference."),
    "budget_allowance": (
        "Available funds do not cover the full comparison allowance.",
        "Review existing holds, reduce tasks or approve a suitable budget. "
        "Estimates do not release funds.",
    ),
    "comparison_allowance": (
        "The selected tasks exceed the reviewed request limit.",
        "Reduce tasks or models, or review a larger request allowance.",
    ),
    "source_permission_changed": (
        "The source is no longer eligible for evaluation.",
        "Open the environment to review expiry, withdrawal and current source permissions.",
    ),
    "environment_unavailable": (
        "The environment files could not be verified.",
        "Open the environment and check its source and file integrity before a new preview.",
    ),
    "endpoint_unavailable": (
        "The registered endpoint could not be verified.",
        "Review its configuration and budget in Inference, then preview again.",
    ),
    "choices_changed": (
        "Comparison choices changed; preview and approve them again.",
        "Review a fresh preview before submitting another run.",
    ),
    "worker_unavailable": (
        "The comparison worker is unavailable; no run was submitted by this attempt.",
        "Ask the operator to restore service, then refresh the preview.",
    ),
    "queue_full": (
        "Four comparisons are already active or queued; wait or stop one.",
        "Review Recent comparisons, then refresh the preview when a slot is available.",
    ),
    "checks_unavailable": (
        "The comparison checks could not be completed.",
        "Inspect the environment and endpoints, then request a new preview.",
    ),
}


def issue(code, *, endpoint=None, budget=None):
    message, next_step = MESSAGES[code]
    return {"code": code, "message": message, "next_step": next_step} | {
        key: value for key, value in {"endpoint": endpoint, "budget": budget}.items() if value
    }


class ComparisonBlocked(Conflict):
    def __init__(self, issues):
        self.issues = issues
        super().__init__(" ".join(item["message"] for item in issues))


class ComparisonAdmission(Conflict):
    def __init__(self, run_id, *, issues=None, existing=False):
        self.run_id, self.issues, self.existing = run_id, issues or [], existing
        super().__init__(
            "Comparison ID already used; open its saved report"
            if existing
            else " ".join(item["message"] for item in self.issues)
        )


def preflight_issues(error):
    if isinstance(error, ComparisonBlocked):
        return error.issues
    if isinstance(error, SourceBlocked):
        return [issue("source_permission_changed")]
    if isinstance(error, (KeyError, FileNotFoundError)):
        return [issue("environment_unavailable")]
    return [issue("checks_unavailable")]
