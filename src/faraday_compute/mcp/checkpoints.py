"""One-shot, workspace-scoped handoff of evaluated synthetic adapters."""

from uuid import UUID

from pydantic import Field, StrictBool

from ..learning_models import Contract, Digest, Name
from ..lora_transfer import AdapterReview
from ..models import Slug
from ..source_data import encode, sha
from .checkpoint_io import BLOCK, FILES, Checkpoint, transfer
from .checkpoint_s3 import S3Store, transfer_s3
from .operator import Problem


class Route(Contract):
    run_id: UUID
    destination: Name


class Quote(Contract):
    run_id: UUID
    destination: Name | None = Field(
        default=None, description="Omit to check compatibility without creating an approval."
    )
    expected_workspace: str | None = Field(default=None, pattern=r"^(home|ws-[0-9a-f]{16})$")
    expected_tenant: Slug | None = None
    expected_artifact_sha256: Digest | None = None
    expected_checkpoint_sha256: Digest | None = None


class Approval(Contract):
    preview_id: UUID
    approval_digest: Digest
    approved: StrictBool


async def _source_digest(op, args):
    info = await op.request(f"trained-models/{args.run_id}")
    if (
        UUID(info["id"]) != args.run_id
        or "serving_from" in info
        or info["kind"] != "causal-lm"
        or info["source"]["evidence_kind"] != "synthetic"
        or info["access"]["allowed"] is not True
        or (info.get("evaluation") or {}).get("gate_passed") is not True
    ):
        raise Problem("Choose an accessible synthetic training run that passed evaluation.")
    return info["artifact_sha256"]


async def _source_pair(op, args, *, for_copy):
    expected = await _source_digest(op, args)
    path = f"managed-runs/{args.run_id}/adapter"
    review = None
    if for_copy:
        # Include the manifest in this response so the operator hashes each
        # adapter file only once. Keep verifying it against the model inventory.
        review = AdapterReview.model_validate(
            await op.request(path + "-review?include_manifest=true")
        )
        if not review.manifest:
            raise Problem("Missing reviewed adapter manifest.")
        artifact = dict(review.manifest)
    else:
        # Checking an existing remote copy still works after the base is retired.
        artifact = await op.request(path)
    digest = artifact.pop("sha256")
    binding = artifact["binding"]
    if (
        sha(encode(artifact)) != digest
        or expected != digest
        or artifact["kind"] != "causal-lm"
        or binding["run_id"] != args.run_id.hex
        or binding["tenant"] != op.tenant
        or artifact["adapter"]["format"] != "peft-safetensors"
    ):
        raise Problem("The checkpoint no longer matches the source run.")
    checkpoint = Checkpoint(
        base_sha256=binding["base_model_sha256"],
        files={key: artifact["adapter"]["files"][key] for key in FILES},
    )
    receipt = {
        "run_id": str(args.run_id),
        "tenant": op.tenant,
        "source": op.target,
        "artifact_sha256": digest,
        "base_sha256": checkpoint.base_sha256,
        "checkpoint_sha256": checkpoint.digest,
        "bytes": checkpoint.size,
        "files": list(FILES),
        "evidence_kind": "synthetic",
        "starts_compute": False,
    }
    if review is not None:
        if (
            review.run_id != args.run_id.hex
            or review.tenant != op.tenant
            or review.artifact_sha256 != digest
            or review.checkpoint != checkpoint
        ):
            raise Problem("The LoRA review no longer matches this transfer.")
        receipt.update(
            format=review.format,
            rank=review.rank,
            layers=review.layers,
            permitted_use=review.permitted_use,
            file_details=checkpoint.model_dump()["files"],
        )
    return checkpoint, receipt


def _route(name, store):
    return {"destination": name, "transport": "s3" if isinstance(store, S3Store) else "sftp"}


async def _inspect(op, args, *, for_copy=False):
    store = op.checkpoint_stores.get(args.destination)
    if store is None or store.source != op.target:
        raise Problem("Choose a checkpoint destination listed for this source target.")
    checkpoint, receipt = await _source_pair(op, args, for_copy=for_copy)
    if checkpoint.destination_blockers(store):
        raise Problem("The destination does not accept this base model or checkpoint size.")
    return store, checkpoint, receipt | _route(args.destination, store)


