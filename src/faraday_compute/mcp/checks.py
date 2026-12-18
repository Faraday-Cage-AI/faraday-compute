"""Scoped answer check previews. Never retain a result page in a pending change."""

from uuid import UUID

from pydantic import Field, StrictBool

from .. import answer_checks as checks
from ..learning_models import Contract, Digest, Name
from .operator import Problem


class Proposal(Contract):
    model: Name
    rule: checks.AnswerCheckRule
    limit: int = Field(default=100, strict=True, ge=1, le=256)


class Approval(Contract):
    preview_id: UUID
    approval_digest: Digest
    approved: StrictBool


async def example(op, args):
    """Try a JSON answer check on six synthetic replies. No data, model or endpoint required."""
    data = await op.request("inference/checks/example")
    sample = checks.AnswerCheckExample.model_validate(data)
    if sample != checks.example():
        raise Problem("Check the operator's answer check example.")
    return sample.model_dump(mode="json")


async def preview(op, args):
    """Test one rule on recent replies without saving. No model calls.
    Choose json with optional public field names and types, labels with 2 to 20
    public labels, order_release for the explicit stock and QA worksheet, or off.
    For mode numeric, set numeric to a public recipe with task, left, right and input_format.
    Use compare with yes/no labels or difference for a dedicated two-integer json endpoint.
    Use worksheet for generated prompts, including extract. These and order_release need
    evaluation rights for both inputs and outputs. Unrecognized inputs are skipped.
    A flag never assigns a grade. Never supply a prompt or secrets.
    Show the endpoint, rule, coverage, missed errors and false alarms before approval.
    """
    route = f"inference/endpoints/{args.model}/monitor"
    current = await op.request(f"{route}?limit=1")
    saved = checks.AnswerCheckReport.model_validate(current["answer_checks"])
    if (
        saved.endpoint != args.model
        or current["endpoint"] != args.model
        or saved.endpoint_digest != current["endpoint_digest"]
    ):
        raise Problem("Check the endpoint in Studio.")
    spec = checks.AnswerCheckChange(
        endpoint_digest=saved.endpoint_digest, revision=saved.settings.revision, rule=args.rule
    )
    plan = checks.AnswerCheckPreview.model_validate(
        await op.request(
            f"{route}/preview?limit={args.limit}", spec.model_dump(mode="json", exclude_none=True)
        )
    )
    result = plan.report
    if (
        result.endpoint != args.model
        or result.endpoint_digest != saved.endpoint_digest
        or result.settings.revision != spec.revision
        or result.settings.rule != args.rule
        or result.results.current.requests > args.limit
    ):
        raise Problem("The answer check preview changed.")
    pending = {"model": args.model, "spec": spec, "approval_digest": plan.approval_digest}
    return {
        **plan.model_dump(mode="json"),
        "previous_rule": saved.settings.rule.model_dump(mode="json"),
        "preview_id": op.remember("answer_checks", pending),
    }


async def save(op, args):
    """Replace one workspace endpoint's check after explicit approval of the exact preview.
    This saves configuration only. It never changes model traffic, permissions or grades.
    """
    pending = op.review("answer_checks", args.preview_id)
    if not args.approved or args.approval_digest != pending["approval_digest"]:
        raise Problem("Approve the exact answer check preview.")
    op.pending.pop(args.preview_id)
    spec = pending["spec"]
    change = checks.AnswerCheckSave(
        **spec.model_dump(), approved=True, approval_digest=args.approval_digest
    )
    path = f"inference/endpoints/{pending['model']}/monitor/checks"
    saved = checks.AnswerCheckSettings.model_validate(
        await op.request(path, change.model_dump(mode="json", exclude_none=True))
    )
    if saved.rule != spec.rule or saved.revision != spec.revision + 1:
        raise Problem("Confirm the current rule with monitor_inference before retrying.")
    return {
        "model": pending["model"],
        "settings": saved.model_dump(mode="json"),
        "model_requests": 0,
    }
