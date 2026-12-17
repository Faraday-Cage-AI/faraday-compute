"""Inspect Studio aggregates and queue one operator-prepared, fixed-cost-limit AWS sweep."""

from decimal import ROUND_CEILING, Decimal
from uuid import UUID

from pydantic import Field

from ..efficiency import distill
from ..efficiency.study import ClassifierLayers, Variant
from ..learning_models import Contract, Digest, Name
from ..source_data import encode, sha
from .operator import Page, Problem, dollars, fields

ROUTE = "operator/inference-study"
RUN = "id model source started state failed_bits billable_seconds job_usd distill classifier_layers"
STUDENT = (
    "bits sha256 bytes fields categories teacher_s teacher_usd "
    "teacher_examples fit_s cpu_s count correct false_ship"
)
PASS = (
    "device compute bits mode width repeat load_s weight_bytes hourly_usd count correct "
    "classifier_layers total_layers label_count "
    "calibrated fit_s fit_examples fit_usd worst_task_accuracy false_ship truncated "
    "seconds p50_ms p95_ms processed_tokens generated_tokens "
    "decode_steps finished_steps reused_tokens padding_tokens warm_usd "
    "usd_per_1000 usd_per_1000_correct usd_per_million_tokens"
)
OFFER = "job model instance seconds reserved_cents state result_id"


class Results(Page):
    run_id: UUID | None = None


class Job(Contract):
    job: Name


class Prepared(Job):
    plan: Digest
    model: Name
    instance: str = Field(pattern=r"^ml\.g(?:5|6|6e)\.(?:2|4)?xlarge$")
    seconds: int = Field(strict=True, ge=1, le=900)
    reserved_cents: int = Field(strict=True, gt=0)


async def current(op, run_id=None):
    if op.workspace != "home":
        raise Problem("Inference studies require the home operator.")
    return await op.request(ROUTE if run_id is None else f"{ROUTE}?run_id={run_id}")


async def inference_study(op, args):
    """List synthetic Studio runs and prepared AWS jobs. Pass a Studio run_id to page through
    aggregate measurements. Warm costs exclude idle time. Job cost covers the entire sweep.
    """
    info = await current(op, args.run_id)
    if not info["available"]:
        return {"available": False}
    result = fields(
        info,
        "available study count max_tokens models backend can_run can_calibrate "
        "category_calibration learn_cutoffs single_token can_classify task_count "
        "can_distill student_capacity",
    )
    if args.run_id is None:
        result["offers"] = [fields(x, OFFER) for x in info["offers"]]
        rows = [{**fields(r, RUN), "passes": len(r["rows"])} for r in info["runs"]]
    else:
        selected = [r for r in info["runs"] if r["id"] == str(args.run_id)]
        if len(selected) != 1 or selected[0]["study"] != info["study"]:
            raise Problem("Run not found in the current study. Refresh inference_study.")
        result["run"] = fields(selected[0], RUN)
        if selected[0].get("cpu_control"):
            result["cpu_control"] = fields(
                selected[0]["cpu_control"], "count correct seconds false_ship worst_task_accuracy"
            )
        if selected[0].get("students"):
            result["students"] = [fields(s, STUDENT) for s in selected[0]["students"]]
        rows = [fields(row, PASS) for row in selected[0]["rows"]]
    return {**result, **args.select(rows)}


async def predict_distilled_batch(op, args: distill.Trial):
    """Score 1 to 32 synthetic records on a completed CPU student, in order.
    Use inference_study with a local run_id for the precision, digest and fields.
    No GPU, paid requests, external writes or business actions.
    """
    if op.workspace != "home":
        raise Problem("Select the home operator for this study.")
    result = distill.Prediction.model_validate(
        await op.request(ROUTE + "/predict-student", args.model_dump(mode="json"))
    )
    if (result.run_id, result.bits, result.sha256, len(result.predictions)) != (
        args.run_id,
        args.bits,
        args.sha256,
        len(args.rows),
    ):
        raise Problem("Unexpected CPU model or prediction count.")
    return result.model_dump(mode="json")


