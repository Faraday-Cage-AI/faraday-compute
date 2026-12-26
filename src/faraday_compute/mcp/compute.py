"""Named, host-approved destinations in one workspace. No routing based on user data."""

import asyncio
import os
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path

import httpx
from pydantic import Field, StrictBool

from ..connectors import strict_json
from ..customer_compute import destination_checks
from ..inference_budget import USD
from ..learning_models import Digest, Name
from ..local_lora.recipe import RECIPE
from ..managed_quotas import GPUQuotas
from ..models import Slug, StrictModel
from . import training
from .checkpoint_io import Store
from .checkpoint_s3 import S3Store
from .operator import Operator, Problem, dollars, fields, money


class Target(StrictModel):
    url: str
    token_file: Path
    max_hold_usd: USD | None = None


class Connections(StrictModel):
    tenant: Slug
    targets: dict[Name, Target] = Field(max_length=7)
    checkpoint_stores: dict[Name, Store | S3Store] = Field(default_factory=dict, max_length=16)


def load_targets(primary):
    """Configure once, before the stdio session. The existing connection stays the default."""
    filename = os.getenv("FARADAY_MCP_TARGETS_FILE")
    if filename is None:
        return
    try:
        path = Path(filename)
        if not path.is_absolute():
            raise ValueError
        with path.open(encoding="utf-8") as stream:
            raw = stream.read(65537)
        if len(raw) > 65536:
            raise ValueError
        config = Connections.model_validate(strict_json(raw))
        if primary.workspace != "home" and config.tenant != primary.workspace:
            raise ValueError
        if (not config.targets and not config.checkpoint_stores) or "default" in config.targets:
            raise ValueError
        primary.tenant = config.tenant
        origins = {primary.http.base_url}
        for name, spec in config.targets.items():
            if not spec.token_file.is_absolute():
                raise ValueError
            with spec.token_file.open(encoding="utf-8") as stream:
                token = stream.read(4097)
            if len(token) > 4096:
                raise ValueError
            limit = None
            if primary.max_hold is not None and spec.max_hold_usd is not None:
                limit = min(primary.max_hold, spec.max_hold_usd)
            op = Operator(spec.url, token.strip(), primary.workspace, limit)
            if op.http.base_url in origins:
                raise ValueError
            origins.add(op.http.base_url)
            op.tenant = config.tenant
            op.target = name
            op.targets = primary.targets
            primary.targets[name] = op
        for name, store in config.checkpoint_stores.items():
            if store.source not in primary.targets:
                raise ValueError
            primary.targets[store.source].checkpoint_stores[name] = store
    except (OSError, ValueError, RecursionError, httpx.InvalidURL):
        raise SystemExit(
            "Check FARADAY_MCP_TARGETS_FILE, tenant, target names, origins and token files."
        ) from None


def select(op, arguments):
    # No mutable current target. Parallel tool calls cannot change one another's routes.
    name = arguments.pop("compute_target", "default" if len(op.targets) == 1 else None)
    if not isinstance(name, str) or name not in op.targets:
        raise Problem("Choose compute_target from list_compute_targets. No fallback was attempted.")
    return op.targets[name]


def schema(op, name, model):
    result = model.model_json_schema()
    if name != "list_compute_targets":
        result["properties"]["compute_target"] = {
            "type": "string",
            "enum": list(op.targets),
            "description": "Use the same approved target for data, quotes, starts and receipts.",
        }
        if len(op.targets) > 1:
            result.setdefault("required", []).append("compute_target")
    return result


def _compute_next_step(catalog):
    """Review only holds on this profile. Other workspace holds may be unrelated."""
    holds = catalog.get("compute_holds")
    if isinstance(holds, dict):
        finished = holds.get("finished")
        if (
            catalog.get("execution") == "aws-sagemaker"
            and isinstance(finished, dict)
            and type(finished.get("run_count")) is int
            and finished["run_count"] > 0
            and training.compute_amount(finished.get("total_usd"))
        ):
            return "review_finished_holds"
        if training.compute_amount(holds.get("active_usd")):
            return "recheck_after_run"
    return "contact_operator"


