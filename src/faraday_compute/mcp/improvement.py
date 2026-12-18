"""Preview-gated improvement of a saved draft on the selected operator host."""

from typing import Literal
from uuid import UUID

from pydantic import Field, StrictBool

from ..improvement.contracts import Plan, Request, RunStatus, Start
from ..improvement.final import TestPlan, TestReport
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


class FinalApproval(Contract):
    review_id: UUID
    approved_test_id: Digest
    approved: StrictBool


async def preview_final_test(op, args: Status):
    """Review the one-time local test of a recommended policy against its base model.
    Show the source, checkpoint, case count and limits. After approval the test
    set is spent, even on failure. No AWS jobs, live tools or deployment.
    """
    raw = await op.request(f"improvements/{args.run_id}/final-test/preview", {})
    plan = TestPlan.model_validate(raw["plan"])
    if plan.run_id != args.run_id or raw["test_id"] != plan.digest():
        raise Problem("Unexpected final test preview.")
    review = op.remember("final-test", plan)
    return {"plan": plan.model_dump(mode="json"), "test_id": plan.digest(), "review_id": review}


async def start_final_test(op, args: FinalApproval):
    """Use this test set once after explicit approval of the exact preview.
    Use final_test_status with the original run_id to resume. No automatic release.
    """
    plan = op.review("final-test", args.review_id)
    if op.max_hold is None or not args.approved or args.approved_test_id != plan.digest():
        raise Problem("Enable starts and approve this exact final test.")
    op.pending.pop(args.review_id)
    result = TestReport.model_validate(
        await op.request(
            f"improvements/{plan.run_id}/final-test", {"approved_test_id": plan.digest()}
        )
    )
    if result.plan != plan:
        raise Problem("Unexpected final test. Check Studio.")
    return result.model_dump(mode="json")


async def final_test_status(op, args: Status):
    """Read paired final scores, p50, p95 and regressions for this improvement run.
    A null test means no admission for this run. If test_used, previous_test is for another run.
    A completed report does not authorize deployment.
    """
    data = await op.request(f"improvements/{args.run_id}/final-test")
    if data["test"] is None:
        if data.get("test_used") is True:
            previous = data.get("previous_test")
            if previous is None:
                return {"test": None, "test_used": True}
            prior = TestReport.model_validate(previous)
            if prior.plan.run_id == args.run_id:
                raise Problem("Unexpected previous test.")
            return {"test": None, "test_used": True, "previous_test": prior.model_dump(mode="json")}
        return {"test": None}
    report = TestReport.model_validate(data["test"])
    if report.plan.run_id != args.run_id:
        raise Problem("Unexpected final test.")
    return {"test": report.model_dump(mode="json")}