async def preview(op, job):
    info = await current(op)
    if info["available"] is not True or info["can_run"] is not True:
        raise Problem("Check the operator's study and your permission to run it.")
    matches = [x for x in info["offers"] if x["job"] == job]
    if len(matches) != 1 or matches[0]["state"] != "ready":
        raise Problem("Select one ready job from inference_study.")
    offer = Prepared.model_validate(
        fields(matches[0], "job model instance seconds reserved_cents plan")
    )
    if offer.model not in info["models"]:
        raise Problem("Model unavailable. Refresh inference_study.")
    return {
        "tenant": op.tenant,
        "workspace": op.workspace,
        "compute_target": op.target,
        **fields(info, "study count max_tokens"),
        **offer.model_dump(),
        "total_hold_usd": dollars(Decimal(offer.reserved_cents) / 100),
    }


async def quote_inference_study(op, args):
    """Preview one ready SageMaker benchmark from inference_study. No reservation or GPU start.
    Show the fixed job, model, instance, time limit and existing reservation before approval.
    """
    plan = await preview(op, args.job)
    quote = {**plan, "approval_digest": sha(encode(plan))}
    return {**quote, "run_id": op.remember("inference_study", quote)}


async def start_inference_study(op, args):
    """Queue the exact quoted AWS job once after explicit approval. Check inference_study by
    job name before retrying. Use the completed job’s result_id to read its passes.
    """
    quote = op.approve("inference_study", args)
    fresh = await preview(op, quote["job"])
    if sha(encode(fresh)) != args.approval_digest:
        raise Problem("Prepared job changed. Review a new quote.")
    result = await op.request(
        ROUTE + "/sagemaker",
        {
            "job": quote["job"],
            "plan": quote["plan"],
            "approved": True,
        },
    )
    if result.get("job") != quote["job"] or result.get("state") != "queued":
        raise Problem("Unexpected queue acknowledgement.")
    return fields(result, "job state")


class LocalClassifier(Contract):
    model: Name
    variant: Variant
    classifier_layers: ClassifierLayers
    repeats: int = Field(default=1, ge=1, le=5, strict=True)


async def classifier_plan(op, args):
    info = await current(op)
    if (
        info.get("available") is not True
        or info.get("can_run") is not True
        or info.get("can_classify") is not True
        or args.model not in info["models"]
    ):
        raise Problem("Select an installed one-token study and model in the home operator.")
    # No provider reservation. Apply both MCP caps to the maximum configured
    # device cost for one worker deadline, even when the device is already paid for.
    rate = info["hourly_usd"]
    upper = (Decimal(str(rate or 0)) / 2).quantize(Decimal("0.000001"), rounding=ROUND_CEILING)
    return {
        "tenant": op.tenant,
        "workspace": op.workspace,
        "compute_target": op.target,
        **fields(info, "study backend count task_count hourly_usd"),
        "parameters": args.model_dump(mode="json"),
        "passes": 2 * args.repeats,
        "deadline_s": 1800,
        "total_hold_usd": dollars(upper),
        "provider_allocation": False,
    }


async def quote_local_classifier(op, args):
    """Preview a paired two-label benchmark on the operator's existing GPU. Show depth, model,
    precision and maximum modeled device cost before approval. An unset rate gives a zero hold
    and unknown operating cost. No cloud instance is created.
    """
    plan = await classifier_plan(op, args)
    quote = {**plan, "approval_digest": sha(encode(plan))}
    return {**quote, "run_id": op.remember("local_classifier", quote)}


async def start_local_classifier(op, args):
    """Run the approved local classifier preview once. Poll inference_study with the same run_id
    to check the calibrated and uncalibrated passes. No model is deployed.
    """
    quote = op.approve("local_classifier", args)
    params = LocalClassifier.model_validate(quote["parameters"])
    fresh = await classifier_plan(op, params)
    if sha(encode(fresh)) != args.approval_digest:
        raise Problem("The installed study changed. Review a new preview.")
    key = str(args.run_id)
    result = await op.request(
        ROUTE,
        {
            "id": key,
            "study": fresh["study"],
            "model": params.model,
            "variants": [params.variant.model_dump(mode="json")],
            "repeats": params.repeats,
            "calibrate": True,
            "approved": True,
            "classifier_layers": params.classifier_layers,
        },
    )
    if result.get("id") != key:
        raise Problem("Unexpected study submission acknowledgement.")
    return {"run_id": key, "state": "submitted"}