def customer_preflight(catalog, cap):
    """Report managed GPU blockers before an upload. No quote or authority to launch."""
    compute = catalog.get("compute") or {}
    allowance = catalog.get("compute_allowance") or {}
    inference = catalog.get("inference_allowance") or {}
    if not all(isinstance(row, dict) for row in (compute, allowance, inference)):
        raise ValueError("Invalid capacity record")
    active = allowance.get("active_runs")
    limit = allowance.get("max_active_runs")
    available = training.compute_amount(allowance.get("available_usd"))
    blocked = []
    if catalog.get("customer_setup_only"):
        blocked.append("customer_setup_only")
    elif catalog.get("available") is not True:
        blocked.append("managed_worker_unavailable")
    if (
        catalog.get("execution") not in {"aws-sagemaker", "kubernetes"}
        or catalog.get("synthetic_only") is not False
        or catalog.get("customer_uploads") is not True
    ):
        blocked.append("customer_data_unavailable")
    if (
        compute.get("device") != "gpu"
        or type(compute.get("gpu_count")) is not int
        or compute["gpu_count"] < 1
    ):
        blocked.append("no_gpu_profile")
    if cap is None or cap <= 0:
        blocked.append("starts_disabled")
    text_cost = {}
    if available is None:
        blocked.append("compute_allowance_unverified")
        text_cost["compute_next_step"] = "recheck_allowance"
    elif available == 0:
        blocked.append("no_compute_allowance")
        text_cost["compute_next_step"] = _compute_next_step(catalog)
    if "minimum_text_compute_usd" in catalog:
        # training_catalog independently verifies this exact selection and its
        # budget checks. Never report the lower minimum without naming the GPU.
        offer = catalog.get("pinned_text_minimum", catalog)
        if offer is not catalog:
            text_cost["minimum_text_instance_type"] = offer["instance_type"]
        minimum = money(offer["minimum_text_compute_usd"])
        text_cost["minimum_text_compute_usd"] = dollars(minimum)
        if available is not None:
            text_cost["compute_available_usd"] = dollars(available)
            text_cost["minimum_compute_shortfall_usd"] = dollars(
                max(Decimal(0), minimum - available)
            )
            if 0 < available < minimum:
                blocked.append("insufficient_text_compute")
                text_cost["compute_next_step"] = _compute_next_step(catalog)
        if cap is not None and 0 < cap < minimum:
            blocked.append("insufficient_text_host_limit")
            text_cost["minimum_host_shortfall_usd"] = dollars(minimum - cap)
        if "minimum_text_budget_blocks" in offer:
            monthly = offer["minimum_text_budget_blocks"]
            text_cost["minimum_text_budget_blocks"] = monthly
            if monthly is None:
                blocked.append("monthly_budget_unavailable")
            else:
                blocked.extend("insufficient_text_" + row["reason"] for row in monthly)
    if (
        type(active) is not int
        or type(limit) is not int
        or not 0 <= active < limit
        or allowance.get("history_full") is not False
    ):
        blocked.append("no_run_slot")
    budget_issue = training.budget_issue(catalog)
    if budget_issue:
        blocked.append(budget_issue)
    remaining = inference.get("remaining_requests")
    serving = inference.get("enabled") is True and type(remaining) is int and remaining > 0
    idle = catalog.get("idle_limit_seconds")
    # A read-only client can still get a real quote from a funded operator.
    # Keep the conservative combined field for older clients that use it before writes.
    host = {"starts_disabled", "insufficient_text_host_limit"}
    return dict(
        **text_cost,
        blockers=blocked,
        host_blockers=[b for b in blocked if b in host],
        operator_blockers=[b for b in blocked if b not in host],
        ready_for_studio_quote=not any(b not in host for b in blocked),
        ready_for_training_quote=not blocked,
        inference_allowance_available=serving and not budget_issue,
        idle_limit_seconds=idle if type(idle) is int and idle > 0 else None,
        approval_required=True,
    )


async def describe(op):
    base = {
        "compute_target": op.target,
        "checkpoint_destinations": [
            {
                "name": name,
                "max_bytes": store.max_bytes,
                "bases": store.bases,
                "kind": "s3" if isinstance(store, S3Store) else "sftp",
            }
            for name, store in op.checkpoint_stores.items()
        ],
        "starts_enabled": bool(op.max_hold),
        "per_action_hold_usd": str(op.max_hold) if op.max_hold is not None else None,
    }
    try:
        async with asyncio.timeout(10):
            await op.check_session()
            catalog = await training.training_catalog(op, None)
            local = {}
            if catalog.get("local_dataset_lora") is True or catalog.get("local_lora") is True:
                local["local_training"] = {
                    **fields(RECIPE, "device model rank provider_charges_usd"),
                    "saved_datasets": catalog.get("local_dataset_lora") is True,
                    "built_in_example": catalog.get("local_lora") is True,
                    "check": "local_lora_status",
                }
            preflight = customer_preflight(catalog, op.max_hold)
            if preflight.get("compute_next_step") == "review_finished_holds":
                preflight["studio_path"] = op.budget_path + "&review=compute"
            issue = training.budget_issue(catalog)
            monthly = preflight.get("minimum_text_budget_blocks", [])
            if issue or monthly is None or monthly:
                preflight["studio_path"] = op.budget_path
            managed_ready = catalog["available"] is True and not issue
            return {
                **base,
                "connected": True,
                "training_available": managed_ready or bool(local),
                "managed_training_available": managed_ready,
                "customer_preflight": preflight,
                **local,
                **fields(
                    catalog,
                    "execution profile project synthetic_only customer_sft_only "
                    "customer_preferences customer_uploads reviewed_sft_only reviewed_dpo compute "
                    "customer_compute customer_budget customer_setup_only "
                    "instance_choices training_options",
                ),
            }
    except (Problem, httpx.HTTPError, TimeoutError, ValueError, KeyError, TypeError):
        # Do not conflate failure with a healthy inference-only target.
        return {**base, "connected": False, "training_available": False}


