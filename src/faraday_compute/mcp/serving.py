"""Saved model inventory and one-shot, warm-first serving quotes."""

import re
from decimal import Decimal
from typing import Literal
from urllib.parse import urlencode
from uuid import UUID, uuid4

from pydantic import Field, StrictBool, TypeAdapter

from ..checkpoint_comparison import (
    MAX_CANDIDATES,
    BaseCheck,
    Comparison,
    ComparisonTable,
    MatchedReview,
)
from ..checkpoint_plan import CheckpointPlan, MatchedCheckPlan
from ..compute_policy import CLOUD_REQUIRED, cloud_only
from ..customer_compute import CustomerCompute
from ..development_samples import MAX_PROMPTS, MAX_ROUNDS, MAX_TOKENS, Plan
from ..learning_models import Contract, Digest
from ..managed_compute_budget import (
    MIN_STAGE_SECONDS,
    evaluation_budget,
    session_pricing,
    stage_amounts,
)
from ..managed_models import EvaluateSavedModel, ServeSavedModel
from ..managed_request_fit import serving_fit
from ..matched_evaluation import MatchPlan
from ..model_inventory import CheckpointMetadata, ModelFilters, matches_dataset, training_limits
from ..source_data import encode, sha
from ..store import Conflict
from ..training_metrics import MetricsSnapshot
from .operator import OperatorConflict, Problem, dollars, fields, host_limit, money
from .training import (
    Run,
    evaluation_fields,
    require_profile,
    review_blocks,
    status,
    training_catalog,
)

SESSION = (
    "session_id session_phase model available state expires_at idle_seconds idle_expires_at "
    "instance hourly_usd startup_ms requests_remaining budget_requests_remaining "
    "funded_requests funding_limit "
    "request_hold_usd max_output_tokens max_concurrency max_batch_size in_flight "
    "ready_at l4_only evaluation_only"
)


class Inventory(ModelFilters):
    lora_rank: int | None = Field(None, strict=True, ge=1, le=128)
    query: str = Field("", max_length=120)
    before: int | None = Field(None, strict=True, ge=1, le=2**63 - 1)
    limit: int = Field(20, strict=True, ge=1, le=50)


class Compare(Contract):
    baseline: UUID
    candidate: UUID
    plan_checks: StrictBool = Field(
        False,
        description="Estimate AWS checks. Add matched for a shared two-model test.",
    )
    matched: StrictBool = Field(
        False, description="Check private tests with shared limits for exactly two checkpoints."
    )
    additional_candidates: list[UUID] | None = Field(
        None, min_length=1, max_length=MAX_CANDIDATES - 1
    )
    latest: StrictBool = Field(
        default_factory=bool,
        description=(
            "True for latest graded rechecks, false for originals. Omit for automatic "
            "first-score recovery on a pair. Tables default to originals."
        ),
    )


class Base(Run):
    latest: StrictBool = False


class Recheck(Run):
    target: Literal["base", "checkpoint"]
    match_with: UUID | None = Field(
        None,
        description="For a matched test, the other checkpoint ID. Only this side is quoted.",
        exclude_if=lambda value: value is None,
    )
    expected_profile_sha256: Digest | None = Field(
        None, description="Check the reviewed compute profile from Studio."
    )
    serving_seconds: int = Field(900, ge=1, le=86400, strict=True)


class Serving(Run):
    serving_seconds: int = Field(900, ge=1, le=86400, strict=True)
    serving_requests: int = Field(1, ge=1, le=9999, strict=True)
    idle_seconds: int = Field(0, ge=0, le=86400, strict=True)
    ready_at: int | None = Field(None, ge=1, le=4102444800, strict=True)
    l4_only: StrictBool = False
    inspect_only: StrictBool = Field(
        False, description="Preview without creating a start approval."
    )
    expected_artifact_sha256: Digest | None = Field(
        None, description="Check the exact saved weights from Studio."
    )
    expected_profile_sha256: Digest | None = Field(
        None, description="Check the compute profile from Studio."
    )

    def session_options(self):
        # These client checks never become API parameters or a paid run recipe.
        return self.model_dump(
            exclude={
                "run_id",
                "inspect_only",
                "expected_artifact_sha256",
                "expected_profile_sha256",
            },
            exclude_none=True,
        )


def _recheck_score(info):
    score = info.get("recheck_score")
    if (
        not isinstance(score, dict)
        or info["access"].get("allowed") is not True
        or info.get("phase") != "failed"
        or info.get("evaluation") is not None
        or info.get("serving_from")
        or info.get("kind") != "causal-lm"
        or not re.fullmatch("[0-9a-f]{32}", str(score.get("run_id")))
        or score["run_id"] != info.get("evaluation_run_id")
        or score["run_id"] == info["id"]
        or not isinstance(score.get("gate_passed"), bool)
        or any(type(score.get(k)) is not int for k in ("passed", "total", "max_tokens"))
        or not 0 <= score["passed"] <= score["total"] <= 1000
        or score["total"] == 0
        or not 1 <= score["max_tokens"] <= 8192
    ):
        return {}
    return {"recheck_score": fields(score, "run_id passed total gate_passed max_tokens")}


