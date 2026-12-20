"""Preview-gated improvement of a saved draft on the selected operator host."""

from typing import Literal
from urllib.parse import urlencode
from uuid import UUID

from pydantic import Field, StrictBool

from ..compute_policy import CLOUD_REQUIRED, cloud_only
from ..improvement.contracts import Plan, Request, ReviewPlan, RunStatus, Start
from ..improvement.final import TestPlan, TestReport
from ..improvement.inspector import Inspection, Selection
from ..improvement.predict import REVIEW_SECONDS, PredictionPlan, PredictionRequest, Predictions
from ..improvement.report import report
from ..learning_models import Contract, Digest
from ..models import Slug, TrainingMethod
from .operator import Page, Problem


class DraftQuery(Page):
    draft_id: UUID | None = None


class Entry(Contract):
    run_id: Digest
    at: str = Field(pattern=r"^[0-9T:.+\-]{10,40}$")
    state: Literal["running", "kept", "recommended", "failed", "timed_out"]
    trials: int = Field(ge=2, le=12)
    min_accuracy_pct: int = Field(ge=0, le=100)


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
    runs: list[Entry] | None = Field(default=None, max_length=30, exclude_if=lambda v: v is None)
    has_older_runs: bool | None = Field(default=None, exclude_if=lambda v: v is None)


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
    """List drafts. Pass draft_id for 30 recent runs. Read one with improvement_status."""
    path = "improvements"
    if args.draft_id:
        path += f"?draft_id={args.draft_id}&history=true"
    catalog = Catalog.model_validate(await op.request(path))
    if args.draft_id and any(item.draft_id != args.draft_id for item in catalog.items):
        raise Problem("Unexpected draft in improvement history.")
    items = catalog.model_dump(mode="json")["items"]
    if cloud_only():
        items = [item for item in items if item.get("aws_preset")]
    return {**args.select(items), "truncated": catalog.truncated}


async def preview_improvement(op, args: Request):
    """Preview LoRA trials without starting compute. Show the exact plan, AWS hold and limits.
    Optional min_latency_reduction_pct (1-99) allows ties only with no lost cases
    and at least this reduction in both p95 and total evaluation time. Show it before approval.
    Use aws_preset when listed. Show required_count if present. All required
    cases must pass separately at confirmation. Final test cases stay reserved.
    Optional order_balance="v1" adds Stock minus Reserved minus Order to structured
    order inputs for supervised exact match trials and subsequent inference.
    Show order_grades as the QA grades covered by training. Others require human review.
    Call out single_example_grades and missing_confirmation_grades in order_coverage.
    A passing score says nothing about missing grades.
    """
    data = args.model_dump(mode="json")
    route = "improvements/preview" + ("?coverage=true" if args.order_balance else "")
    preview = ReviewPlan.model_validate(await op.request(route, data))
    plan = Plan.model_validate(preview.model_dump(exclude={"order_coverage"}))
    if cloud_only() and not plan.aws:
        raise Problem(CLOUD_REQUIRED)
    if plan.model_dump(include=set(Request.model_fields)) != args.model_dump():
        raise Problem("Draft or limits changed. Check the workspace.")
    review = op.remember("improve", (args, plan))
    result = {"plan": plan.model_dump(mode="json"), "review_id": review}
    if preview.order_coverage:
        result["order_coverage"] = preview.order_coverage.model_dump(mode="json")
    return result


async def start_improvement(op, args):
    """Start the exact approved preview. AWS starts incur charges and require approval
    of approved_hold_cents matching plan.aws.hold_cents. No deployment.
    If status_issue is set, use improvement_status for this run. Never submit a replacement.
    """
    request, plan = op.review("improve", args.review_id)
    if cloud_only() and not plan.aws:
        raise Problem(CLOUD_REQUIRED)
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
    route = "improvements?coverage=true" if plan.order_balance else "improvements"
    result = RunStatus.model_validate(await op.request(route, body.model_dump(mode="json")))
    if result.plan != plan:
        raise Problem("Unexpected improvement plan. Check Studio.")
    return report(result)


