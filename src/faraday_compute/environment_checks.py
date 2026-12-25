"""Safe comparison diagnostics. Never persist exception or provider response text."""

from .aws_inference import MESSAGES as AWS_MESSAGES
from .source_eligibility import SourceBlocked
from .store import Conflict

MESSAGES = {
    "provider_timeout": (
        "The provider returned a timeout.",
        "The provider may still charge for this call. Check the receipt before approving a retry.",
    ),
    "retry_unavailable": (
        "No verified development timeouts are eligible for another request.",
        "Check delivery receipts and the 256-request run limit. Final tests stay frozen.",
    ),
    "resume_unavailable": (
        "This comparison cannot be resumed safely.",
        "Only interrupted full-split direct answers with untouched tasks can continue.",
    ),
    "evaluation_rules_changed": (
        "The comparison no longer matches its frozen evaluation rules.",
        "Restore the reviewed models and settings, or freeze new rules before using the test set.",
    ),
    "evaluation_rules_unavailable": (
        "The saved evaluation rules could not be verified.",
        "Open Evaluation rules and check the saved record before running.",
    ),
    "evaluation_test_used": (
        "This environment's test partition already has an admitted comparison.",
        "Open that report. Use development data for iteration and a new independently reviewed "
        "test set for another final test. Stopping does not reset recorded test use.",
    ),
    "workflow_runtime_unavailable": (
        "The configured workflow runtime is unavailable.",
        "Ask the operator to install the pinned Harbor worker runtime, then preview again. "
        "No model requests were started.",
    ),
    "reply_capture_required": (
        "This endpoint cannot save replies under the dataset approval.",
        "Use output capture for evaluation with the same tenant, project, data origin, "
        "approver, access list and rights reference. Check both endpoints before running.",
    ),
    "capture_policy_mismatch": (
        "The endpoint's trace policy does not match this environment's data approval.",
        "Use an endpoint with capture disabled or an explicitly reviewed matching project, "
        "data origin and source-use policy. Preview again before running.",
    ),
    "native_tools": (
        "Register native tool support and a template reference.",
        "Use a reviewed endpoint that supports native tools, or preview JSON actions.",
    ),
    "endpoint_paused": ("This endpoint is paused.", "Review its state in Inference."),
    "request_allowance": (
        "The endpoint has insufficient request allowance.",
        "Reduce tasks or use a reviewed endpoint with enough remaining requests.",
    ),
    "comparison_concurrency": (
        "The requested concurrency exceeds this endpoint's approved limit.",
        "Reduce concurrent tasks or use an endpoint with a reviewed higher limit.",
    ),
    "comparison_rate_deadline": (
        "The request rate cannot fit the full allowance before the run deadline.",
        "Choose fewer tasks or a longer deadline. Leave room for provider and grader latency.",
    ),
    "comparison_tasks": (
        "There are fewer evaluation tasks than requested concurrent tasks.",
        "Choose more tasks or reduce concurrency before comparing throughput.",
    ),
    "comparison_budget_concurrency": (
        "The requested concurrency exceeds this budget's shared limit.",
        "Reduce concurrent tasks or use a budget with a reviewed higher limit.",
    ),
    "missing_budget": (
        "No inference budget is attached.",
        "Attach an approved budget in Inference.",
    ),
    "personal_provider": (
        "The comparison needs matching personal credentials and approved destinations.",
        "Choose direct models and provide one key per selected provider at submission.",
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
    "monthly_budget": (
        "The monthly budget cannot cover these requests.",
        "Reduce the workload or ask a workspace admin to review Budgets.",
    ),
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
    "endpoint_busy": (
        "The endpoint reached its in-flight request limit.",
        "Review pending requests before approving another comparison.",
    ),
    "budget_busy": (
        "The shared budget reached its in-flight request limit.",
        "Review requests using this budget before approving another comparison.",
    ),
    "budget_request_allowance": (
        "Available funds did not cover the next request hold.",
        "Review held funds and recorded charges. Reconcile only with billing evidence.",
    ),
    "output_limit": (
        "The output token limit exceeded the endpoint allowance.",
        "Review the endpoint and comparison limits before a new preview.",
    ),
    "response_failed": (
        "The model request did not return a valid response.",
        "Inspect its request record and provider billing evidence. Its hold remains; "
        "nothing was retried automatically.",
    ),
    "request_failed": (
        "The request could not be completed.",
        "Inspect its saved ledger evidence and the original runner before starting again.",
    ),
}
MESSAGES.update(
    {
        "aws_" + code: (
            "The AWS request stopped at an identity, access or connection check.",
            message + " Inspect the request hold before approving another run.",
        )
        for code, message in AWS_MESSAGES.items()
    }
)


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