def model_info(info):
    metadata = None
    if info["access"].get("allowed") is True and "metadata" in info:
        metadata = CheckpointMetadata.model_validate(info["metadata"]).model_dump()
    return {
        **({"metadata": metadata} if metadata else {}),
        **fields(
            info,
            "id name created_at updated_at phase base_model base_sha256 method kind "
            "artifact_sha256 model_sha256 original_startup_ms serving_session "
            "serving_from weights_from files_verified_now",
        ),
        "access": fields(info["access"], "allowed state"),
        **(
            {
                "storage": fields(
                    info["storage"], "project archive_bytes usd_per_gib_month estimated_monthly_usd"
                )
            }
            if info["access"].get("allowed") is True and info.get("storage")
            else {}
        ),
        "source": fields(info["source"], "id kind name evidence_kind"),
        "training": {
            **fields(info["training"], "steps training_loss learning_kind"),
            **(training_limits(info["training"]) if metadata else {}),
        },
        "evaluation": evaluation_fields(info.get("evaluation") or {}),
        **(
            {
                "first_evaluation": fields(
                    info["first_evaluation"], "test_sha256 metric min_score held_out max_samples"
                )
            }
            if info["access"].get("allowed") is True and info.get("first_evaluation")
            else {}
        ),
        **(fields(info, "evaluation_run_id") if info["access"].get("allowed") is True else {}),
        **_recheck_score(info),
        "serving": fields(info["serving"], SESSION),
    }


async def list_models(op, args):
    """Find saved weights by run, name, dataset or digest. Combine exact filters across pages.
    Use dataset_id for checkpoints trained directly on one dataset version. Keep its full ID.
    Use project, lora_rank, evidence_kind and starting_point for approved checkpoints.
    owner=mine requires personal Studio sign-in. Shared API submissions use owner=operator.
    Keep the same filters with before=next_cursor. A passed evaluation does not imply current
    access or a live session. Storage covers recorded serving archives only. No GPU start.
    """
    options = args.model_dump(exclude_none=True)
    if not args.query:
        options.pop("query")
    result = await op.request("trained-models?" + urlencode(options))
    wanted = args.model_dump(include=set(ModelFilters.model_fields), exclude_none=True)
    if result.get("filters", {}) != wanted or result.get("query", "") != args.query:
        raise Problem("The compute target did not confirm these filters. Refresh the operator.")
    items = [model_info(m) for m in result["items"]]
    for item in items:
        if args.dataset_id and not matches_dataset(item, args.dataset_id):
            raise Problem("Checkpoint dataset changed. Refresh the model list.")
        for key in wanted.keys() & CheckpointMetadata.model_fields.keys():
            if item.get("metadata", {}).get(key) != wanted[key]:
                raise Problem("Checkpoint metadata changed. Refresh the model list.")
    return {
        "items": items,
        "integrity_errors": len(result["errors"]),
        **fields(result, "next_cursor checked_at query filters"),
    }


async def model_status(op, args):
    """Check a saved model's evaluation, eligibility, active session, idle limit and batch size.
    For first_evaluation, quote_recheck with target=checkpoint. When evaluation_run_id
    is present, read training_status with that ID for the independent result.
    """
    result = await op.request(f"trained-models/{args.run_id}")
    if UUID(result["id"]) != args.run_id:
        raise Problem("Model ID mismatch. Check the workspace.")
    return model_info(result)


def _check_accounts(op, *observations):
    for side in observations:
        if side.customer_compute and side.customer_compute.workspace != op.workspace:
            raise Problem("The evaluation belongs to another workspace.")