class VerifyConnection(StrictModel):
    profile_sha256: Digest
    model: Name | None = None
    gpu_quotas: StrictBool = False


async def verify_compute_connection(op, args):
    """Recheck a customer operator with the compute.profile_sha256 from training_catalog.
    Set model to a registered name to check the operator's local file layout too.
    On AWS set gpu_quotas=true to read regional limits by instance type.
    Zero blocks that stage. A positive quota does not guarantee free capacity.
    If model_unavailable, restore the approved files or pick a different model.
    When customer_setup_only is true the operator must still enable jobs.
    This does not hash weights, start a GPU, upload data, hold budget or check credits.
    Keep compute_target fixed. Capacity and data permissions are checked separately.
    """
    catalog = await training.training_catalog(op, None)
    binding = catalog.get("customer_compute")
    if (
        not binding
        or not (catalog.get("available") is True or catalog.get("customer_setup_only") is True)
        or not catalog.get("project")
        or catalog.get("compute", {}).get("profile_sha256") != args.profile_sha256
    ):
        raise Problem("Refresh training_catalog and choose the connected customer profile.")
    if args.model is not None and not any(m.get("name") == args.model for m in catalog["models"]):
        raise Problem("Choose a model from training_catalog on the same target.")
    if args.gpu_quotas and binding["provider"] != "aws":
        raise Problem("SageMaker quotas require a customer AWS profile.")
    checks = {"model": args.model} if args.model else {}
    if args.gpu_quotas:
        checks["gpu_quotas"] = True
    result = await op.request(
        "managed-runs/verify-connection",
        checks or None,
        method="POST",
        profile_sha256=args.profile_sha256,
    )
    checked_at = datetime.fromisoformat(result["checked_at"])
    expected = {
        "status": "verified",
        "checked_at": checked_at.isoformat(),
        "profile_sha256": args.profile_sha256,
        "project": catalog["project"],
        "customer_compute": binding,
        "checks": destination_checks(binding["provider"]),
        **({"customer_setup_only": True} if catalog.get("customer_setup_only") else {}),
    }
    if args.gpu_quotas:
        try:
            report = GPUQuotas.model_validate(result.get("gpu_quotas"))
        except ValueError:
            raise Problem(
                "The operator did not confirm GPU quotas. Check the Studio version."
            ) from None
        region = catalog.get("compute_rate", {}).get("gpu_rates", {}).get("region")
        if (region and report.region != region) or [
            "auto",
            *(row.instance_type for row in report.instances),
        ] != catalog["instance_choices"]:
            raise Problem("The GPU list changed. Refresh training_catalog.")
        expected["gpu_quotas"] = report.model_dump()
    if args.model:
        files = result.get("model_files")
        status = files.get("status") if isinstance(files, dict) else None
        if status not in ("present", "unavailable", "oversized"):
            raise Problem("The operator did not confirm model files. Check the Studio version.")
        expected["model_files"] = {"model": args.model, "status": status}
        if status != "present":
            expected["status"] = "model_unavailable"
    if checked_at.tzinfo != UTC or result != expected:
        raise Problem("The connection check did not match the selected compute target.")
    return expected


async def list_compute_targets(op, args):
    """List approved destinations, training methods and placement options. No model calls.
    Check customer_preflight before a customer upload. A successful check still requires a quote.
    The text minimum covers training and evaluation for guided LoRA without inference.
    Monthly blocks also count checkpoint storage. Never add shortfalls across limits.
    Check ready_for_studio_quote separately. host_blockers only limit this MCP client.
    Use inspect_only with quote_training for the actual job. A quote grants no permission.
    Follow compute_next_step if compute blocks the quote. An unverified allowance
    needs a fresh check. Follow studio_path when present to review workspace budgets.
    Choose one compute_target for each workflow. Discovery never copies data.
    Connection and catalog checks do not guarantee capacity.
    """
    return {
        "targets": await asyncio.gather(*(describe(item) for item in op.targets.values())),
        "selection_required": len(op.targets) > 1,
        "model_requests_made": 0,
    }
