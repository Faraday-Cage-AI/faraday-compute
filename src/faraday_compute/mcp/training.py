"""Prepare the compact Studio recipe. Admit only the exact expanded operator request."""

import re
from typing import ClassVar
from uuid import UUID, uuid4

from pydantic import Field, StrictBool

from ..compute_policy import CLOUD_REQUIRED, cloud_only
from ..evaluator import valid_failure_counts
from ..learning_models import Contract, Digest
from ..managed_models import ManagedRunCreate, ManagedRunOptions
from ..source_data import encode, sha
from ..trace_redaction import redact
from .operator import OperatorConflict, Problem, dollars, fields, money


class Compute(Contract):
    profile_sha256: Digest
    device: str = Field(pattern=r"^[a-z][a-z0-9-]{0,30}$")
    gpu_count: int = Field(strict=True, ge=0)
    serve_saved: StrictBool
    workflow_training: StrictBool


class Training(ManagedRunOptions):
    id: ClassVar[None] = None  # The bridge assigns a fresh idempotency key for each quote.
    instance_type: str | None = Field(
        default=None, description="Choose only from instance_choices. Omit for automatic placement."
    )


class Run(Contract):
    run_id: UUID


async def training_catalog(op, args):
    """Discover managed methods, compatible base/reward models, GPU choices, rates and limits."""
    catalog = await op.request("managed-runs/catalog")
    if cloud_only():
        # Older operators may still advertise a local GPU or omit placement.
        if catalog.get("execution") != "aws-sagemaker":
            return {"available": False, "reason": CLOUD_REQUIRED, "models": []}
        catalog = {**catalog, "local_lora": False, "local_dataset_lora": False}
    rate = fields(
        catalog.get("compute_rate", {}),
        "instance_types hourly_usd run_overhead_usd cleanup_seconds scope gpu_rates",
    )
    instances = rate.get("instance_types", [])
    # The operator owns placement validation. MCP only accepts advertised opaque IDs.
    if (
        not isinstance(instances, list)
        or any(
            not isinstance(x, str) or not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9_.-]{0,95}", x)
            for x in instances
        )
        or "auto" in instances
        or len(set(instances)) != len(instances)
    ):
        raise Problem("Unexpected managed instance catalog. Check Studio.")
    return {
        **fields(
            catalog,
            "available reason profile execution project synthetic_only customer_sft_only "
            "customer_uploads training_options reward_models time_limits compute_allowance "
            "compute_holds inference_allowance short_answers auto_recipe session_defaults "
            "idle_limit_seconds "
            "save_after_evaluation local_lora local_dataset_lora",
        ),
        "models": [fields(m, "name sha256 kind methods repository") for m in catalog["models"]],
        "compute_rate": rate,
        "instance_choices": ["auto", *instances],
        **(
            {"compute": Compute.model_validate(catalog["compute"]).model_dump()}
            if "compute" in catalog
            else {}
        ),
    }


async def prepare(op, options):
    catalog = await training_catalog(op, None)
    if catalog["available"] is not True:
        raise Problem("Managed compute unavailable in this workspace. Check training_catalog.")
    pin = options.get("instance_type")
    if pin and pin not in catalog["instance_choices"]:
        raise Problem("Choose an advertised instance type from training_catalog or omit it.")
    try:
        preview = await op.request("managed-runs/prepare", options)
    except OperatorConflict as exc:
        # A conflict can also mean capacity or permissions. Only report the catalog fact.
        allowance = catalog.get("compute_allowance")
        if not isinstance(allowance, dict) or allowance.get("available_usd") is None:
            raise
        available = dollars(money(allowance["available_usd"]))
        raise OperatorConflict(
            f"{exc} Available compute allowance at preview: USD {available}. "
            "No reservation was made. Refresh training_catalog before requesting another quote."
        ) from exc
    if "profile_sha256" in preview and preview["profile_sha256"] != catalog.get("compute", {}).get(
        "profile_sha256"
    ):
        raise Problem("Compute settings changed. Check training_catalog and request a new quote.")
    request = preview["request"]
    # Operators predating instance selection omit this field entirely.
    run = ManagedRunCreate.model_validate(
        {k: v for k, v in request.items() if k != "instance_type"}
    )
    selected = next((m for m in catalog["models"] if m["name"] == run.model), None)
    if (
        not selected
        or preview["reserved"] is not False
        or str(run.id) != options["id"]
        or run.source.id != options["dataset"]
        or run.name != options["name"]
        or run.model != options.get("model", run.model)
        or options["method"] not in {"auto", run.recipe.method}
        or request.get("instance_type") != pin
        or money(preview["compute_hold_usd"]) != run.max_training_usd + run.max_serving_usd
    ):
        raise Problem("Operator returned a different run or allowance. Request a new quote.")
    total = money(preview["compute_hold_usd"]) + money(preview["inference_hold_usd"])
    contract = {
        "workspace": op.workspace,
        "compute_target": op.target,
        "tenant": op.tenant,
        **fields(catalog, "profile project execution compute_rate compute"),
        "base_model": selected,
        **preview,
    }
    return {
        **contract,
        "run_id": options["id"],
        "approval_digest": sha(encode(contract)),
        "total_hold_usd": dollars(total),
    }