async def compare_models(op, args):
    """Compare saved training runs without new compute. For a pair, omit latest to
    recover missing first scores when no existing grade would be replaced. Check the
    returned latest and evaluation_run_id. Use latest=false for the original runs or
    latest=true for all graded rechecks, including runs with an existing grade.
    Add 1–8 additional_candidates for a table. Each row compares to the same baseline.
    Only report changes when difference is present. Timed costs are estimates.
    Compare list_models method, metadata.lora_rank, training.steps and training.max_length
    to identify how each checkpoint was trained. Use compare_base to measure tuning gains.
    For different_settings, compare each side's settings before proposing paid reruns.
    For two text checkpoints, use matched=true alone to get the shared test and progress.
    For retry with refresh_reason, explain why the prior score cannot be reused.
    Wait for active checks. Call quote_recheck with match_with set to the other ID
    for each ready or retry side. Show any shared max_input_tokens limit,
    remaining_checks and remaining_hold_usd.
    Each check needs its own approval. Use matched=true again to compare the graded pair.
    On managed AWS, combine matched=true and plan_checks=true to see the shared
    synthetic test, remaining_checks, and standard and optional shorter limits.
    Show the per-check hold_usd and host_limit, combined remaining_hold_usd and
    budget shortfall_usd. Shorter checks may time out. Quote each missing side
    with match_with, the selected seconds and expected_profile_sha256 before approval.
    With plan_checks=true alone, inspect latest reusable grades and maximum holds on the same
    synthetic AWS test. Each needs_check requires a fresh quote_recheck with target=checkpoint,
    its serving_seconds and expected_profile_sha256, without match_with, and separate approval.
    A plan cannot launch or rank models. Its settings_sha256 includes worker and batching.
    Recorded cost per correct requires a reconciled evaluation without serving traffic.
    The with_startup estimate adds measured startup once. Missing costs are unknown.
    """
    if args.plan_checks:
        ids = [args.baseline, args.candidate, *(args.additional_candidates or [])]
        if len(ids) != len(set(ids)):
            raise Problem("Choose distinct checkpoints when planning checks.")
        if args.matched and (len(ids) != 2 or args.latest):
            raise Problem("Choose exactly two different models and omit latest for a matched test.")
        catalog = await training_catalog(op, None)
        pin = catalog.get("compute", {}).get("profile_sha256")
        if (
            not pin
            or catalog.get("customer_compute")
            or catalog.get("execution") != "aws-sagemaker"
        ):
            raise Problem("Select a managed AWS pool in Studio before pricing evaluations.")
        query = urlencode({"candidate": ids[1:], "include_execution": "true"}, doseq=True)
        if args.matched:
            query += "&matched=true"
        try:
            response = await op.request(
                f"managed-runs/{args.baseline}/recheck-plan?{query}", profile_sha256=pin
            )
        except OperatorConflict as exc:
            if args.matched:
                raise Problem(
                    "Could not price this pair. Check progress with compare_models, "
                    "matched=true and no plan_checks. Wait for active evaluations to finish. "
                    "Check the workspace and AWS profile before reviewing costs again."
                ) from exc
            if len(ids) == 2:
                raise Problem(
                    "Could not price independent checks. If the limits differ or scores were "
                    "recovered, use compare_models with matched=true and plan_checks=true "
                    "for a shared test. Otherwise check access, active runs and the AWS profile."
                ) from exc
            raise
        if args.matched:
            pair = MatchedCheckPlan.model_validate(response)
            if (
                pair.profile_sha256 != pin
                or pair.baseline.run_id != args.baseline.hex
                or pair.candidate.run_id != args.candidate.hex
                or (
                    pair.comparison
                    and (
                        pair.comparison.baseline.customer_compute
                        or pair.comparison.candidate.customer_compute
                    )
                )
            ):
                raise Problem("Matched plan mismatch. Check the pair and compute profile.")
            result = pair.model_dump(mode="json")
            for option in ("standard", "shorter"):
                if limit := result[option]:
                    limit["host_limit"] = host_limit(op.max_hold, limit["hold_usd"])
            return result
        plan = CheckpointPlan.model_validate(response)
        if plan.profile_sha256 != pin or [c.run_id for c in plan.checks] != [i.hex for i in ids]:
            raise Problem("Checkpoint plan mismatch. Check the workspace and compute profile.")
        if not plan.settings_sha256:
            raise Problem(
                "Update the Studio operator to verify worker settings before pricing checks."
            )
        return plan.model_dump(mode="json")
    if args.matched:
        if args.latest or args.additional_candidates or args.baseline == args.candidate:
            raise Problem("Choose exactly two different models and omit latest for a matched test.")
        review = MatchedReview.model_validate(
            await op.request(
                f"trained-models/{args.baseline}/compare/{args.candidate}/matched?include_execution=true"
            )
        )
        if (
            review.baseline.run_id != args.baseline.hex
            or review.candidate.run_id != args.candidate.hex
        ):
            raise Problem("The matched test does not belong to this pair.")
        if c := review.comparison:
            _check_accounts(op, c.baseline, c.candidate)
        return review.model_dump(mode="json")
    if args.additional_candidates:
        candidates = [args.candidate, *args.additional_candidates]
        if len({args.baseline, *candidates}) != len(candidates) + 1:
            raise Problem("Choose distinct saved models.")
        query = urlencode({"candidate": candidates, "latest": str(args.latest).lower()}, doseq=True)
        table = ComparisonTable.model_validate(
            await op.request(
                f"trained-models/{args.baseline}/comparisons?{query}&include_compute=true&include_charges=true&include_settings=true"
            )
        )
        if (
            table.baseline.run_id != args.baseline.hex
            or table.latest != args.latest
            or [row.candidate.run_id for row in table.rows] != [c.hex for c in candidates]
        ):
            raise Problem("Saved model comparison mismatch. Check the workspace.")
        _check_accounts(op, table.baseline, *(row.candidate for row in table.rows))
        return table.model_dump(mode="json")
    if args.baseline == args.candidate:
        raise Problem("Choose two different saved models.")
    original = await _read_pair(op, args, args.latest)
    sides = original.baseline, original.candidate
    # The server selects "latest" for both sides together. Never replace an
    # existing grade to fill a gap on the other side, even after a failed gate.
    if (
        "latest" not in args.model_fields_set
        and any(s.has_recheck for s in sides)
        and all(not s.has_recheck or s.scores is None for s in sides)
    ):
        recovered = await _read_pair(op, args, True)
        for before, after in zip(sides, (recovered.baseline, recovered.candidate), strict=True):
            if (
                before.model_sha256 != after.model_sha256
                or before.has_recheck != after.has_recheck
                or before.settings != after.settings
                or (before.test_sha256 is not None and before.test_sha256 != after.test_sha256)
                or (
                    after.has_recheck
                    and not (after.receipt_verified and after.scores and after.test_sha256)
                )
            ):
                raise Problem("Could not verify the recovered scores. Reopen both saved runs.")
        return recovered.model_dump(mode="json")
    return original.model_dump(mode="json")


