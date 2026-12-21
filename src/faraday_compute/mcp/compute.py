"""Named, host-approved destinations in one workspace. No routing based on user data."""

import asyncio
import os
from decimal import Decimal, InvalidOperation
from pathlib import Path

import httpx
from pydantic import Field

from ..connectors import strict_json
from ..inference_budget import USD
from ..learning_models import Name
from ..local_lora.recipe import RECIPE
from ..managed_compute_budget import MIN_STAGE_SECONDS, stage_amounts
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


def _minimum_training_hold(catalog, available, cap, blocked):
    """Bound a new text run before upload. A full quote still checks all limits."""
    if catalog.get("execution") != "aws-sagemaker" or not catalog.get("available"):
        return None
    rates = catalog.get("compute_rate")
    if not rates:
        # An older catalog may omit rates. Never infer free compute from this.
        return None
    try:
        cleanup = rates["cleanup_seconds"]
        rate = money(rates["hourly_usd"])
        overhead = money(rates["run_overhead_usd"])
        if type(cleanup) is not int or not 1800 <= cleanup <= 3600 or rate <= 0:
            raise ValueError
    except (KeyError, TypeError, ValueError):
        blocked.append("invalid_compute_rate")
        return None

    costs = stage_amounts(
        MIN_STAGE_SECONDS, MIN_STAGE_SECONDS, rate=rate, overhead=overhead, cleanup=cleanup
    )
    total = sum(costs.values())
    budget = available if available.is_finite() and available >= 0 else None
    if budget is not None and 0 < budget < total:
        blocked.append("insufficient_compute_allowance")
    if cap is not None and 0 < cap < total:
        blocked.append("insufficient_host_limit")
    return {
        "stage_seconds": MIN_STAGE_SECONDS,
        "serving_requests": 0,
        "compute_usd": dollars(total),
        "compute_shortfall_usd": dollars(max(0, total - budget)) if budget is not None else None,
        "host_shortfall_usd": dollars(max(0, total - cap)) if cap else None,
    }


def customer_preflight(catalog, cap):
    """Report managed GPU blockers before an upload. No quote or authority to launch."""
    compute = catalog.get("compute") or {}
    allowance = catalog.get("compute_allowance") or {}
    inference = catalog.get("inference_allowance") or {}
    if not all(isinstance(row, dict) for row in (compute, allowance, inference)):
        raise ValueError("Invalid capacity record")
    active = allowance.get("active_runs")
    limit = allowance.get("max_active_runs")
    try:
        available = Decimal(str(allowance.get("available_usd", "0")))
    except InvalidOperation:
        available = Decimal(0)
    blocked = []
    if catalog.get("available") is not True:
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
    if not available.is_finite() or available <= 0:
        blocked.append("no_compute_allowance")
    if (
        type(active) is not int
        or type(limit) is not int
        or not 0 <= active < limit
        or allowance.get("history_full") is not False
    ):
        blocked.append("no_run_slot")
    minimum = _minimum_training_hold(catalog, available, cap, blocked)
    remaining = inference.get("remaining_requests")
    serving = inference.get("enabled") is True and type(remaining) is int and remaining > 0
    idle = catalog.get("idle_limit_seconds")
    return dict(
        blockers=blocked,
        ready_for_training_quote=not blocked,
        minimum_training_hold=minimum,
        inference_allowance_available=serving,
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
            return {
                **base,
                "connected": True,
                "training_available": catalog["available"] is True or bool(local),
                "managed_training_available": catalog["available"] is True,
                "customer_preflight": customer_preflight(catalog, op.max_hold),
                **local,
                **fields(
                    catalog,
                    "execution profile project synthetic_only customer_sft_only "
                    "customer_preferences customer_uploads compute "
                    "instance_choices training_options",
                ),
            }
    except (Problem, httpx.HTTPError, TimeoutError, ValueError, KeyError, TypeError):
        # Do not conflate failure with a healthy inference-only target.
        return {**base, "connected": False, "training_available": False}


async def list_compute_targets(op, args):
    """List approved destinations, training methods and placement options. No model calls.
    Check customer_preflight before a customer upload. A successful check still requires a quote.
    minimum_training_hold is the compute floor for new SageMaker text training, including
    cleanup. It excludes archive and request costs. A missing floor is unknown, never free.
    The host and compute gaps overlap. Never add them or adjust limits automatically.
    Choose one compute_target for each workflow. Discovery never copies data.
    Connection and catalog checks do not guarantee capacity.
    """
    return {
        "targets": await asyncio.gather(*(describe(item) for item in op.targets.values())),
        "selection_required": len(op.targets) > 1,
        "model_requests_made": 0,
    }