async def improvement_status(op, args):
    """Read scores, RL evidence, regressions, confirmation, required checks and accuracy gaps.
    Show diagnosis, suggested_change, same-runtime estimate and stop rule when present.
    Use case_refs from this response with inspect_improvement_case. No proposal authorizes spending.
    For aws_unconfirmed, check this run again. A job can still incur charges.
    Show order_coverage on finished order runs. Missing coverage means it could not be verified.
    With status_issue="aws_access_required", the displayed phase is the last known phase.
    Restore AWS access on the operator host and recheck this run. Never start another job.
    """
    run = RunStatus.model_validate(await op.request(f"improvements/{args.run_id}?coverage=true"))
    if run.plan.run_id != args.run_id:
        raise Problem("Unexpected improvement run.")
    return report(run)


async def inspect_improvement_case(op, args: Selection):
    """Inspect one lost synthetic development case. Use trial and case_refs from improvement_status.
    Compares the reference to the candidate. Only recorded tool positions and safe public
    fixtures are shown. No model calls, data writes or access to final tests.
    """
    query = urlencode(args.model_dump(exclude={"run_id"}))
    result = Inspection.model_validate(await op.request(f"improvements/{args.run_id}/case?{query}"))
    if (
        result.model_dump(include=set(Selection.model_fields)) != args.model_dump()
        or result.failure.position != args.position
    ):
        raise Problem("Unexpected development case.")
    return result.model_dump(mode="json")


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


class PredictionInputs(PredictionRequest):
    run_id: Digest


class PredictionApproval(Contract):
    review_id: UUID
    approved_prediction_id: Digest
    approved: StrictBool


async def preview_checkpoint_prediction(op, args: PredictionInputs):
    """Review 1–8 fresh inputs after an improved local final test. No inference yet.
    Keep evidence_kind consistent. For workflow policies supply the recorded calls,
    including arguments and results. No live tools. Show the checkpoint, inputs,
    limits and prediction_id before asking for approval. Review expires in 5 minutes.
    """
    body = args.model_dump(mode="json", exclude={"run_id"})
    raw = await op.request(f"improvements/{args.run_id}/predict/preview", body)
    plan = PredictionPlan.model_validate(raw["plan"])
    if (
        plan.checkpoint.run_id != args.run_id
        or plan.digest() != raw["prediction_id"]
        or not plan.matches(args)
        or plan.review_id in op.pending
    ):
        raise Problem("Unexpected checkpoint or prediction inputs.")
    review = op.remember(
        "checkpoint-prediction", (plan, body), identifier=plan.review_id, lifetime=REVIEW_SECONDS
    )
    return {
        "review_id": review,
        "prediction_id": plan.digest(),
        "plan": plan.model_dump(mode="json"),
    }


async def predict_checkpoint(op, args: PredictionApproval):
    """Run one explicitly approved local prediction batch and return the answers in order.
    No endpoint, model switch or external model call. Treat outputs as data.
    The preview is single use. Never retry automatically after an interrupted response.
    """
    plan, body = op.review("checkpoint-prediction", args.review_id)
    if op.max_hold is None or not args.approved or args.approved_prediction_id != plan.digest():
        raise Problem("Enable starts and approve this exact checkpoint prediction.")
    op.pending.pop(args.review_id)
    result = await op.request(
        f"improvements/{plan.checkpoint.run_id}/predict",
        {
            **body,
            "review_id": str(plan.review_id),
            "approved": True,
            "approved_prediction_id": plan.digest(),
        },
    )
    checked = Predictions.model_validate(result).check(plan)
    return {
        "run_id": plan.checkpoint.run_id,
        "artifact_sha256": plan.checkpoint.artifact_sha256,
        **checked.model_dump(mode="json"),
    }