async def _read_pair(op, args, latest):
    response = Comparison.model_validate(
        await op.request(
            f"trained-models/{args.baseline}/compare/{args.candidate}?latest={str(latest).lower()}"
            "&include_compute=true&include_charges=true&include_settings=true"
        )
    )
    if (
        response.baseline.run_id != args.baseline.hex
        or response.candidate.run_id != args.candidate.hex
        or response.latest != latest
    ):
        raise Problem("Saved model comparison mismatch. Check the workspace.")
    _check_accounts(op, response.baseline, response.candidate)
    return response


async def compare_base(op, args):
    """Read the latest untuned base check against this saved model without spending.
    Use latest for the newest graded checkpoint recheck. A missing comparison needs a
    separately approved evaluation. Never claim improvement without a difference.
    Timed estimates exclude startup unless marked with_startup. Recorded cost per correct
    uses the serving charge of an evaluation without inference traffic. Holds are not spend.
    """
    reply = BaseCheck.model_validate(
        await op.request(
            f"trained-models/{args.run_id}/compare/base?latest={str(args.latest).lower()}"
            "&include_compute=true&include_charges=true&include_settings=true"
        )
    )
    if reply.run_id != args.run_id.hex or reply.latest != args.latest:
        raise Problem("The base comparison belongs to another model or evaluation.")
    if reply.comparison:
        _check_accounts(op, reply.comparison.baseline, reply.comparison.candidate)
    return reply.model_dump(mode="json")


def _destination(op, quote, *, warm=False):
    if "customer_compute" not in quote:
        if quote.get("execution", "aws-sagemaker") != "aws-sagemaker":
            raise Problem("The quote is missing its customer destination.")
        return {}
    owner = CustomerCompute.model_validate(quote["customer_compute"])
    expected = "aws-sagemaker" if owner.provider == "aws" else "kubernetes"
    if (
        owner.workspace != op.workspace
        or quote.get("execution", "aws-sagemaker") != expected
        or (expected == "kubernetes" and quote.get("target") == "base")
    ):
        raise Problem("This quote belongs to another destination.")
    if expected == "kubernetes" and not warm and cloud_only():
        raise Problem(CLOUD_REQUIRED)
    return {"customer_compute": owner.model_dump()}


async def _session_terms(op, quote, catalog=None):
    """Recompute estimates and the hold from the same reviewed pool before approval."""
    if catalog is None and (
        "session_pricing" in quote or "gpu_rates" in quote or "profile_sha256" in quote
    ):
        catalog = await training_catalog(op, None)
    if catalog is None:
        return {}
    require_profile(catalog, quote.get("profile_sha256"))
    if catalog.get("customer_compute") != quote.get("customer_compute"):
        raise Problem("Compute settings changed. Reopen the saved model in Studio.")
    rate = catalog["compute_rate"]
    prices = rate.get("gpu_rates")
    if prices != quote.get("gpu_rates"):
        raise Problem("GPU prices changed. Check training_catalog and request a new quote.")
    if prices is None and "session_pricing" not in quote:
        return {}  # Unpriced AWS or a legacy cluster.
    instances = rate.get("instance_types", [])
    if catalog["execution"] == "kubernetes":
        invalid_pool = bool(
            instances or prices is not None or quote.get("instance_type") or quote.get("l4_only")
        )
    else:
        invalid_pool = catalog["execution"] != "aws-sagemaker" or not instances or not prices
    hourly = money(rate["hourly_usd"])
    overhead = money(rate["run_overhead_usd"])
    cleanup = rate["cleanup_seconds"]
    if (
        type(cleanup) is not int
        or cleanup < 0
        or cleanup != quote.get("cleanup_seconds")
        or hourly != money(quote["hourly_usd"])
        or invalid_pool
    ):
        raise Problem("The serving prices do not match the selected compute profile.")
    if prices:
        for stage in ("serving", "training"):
            if set(prices[stage]) != set(instances) or any(
                not 0 < money(price) <= hourly for price in prices[stage].values()
            ):
                raise Problem("GPU rates do not match the approved instances.")
    seconds = quote["serving_seconds"]
    ceiling = stage_amounts(
        0, seconds, rate=hourly, overhead=overhead, cleanup=cleanup, serving_only=True
    )["serving"]
    try:
        pricing = session_pricing(
            seconds=seconds,
            cleanup=cleanup,
            overhead=overhead,
            hourly=hourly,
            instances=instances,
            prices=prices["serving"] if prices else None,
            selected=quote.get("instance_type"),
            l4_only=quote.get("l4_only", False),
        )
    except Conflict:
        raise Problem("Check the selected GPU in Studio.") from None
    if money(quote["max_serving_usd"]) != ceiling or (
        "session_pricing" in quote and pricing != quote["session_pricing"]
    ):
        raise Problem("The serving estimate changed. Review a new quote.")
    return {"session_pricing": pricing}


