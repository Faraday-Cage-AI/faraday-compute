"""Preview-gated improvement of a saved draft on the selected operator host."""

from typing import Literal
from uuid import UUID

from pydantic import Field, StrictBool

from ..improvement.contracts import Plan, Request, RunStatus, Start
from ..improvement.report import report
from ..learning_models import Contract, Digest
from ..models import Slug, TrainingMethod
from .operator import Problem


class Draft(Contract):
    draft_id: UUID
    draft_digest: Digest
    name: Slug
    method: TrainingMethod
    source_id: Digest
    evidence_kind: Literal["synthetic", "customer"]
    base_model_sha256: Digest
    step_limit: int = Field(ge=1, le=10000)
    trial_limit: int = Field(ge=2, le=12)
    latest_run_id: Digest | None
    aws_preset: Request | None = None


class Catalog(Contract):
    items: list[Draft] = Field(max_length=200)
    truncated: StrictBool


class Approval(Contract):
    review_id: UUID
    approved_run_id: Digest
    approved_hold_cents: int | None = Field(default=None, strict=True, gt=0)
    approved: StrictBool


class Status(Contract):
    run_id: Digest


async def improvement_drafts(op, args):
    """List saved drafts matching operator improvement profiles, with revisions and limits."""
    catalog = Catalog.model_validate(await op.request("improvements"))
    return {**args.select(catalog.model_dump(mode="json")["items"]), "truncated": catalog.truncated}


async def preview_improvement(op, args: Request):
    """Preview LoRA trials without starting compute. Show the exact plan, AWS hold and limits.
    Use aws_preset when listed. Show required_count if present. All required
    cases must pass separately at confirmation. Final test cases stay reserved.
    Optional order_balance="v1" adds Stock minus Reserved minus Order to structured
    order inputs for supervised exact match trials and subsequent inference.
    Show order_grades as the QA grades covered by training. Others require human review.
    """
    data = args.model_dump(mode="json")
    plan = Plan.model_validate(await op.request("improvements/preview", data))
    if plan.model_dump(include=set(Request.model_fields)) != args.model_dump():
        raise Problem("Draft or limits changed. Check the workspace.")
    review = op.remember("improve", (args, plan))
    return {"plan": plan.model_dump(mode="json"), "review_id": review}


async def start_improvement(op, args):
    """Start the exact approved preview. AWS starts incur charges and require approval
    of approved_hold_cents matching plan.aws.hold_cents. No deployment.
    If status_issue is set, use improvement_status for this run. Never submit a replacement.
    """
    request, plan = op.review("improve", args.review_id)
    if op.max_hold is None or not args.approved or args.approved_run_id != plan.run_id:
        raise Problem("Enable starts and approve this exact improvement preview.")
    if args.approved_hold_cents != (plan.aws.hold_cents if plan.aws else None):
        raise Problem("Approve the exact hold shown in the preview.")
    if plan.aws and plan.aws.hold_cents > op.max_hold * 100:
        raise Problem("AWS hold exceeds the configured per-action limit.")
    op.pending.pop(args.review_id)
    body = Start(
        request=request, approved_run_id=plan.run_id, approved_hold_cents=args.approved_hold_cents
    )
    result = RunStatus.model_validate(
        await op.request("improvements", body.model_dump(mode="json"))
    )
    if result.plan != plan:
        raise Problem("Unexpected improvement plan. Check Studio.")
    return report(result)


async def improvement_status(op, args):
    """Read scores, RL evidence, regressions, confirmation, required checks and accuracy gaps.
    With status_issue="aws_access_required", the displayed phase is the last known phase.
    Restore AWS access on the operator host and recheck this run. Never start another job.
    """
    run = RunStatus.model_validate(await op.request(f"improvements/{args.run_id}"))
    if run.plan.run_id != args.run_id:
        raise Problem("Unexpected improvement run.")
    return report(run)
