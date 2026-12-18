"""Named, host-approved destinations in one workspace. No routing based on user data."""

import asyncio
import os
from pathlib import Path

import httpx
from pydantic import Field

from ..connectors import strict_json
from ..inference_budget import USD
from ..learning_models import Name
from ..local_lora.recipe import RECIPE
from ..models import Slug, StrictModel
from . import training
from .checkpoint_io import Store
from .checkpoint_s3 import S3Store
from .operator import Operator, Problem, fields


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
        "starts_enabled": op.max_hold is not None,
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
                **local,
                **fields(
                    catalog,
                    "execution profile project synthetic_only customer_sft_only "
                    "customer_uploads compute instance_choices training_options",
                ),
            }
    except (Problem, httpx.HTTPError, TimeoutError, ValueError, KeyError, TypeError):
        # Do not conflate failure with a healthy inference-only target.
        return {**base, "connected": False, "training_available": False}


async def list_compute_targets(op, args):
    """List approved destinations, training methods and placement options. No model calls.
    Choose one compute_target for each workflow. Discovery never copies data.
    Connection and catalog checks do not guarantee capacity.
    """
    return {
        "targets": await asyncio.gather(*(describe(item) for item in op.targets.values())),
        "selection_required": len(op.targets) > 1,
        "model_requests_made": 0,
    }