async def _recheck_plan(op, args):
    if args.match_with and (args.target != "checkpoint" or args.match_with == args.run_id):
        raise Problem("Choose a different checkpoint to match.")
    params = urlencode(args.model_dump(exclude={"run_id", "expected_profile_sha256"}))
    pin = args.expected_profile_sha256
    quote = await op.request(
        f"managed-runs/{args.run_id}/recheck?{params}&include_blocked=true",
        **({"profile_sha256": pin} if pin else {}),
    )
    if pin and quote.get("profile_sha256") != pin:
        raise Problem("Refresh the compute profile in Studio before evaluating.")
    if (
        UUID(quote["run_id"]) != args.run_id
        or quote.get("action") not in {None, "blocked"}
        or ("evaluation_budget" in quote and quote.get("action") != "blocked")
        or quote["target"] != args.target
        or quote["serving_requests"] != 0
        or quote["serving_seconds"] != args.serving_seconds
    ):
        raise Problem("The quote does not match the evaluation request.")
    digest = TypeAdapter(Digest)
    hold = money(quote["max_serving_usd"])
    if hold <= 0:
        raise Problem("No compute hold was provided for this evaluation.")
    blocked = quote.get("action") == "blocked"
    review_blocks(quote, blocked)
    checks = quote.get("launch_blockers", [])
    if blocked and (
        not checks
        or quote.get("reserved") is not False
        or "quote_sha256" in quote
        or quote.get("inference_hold_usd") != "0.000000"
        or quote.get("total_hold_usd") != dollars(hold)
        or any(
            b["reason"] != "active_runs"
            and (b["reason"] == "requests" or money(b["required_usd"]) != hold)
            for b in checks
        )
    ):
        raise Problem("Inconsistent evaluation limits. Review the saved model again.")
    limit = host_limit(op.max_hold, dollars(hold))
    restricted = blocked or limit["status"] != "within_limit"
    minimum = quote.get("evaluation_floor_seconds")
    catalog = None
    if restricted and minimum is not None and limit["status"] != "starts_disabled":
        if type(minimum) is not int or minimum < MIN_STAGE_SECONDS:
            raise Problem("Invalid evaluation timing. Review the saved model again.")
        catalog = await training_catalog(op, None)
    plan = {
        "action": "blocked" if blocked else "evaluate_only",
        **_destination(op, quote),
        **await _session_terms(op, quote, catalog),
        **fields(quote, "profile_sha256 launch_blocked launch_blockers"),
        "training_run_id": str(args.run_id),
        **{
            k: digest.validate_python(quote[k])
            for k in (
                "base_sha256",
                "checkpoint_sha256",
                "artifact_sha256",
                "test_sha256",
            )
        },
        **fields(
            quote,
            "target serving_seconds serving_requests metric max_samples "
            "cleanup_seconds instance_type hourly_usd gpu_rates",
        ),
        "total_hold_usd": dollars(hold),
    }
    if "source_profile_sha256" in quote:
        original = digest.validate_python(quote["source_profile_sha256"])
        current = digest.validate_python(quote.get("profile_sha256"))
        if (
            original == current
            or args.target != "checkpoint"
            or "customer_compute" in quote
            or quote.get("first_evaluation")
        ):
            raise Problem("Review the AWS profile for this private checkpoint evaluation.")
        plan["source_profile_sha256"] = original
        if minimum is not None:
            if type(minimum) is not int or minimum < MIN_STAGE_SECONDS:
                raise Problem("Check the previous evaluation time in Studio.")
            plan["evaluation_floor_seconds"] = minimum
    if args.match_with:
        spec = MatchPlan.model_validate(quote.get("matched_test"))
        count = quote.get("remaining_checks")
        if "max_input_tokens" in quote:
            tokens = quote["max_input_tokens"]
            if type(tokens) is not int or not max(16, spec.settings.max_tokens) <= tokens <= 32768:
                raise Problem("Review the shared evaluation input limit in Studio.")
            plan["max_input_tokens"] = tokens
        if (
            set(spec.models) != {args.run_id.hex, args.match_with.hex}
            or spec.models[args.run_id.hex] != plan["checkpoint_sha256"]
            or spec.test_sha256 != plan["test_sha256"]
            or spec.settings.metric != quote["metric"]
            or spec.settings.max_samples != quote["max_samples"]
            or type(count) is not int
            or count not in (1, 2)
            or type(quote.get("pair_fits_budget")) is not bool
            or quote.get("remaining_hold_usd") != dollars(count * hold)
            or quote.get("first_evaluation")
        ):
            raise Problem("The quote does not match the reviewed pair.")
        plan.update(
            matched_test=spec.model_dump(mode="json"),
            remaining_checks=count,
            remaining_hold_usd=quote["remaining_hold_usd"],
            pair_fits_budget=quote["pair_fits_budget"],
        )
    elif "matched_test" in quote:
        raise Problem("Unexpected matched test in the estimate.")
    if not restricted:
        plan["quote_sha256"] = digest.validate_python(quote["quote_sha256"])
        return plan
    if catalog:
        # A server-side suggestion may exceed the local per-action cap.
        rate = catalog["compute_rate"]
        terms = dict(
            rate=money(rate["hourly_usd"]),
            overhead=money(rate["run_overhead_usd"]),
            cleanup=rate["cleanup_seconds"],
        )
        if (
            type(terms["cleanup"]) is not int
            or terms["cleanup"] < 0
            or terms["cleanup"] != quote["cleanup_seconds"]
            or terms["rate"] != money(quote["hourly_usd"])
            or stage_amounts(0, args.serving_seconds, serving_only=True, **terms)["serving"] != hold
        ):
            raise Problem("The evaluation price changed. Review a new quote.")
        if fit := evaluation_budget(
            args.serving_seconds, checks, minimum=minimum, host_cap=op.max_hold, **terms
        ):
            plan["evaluation_budget"] = fit
    next_action = "recheck_capacity" if blocked else "review_host_limit"
    if any(b["reason"] != "active_runs" for b in checks):
        plan["studio_path"] = op.budget_path
    elif (
        not blocked
        and op.max_hold is None
        and args.target == "checkpoint"
        and quote.get("first_evaluation") is True
        and "customer_compute" not in quote
        and getattr(op, "tenant", None)
        and getattr(op, "target", None) == "default"
    ):
        # Bind the destination and every quoted term. Never put a start token in the URL.
        identifier = args.run_id.hex
        version = digest.validate_python(quote["quote_sha256"])
        fingerprint = sha(encode([op.tenant, op.workspace, identifier, version]))
        plan["studio_path"] = (
            op.studio_path("models")
            + f"#review=checkpoint.{identifier}.{args.serving_seconds}.{fingerprint}"
        )
        next_action = "review_in_studio"
    return {
        **plan,
        "inspect_only": True,
        "reserved": False,
        "host_limit": limit,
        "next_action": next_action,
        "run_id": None,
    }