def _options(op, checkpoint, receipt):
    # Never open a remote store or put paths, account IDs or credentials in this response.
    options = []
    for name, store in sorted(op.checkpoint_stores.items()):
        if store.source != op.target:
            continue
        blockers = checkpoint.destination_blockers(store)
        options.append(
            {
                **_route(name, store),
                "max_bytes": store.max_bytes,
                "blockers": blockers,
                "compatible": not blockers,
            }
        )
    if not options:
        guidance = (
            "No destination is configured for this source. A trusted operator can add an S3 "
            "or SFTP entry under checkpoint_stores in FARADAY_MCP_TARGETS_FILE and restart "
            "faraday-mcp. The Studio account connector does not load host files."
        )
    elif not any(x["compatible"] for x in options):
        guidance = (
            "No destination accepts this base and size. Review the blockers with the operator."
        )
    else:
        guidance = (
            "Choose a compatible destination and request a fresh quote. Remote access is untested."
        )
    return {
        **receipt,
        "destinations": options,
        "guidance": guidance,
        "destination_checked_remotely": False,
        "setup_requirements": {
            "source": op.target,
            "bases": [checkpoint.base_sha256],
            "minimum_max_bytes": checkpoint.size,
        },
    }


async def quote_checkpoint_transfer(op, args):
    """Omit destination to inspect a synthetic LoRA pair and list compatible S3 or SFTP stores.
    This creates no approval. Pass an explicit destination to request a transfer preview.
    Remote storage and network fees may apply to the copy. Keep Studio's expected_* fields.
    """
    if (args.expected_workspace is not None and args.expected_workspace != op.workspace) or (
        args.expected_tenant is not None and args.expected_tenant != op.tenant
    ):
        raise Problem("Use the original Studio workspace and tenant for this adapter.")
    if args.destination is None:
        checkpoint, receipt = await _source_pair(op, args, for_copy=True)
    else:
        _, checkpoint, receipt = await _inspect(op, args, for_copy=True)
    if (
        args.expected_artifact_sha256 is not None
        and args.expected_artifact_sha256 != receipt["artifact_sha256"]
    ) or (
        args.expected_checkpoint_sha256 is not None
        and args.expected_checkpoint_sha256 != checkpoint.digest
    ):
        raise Problem("This checkpoint changed. Reopen the model in Studio and check again.")
    if args.destination is None:
        return _options(op, checkpoint, receipt)
    route = Route(run_id=args.run_id, destination=args.destination)
    digest = sha(encode(receipt))
    preview = op.remember("checkpoint", (route, digest))
    return {**receipt, "preview_id": preview, "approval_digest": digest}


async def _copy(op, args, approved_digest=None):
    store, checkpoint, receipt = await _inspect(op, args, for_copy=approved_digest is not None)
    if approved_digest is not None and sha(encode(receipt)) != approved_digest:
        raise Problem("The checkpoint changed. Request a new preview.")

    async def authorize():
        await op.check_session()
        if await _source_digest(op, args) != receipt["artifact_sha256"]:
            raise Problem("Checkpoint changed during verification.")

    async def read(name):
        route = f"managed-runs/{args.run_id}/adapter/{name}"
        async with op.http.stream("GET", route, headers={"Accept-Encoding": "identity"}) as reply:
            if (
                reply.status_code != 200
                or reply.headers.get("content-encoding", "identity") != "identity"
            ):
                raise Problem("Checkpoint export failed. Recheck access and the source run.")
            async for block in reply.aiter_bytes(BLOCK):
                yield block

    copy = transfer_s3 if isinstance(store, S3Store) else transfer
    state = await copy(store, checkpoint, read if approved_digest else None, authorize)
    return {**receipt, "state": state}


async def checkpoint_status(op, args):
    """Read back and hash an existing checkpoint. No writes or compute starts."""
    return await _copy(op, args)


async def transfer_checkpoint(op, args):
    """Copy only the exact approved LoRA files, verify both remotely and publish atomically.
    Check checkpoint_status after an interruption. Activation is separate.
    """
    route, digest = op.review("checkpoint", args.preview_id)
    if args.approved is not True or args.approval_digest != digest:
        raise Problem("Approve the exact checkpoint transfer preview first.")
    op.pending.pop(args.preview_id)
    return await _copy(op, route, digest)
