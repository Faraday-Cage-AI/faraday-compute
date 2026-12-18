"""Preview-gated improvement of a saved draft on the selected operator host."""

from typing import Literal
from uuid import UUID

from pydantic import Field, StrictBool

from ..improvement.contracts import Plan, Request, Run, Start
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


class Catalog(Contract):
    items: list[Draft] = Field(max_length=200)
    truncated: StrictBool


class Approval(Contract):
    review_id: UUID
    approved_run_id: Digest
    approved: StrictBool


class Status(Contract):
    run_id: Digest


async def improvement_drafts(op, args):
    """List saved drafts matching local improvement profiles, with revisions and limits."""
    catalog = Catalog.model_validate(await op.request("improvements"))
    return {**args.select(catalog.model_dump(mode="json")["items"]), "truncated": catalog.truncated}


async def preview_improvement(op, args: Request):
    """Preview automatic local LoRA trials on a saved draft. Show the exact plan and limits.
    Only development cases are scored. Uses the operator host, never provisions compute.
    """
    data = args.model_dump(mode="json")
    plan = Plan.model_validate(await op.request("improvements/preview", data))
    if plan.model_dump(include=set(Request.model_fields)) != args.model_dump():
        raise Problem("Draft or limits changed. Check the workspace.")
    review = op.remember("improve", (args, plan))
    return {"plan": plan.model_dump(mode="json"), "review_id": review}


async def start_improvement(op, args):
    """After explicit approval of this preview, train locally within its trial and time limits.
    The result is a candidate for review. No deployment or paid provider call.
    """
    request, plan = op.review("improve", args.review_id)
    if op.max_hold is None or not args.approved or args.approved_run_id != plan.run_id:
        raise Problem("Enable starts and approve this exact local improvement preview.")
    op.pending.pop(args.review_id)
    body = Start(request=request, approved_run_id=plan.run_id)
    result = Run.model_validate(await op.request("improvements", body.model_dump(mode="json")))
    if result.plan != plan:
        raise Problem("Unexpected improvement plan. Check Studio.")
    return report(result)


async def improvement_status(op, args):
    """Read trial scores, RL evidence, regressions, confirmation and any accuracy shortfall."""
    run = Run.model_validate(await op.request(f"improvements/{args.run_id}"))
    if run.plan.run_id != args.run_id:
        raise Problem("Unexpected improvement run.")
    return report(run)