async def quote_recheck(op, args):
    """Quote one private, automatic-stop evaluation of a checkpoint or its original base.
    No training, inference traffic, reservation or new compute. Show the exact hold.
    session_pricing shows full-window estimates before credits. The first GPU can be unavailable.
    Inspect-only plans cannot start. If evaluation_budget offers serving_seconds, show the
    shorter deadline and timeout risk. Call quote_recheck again before seeking approval.
    For review_in_studio, open studio_path on this operator to review the first evaluation.
    For matched tests show the common settings and remaining_hold_usd for outstanding
    checks at this duration. Only this checkpoint is quoted. Never approve both at once.
    """
    plan = await _recheck_plan(op, args)
    return plan if plan.get("inspect_only") else _preview(op, "recheck", args, plan)


async def start_recheck(op, args):
    """May spend money. Require approval of the exact quote_recheck and total USD hold.
    Check training_status with this run ID, then compare_base with the training run ID.
    """
    options = op.approve("recheck", args)["args"]
    current = await _recheck_plan(op, options)
    if current.get("inspect_only"):
        raise Problem("The evaluation is now blocked. Review a new quote.")
    proof = sha(
        encode([op.workspace, op.tenant, op.target, {**current, "run_id": str(args.run_id)}])
    )
    if proof != args.approval_digest:
        raise Problem("The evaluation changed. Review a new quote.")
    body = EvaluateSavedModel(
        id=args.run_id,
        target=options.target,
        match_with=options.match_with,
        quote_sha256=current["quote_sha256"],
        serving_seconds=options.serving_seconds,
        max_serving_usd=Decimal(current["total_hold_usd"]),
    )
    result = await op.request(
        f"managed-runs/{options.run_id}/recheck", body.model_dump(mode="json")
    )
    if (
        UUID(result["id"]) != args.run_id
        or UUID(result["serving_from"]) != options.run_id
        or result.get("evaluation_only") != options.target
        or (
            options.match_with
            and result["request"].get("evaluation") != current["matched_test"]["settings"]
        )
        or result["request"]["serving_requests"]
    ):
        raise Problem("Evaluation response mismatch. Inspect the run before starting another.")
    return status(result)


class MetricsRequest(Run):
    include_samples: StrictBool = False


class SampleResult(Contract):
    tokens: int = Field(strict=True, ge=1, le=MAX_TOKENS)
    at_limit: StrictBool
    matched: StrictBool


class SampleRound(Contract):
    step: int = Field(strict=True, ge=1, le=9999)
    answers: list[SampleResult] = Field(min_length=1, max_length=MAX_PROMPTS)