async def quote_training(op, args):
    """Preview a managed LoRA job and holds. Use dataset ID, or environment ID for *_env.
    No reservation. Review the expanded request, placement, serving and both holds.
    """
    options = args.model_dump(mode="json", exclude_unset=True, exclude_none=True)
    if options.get("instance_type") == "auto":
        options.pop("instance_type")
    if "instance_type" in options and not options["instance_type"]:
        raise Problem("Omit instance_type for automatic placement.")
    if redact(options.get("feedback_ref", ""))[1]:
        raise Problem("Remove credentials from the feedback reference.")
    run_id = uuid4()
    options["id"] = str(run_id)
    quote = await prepare(op, options)
    if (review := quote.get("raw_order_review")) and review.get("min_score") is None:
        raise Problem("The workspace needs an approved raw order minimum score. No GPU reserved.")
    op.remember("training", {**quote, "options": options}, run_id)
    return {
        **fields(
            quote,
            "profile project execution compute_rate compute base_model adapter recommendation "
            "training_file idle_seconds serving_weights save_after_evaluation counts data_origin "
            "raw_order_review "
            "reserved run_id approval_digest compute_hold_usd inference_hold_usd total_hold_usd",
        ),
        "request": {k: v for k, v in quote["request"].items() if k != "feedback_ref"},
    }


def summary(run):
    return {
        **fields(run, "id phase created_at updated_at stop_requested serving_from"),
        **fields(run["request"], "name model source instance_type"),
        "method": run["request"]["recipe"]["method"],
    }


def evaluation_fields(report, *, timings=False):
    keys = "metric total passed errors score min_score gate_passed"
    result = fields(report, keys + (" latency_ms tokens" if timings else ""))
    if isinstance(report.get("raw_orders"), dict):
        result["raw_orders"] = fields(
            report["raw_orders"], "total checked false_release missed_ship invalid min_score"
        )
    if valid_failure_counts(report):
        result["failure_counts"] = report["failure_counts"]
    return result


def status(run):
    progress = run["progress"]
    return {
        **summary(run),
        **fields(run, "compute compute_estimates idle_seconds"),
        **fields(
            progress,
            "artifact lease_expires_at provider_status endpoint_startup_ms training_metrics reason",
        ),
        "endpoint": fields(progress.get("endpoint", {}), "model max_concurrency"),
        "evaluation": evaluation_fields(progress.get("evaluation") or {}, timings=True),
    }


async def start_training(op, args):
    """May spend money. Require human approval of the exact quote and combined USD hold first."""
    quote = op.approve("training", args)
    fresh = await prepare(op, quote["options"])
    if fresh["approval_digest"] != args.approval_digest:
        raise Problem("Quote changed. Review a new quote before approving.")
    result = await op.request(
        "managed-runs",
        quote["request"],
        profile_sha256=quote.get("compute", {}).get("profile_sha256"),
    )
    if UUID(result["id"]) != args.run_id:
        raise Problem("Training receipt mismatch.")
    return status(result)


async def training_status(op, args):
    """Read the phase, stop reason, observed compute, evaluation gate and serving endpoint."""
    run = await op.request(f"managed-runs/{args.run_id}")
    if UUID(run["id"]) != args.run_id:
        raise Problem("Unexpected training run. Check the workspace and run ID.")
    return status(run)


async def stop_training(op, args):
    """Request a managed job stop. This can interrupt training or disable a serving endpoint.
    Require explicit approval of this run ID and workspace. Poll training_status for cleanup.
    """
    args.check(op)
    return status(await op.request(f"managed-runs/{args.run_id}/stop", {}))