class SampleHistory(Run):
    state: Literal[
        "pending", "unavailable", "running", "interrupted", "context_limit", "complete", "expired"
    ]
    plan: Plan
    rounds: list[SampleRound] = Field(max_length=MAX_ROUNDS)


async def training_metrics(op, args):
    """Read optimizer metrics. With include_samples, compare intermediate answers by
    prompt position without sending text. Development scores never qualify a model."""

    data = await op.request(f"managed-runs/{args.run_id}/metrics")
    if UUID(data["run_id"]) != args.run_id:
        raise Problem("Unexpected metrics for this run.")
    result = fields(data, "run_id run_revision phase state")
    if data.get("snapshot") is not None:
        snapshot = MetricsSnapshot.model_validate(data["snapshot"])
        result["snapshot"] = snapshot.model_dump(mode="json", exclude={"binding"})
    if args.include_samples:
        history = SampleHistory.model_validate(
            await op.request(f"managed-runs/{args.run_id}/samples")
        )
        if (
            history.run_id != args.run_id
            or [r.step for r in history.rounds] != history.plan.steps[: len(history.rounds)]
            or any(
                len(r.answers) != history.plan.prompts
                or any(a.tokens > history.plan.max_new_tokens for a in r.answers)
                for r in history.rounds
            )
            or (history.state == "complete") != (len(history.rounds) == len(history.plan.steps))
        ):
            raise Problem("Unexpected development samples for this run.")
        result["development_samples"] = history.model_dump(mode="json", exclude={"run_id"})
    return result


async def serving_plan(op, args):
    options = args.session_options()
    params = urlencode({**options, "prefer_warm": "true", "include_blocked": "true"})
    path = f"managed-runs/{args.run_id}/serve?{params}"
    pin = args.expected_profile_sha256
    catalog = None
    if pin is not None:
        catalog = await training_catalog(op, None)
        require_profile(catalog, pin)
        if catalog.get("available") is not True or not catalog["compute"]["serve_saved"]:
            raise Problem("Saved inference is off. Check the compute profile in Studio.")
        quote = await op.request(path, profile_sha256=pin)
        if "profile_sha256" not in quote:
            raise Problem("Update the Studio operator to verify the compute profile for inference.")
        if quote.get("profile_sha256") != pin or quote.get("customer_compute") != catalog.get(
            "customer_compute"
        ):
            raise Problem("Compute settings changed. Reopen the saved model in Studio.")
    else:
        quote = await op.request(path)
    if (
        args.expected_artifact_sha256
        and quote.get("artifact_sha256") != args.expected_artifact_sha256
    ):
        raise Problem("Saved weights changed. Reopen the model in Studio.")
    if UUID(quote["run_id"]) != args.run_id:
        raise Problem("Serving quote refers to a different model.")
    action = quote["action"]
    review_blocks(quote, action == "blocked")
    source = {
        "training_run_id": str(args.run_id),
        "action": action,
        "artifact_sha256": TypeAdapter(Digest).validate_python(quote["artifact_sha256"]),
    }
    warm = action in {"wait", "reuse", "inspect"}
    source.update(_destination(op, quote, warm=warm))
    if "profile_sha256" in quote:
        source["profile_sha256"] = TypeAdapter(Digest).validate_python(quote["profile_sha256"])
    elif "customer_compute" in quote:
        raise Problem("The serving estimate is missing its compute profile. Check Studio.")
    if warm:
        state = quote["serving"]
        if (
            quote.get("additional_compute_hold_usd", "0") != "0"
            or "quote_sha256" in quote
            or state.get("evaluation_only")
            or (
                (pin or action == "inspect")
                and (
                    "additional_compute_hold_usd" not in quote
                    or not re.fullmatch(r"[0-9a-f]{32}", state.get("session_id") or "")
                    or state.get("available") is not (action == "reuse")
                    or (
                        action == "inspect"
                        and (
                            state.get("session_phase") != "serving"
                            or state.get("state") in {None, "", "serving"}
                        )
                    )
                    or (
                        action == "wait"
                        and state.get("session_phase")
                        not in {"queued", "staging", "candidate", "evaluating"}
                    )
                )
            )
        ):
            raise Problem("Recheck the existing GPU session in Studio.")
        # An existing session keeps its own limits. Do not mint another launch token.
        return {
            **source,
            "serving": fields(state, SESSION),
            "additional_compute_hold_usd": "0.000000",
            "run_id": None,
        }
    if action not in {"start", "blocked"} or any(
        quote.get(k, 0) != v for k, v in options.items() if k != "idle_seconds" or v != 0
    ):
        raise Problem("Review changed serving limits in Studio.")
    per_request = money(quote["inference_reserve_per_request_usd"])
    inference = per_request * args.serving_requests
    compute = money(quote["max_serving_usd"])
    if per_request <= 0:
        raise Problem("Missing serving request allowance.")
    plan = {
        **source,
        **await _session_terms(op, quote, catalog),
        **fields(
            quote,
            "serving_seconds serving_requests idle_seconds ready_at "
            "prewarm_at l4_only max_concurrency max_output_tokens instance_type hourly_usd "
            "original_startup_ms cleanup_seconds inference_reserve_per_request_usd "
            "gpu_rates",
        ),
        "compute_hold_usd": dollars(compute),
        "inference_hold_usd": dollars(inference),
        "total_hold_usd": dollars(compute + inference),
    }
    if action == "blocked":
        checks = quote.get("launch_blockers")
        required = {"compute": compute, "requests": inference}
        if (
            not checks
            or quote.get("reserved") is not False
            or "quote_sha256" in quote
            or quote.get("inference_hold_usd") != plan["inference_hold_usd"]
            or quote.get("total_hold_usd") != plan["total_hold_usd"]
            or any(
                Decimal(check["required_usd"]) != required.get(check["reason"], compute + inference)
                for check in checks
                if check["reason"] != "active_runs"
            )
        ):
            raise Problem("Unexpected serving limits. Check the model again.")
        return {**plan, **fields(quote, "launch_blocked launch_blockers reserved")}
    return {**plan, "quote_sha256": TypeAdapter(Digest).validate_python(quote["quote_sha256"])}


async def quote_serving(op, args):
    """Prefer reuse of a warm model. Use the original training run ID. Only start needs approval.
    No compute is reserved. Review the idle limit, optional ready_at (Unix seconds), and holds.
    session_pricing shows eligible rates in placement order for a full session, including
    cleanup and overhead before credits. These estimates do not replace the approved hold.
    Blocked plans have no approval digest. Review launch_blockers and host_limit.
    An inspect session can still incur charges. Show its state and session ID.
    Keep both expected_* values from Studio. inspect_only never creates an approval.
    If request_fit is present, confirm the smaller count and call quote_serving again.
    """
    plan = await serving_plan(op, args)
    if args.inspect_only:
        plan.update(inspect_only=True, reserved=False)
    if plan["action"] == "inspect":
        return {
            **plan,
            "inspect_only": True,
            "reserved": False,
            "next_action": "review_session",
            "review_session": {
                "tool": "training_status",
                "arguments": {"run_id": plan["serving"]["session_id"]},
                "guidance": "Compute charges can continue while requests are blocked. "
                "Check this session before deciding whether to stop it.",
            },
        }
    if plan["action"] in {"wait", "reuse"}:
        return plan
    limit = host_limit(op.max_hold, plan["total_hold_usd"])
    if plan["action"] == "start" and limit["status"] == "within_limit":
        if args.inspect_only:
            plan.pop("quote_sha256")
            return {**plan, "host_limit": limit, "next_action": "review_estimate", "run_id": None}
        return _preview(op, "serving", args, plan)
    # Neither an operator refusal nor a host refusal is an approvable start.
    plan.pop("quote_sha256", None)
    checks = plan.get("launch_blockers", [])
    if any(check["reason"] != "active_runs" for check in checks):
        plan["studio_path"] = op.budget_path
    if limit["status"] != "starts_disabled":
        fit = serving_fit(
            args.serving_requests,
            money(plan["inference_hold_usd"]),
            money(plan["compute_hold_usd"]),
            checks,
            host_cap=op.max_hold,
        )
        if fit:
            plan["request_fit"] = fit
    return {
        **plan,
        "host_limit": limit,
        "inspect_only": True,
        "next_action": "recheck_capacity" if checks else "review_host_limit",
        "run_id": None,
    }


def _preview(op, kind, args, plan):
    limit = host_limit(op.max_hold, plan["total_hold_usd"])
    if limit["status"] != "within_limit":
        return {
            **plan,
            "host_limit": limit,
            "inspect_only": True,
            "next_action": "review_host_limit",
            "run_id": None,
        }
    identifier = uuid4()
    plan["run_id"] = str(identifier)
    plan["approval_digest"] = sha(encode([op.workspace, op.tenant, op.target, plan]))
    op.remember(kind, {"args": args, **plan}, identifier)
    return {**plan, "host_limit": limit}


async def start_serving(op, args):
    """May start a paid session. Approve the exact quote_serving preview. Poll training_status."""
    entry = op.approve("serving", args)
    options = entry["args"]
    current = await serving_plan(op, options)
    if (
        current["action"] != "start"
        or sha(
            encode([op.workspace, op.tenant, op.target, {**current, "run_id": str(args.run_id)}])
        )
        != args.approval_digest
    ):
        raise Problem("Serving terms or availability changed. Request a new quote.")
    body = ServeSavedModel(
        id=args.run_id,
        quote_sha256=current["quote_sha256"],
        max_serving_usd=Decimal(current["compute_hold_usd"]),
        **options.session_options(),
    )
    result = await op.request(
        f"managed-runs/{options.run_id}/serve", body.model_dump(mode="json", exclude_none=True)
    )
    if UUID(result["id"]) != args.run_id:
        raise Problem("Serving session ID mismatch.")
    return status(result)
