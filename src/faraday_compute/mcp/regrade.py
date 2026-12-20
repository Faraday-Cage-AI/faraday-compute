"""Review score changes without exposing captured answers to an MCP client."""

from uuid import UUID

from pydantic import StrictBool, TypeAdapter

from ..environment_regrade import Grader
from ..learning_models import Contract, Digest
from .operator import Problem


class Preview(Contract):
    run_id: UUID
    grader: Grader


class Save(Contract):
    preview_id: UUID
    approval_digest: Digest
    approved: StrictBool


async def preview(op, args):
    """Regrade saved development answers. No model calls. Show changes and exclusions.
    text-v1 trims whitespace, label-v1 also ignores case and repeated spaces, json-v1
    compares strict JSON. Original results and final tests stay unchanged.
    """
    path = f"environments/reports/{args.run_id}/regrades"
    item = await op.request(f"{path}?grader={args.grader}")
    if (
        item["run_id"] != str(args.run_id)
        or item["grader"] != args.grader
        or item["model_requests_made"] != 0
    ):
        raise Problem("Check the saved comparison in Studio.")
    body = {
        "grader": args.grader,
        "approval_digest": TypeAdapter(Digest).validate_python(item["approval_digest"]),
    }
    return {
        **item,
        "preview_id": op.remember("regrade", (path, body)) if item["graded"] else None,
    }


async def save(op, args):
    """Save this exact scorecard after explicit approval. No inference or grade replacement."""
    path, body = op.review("regrade", args.preview_id)
    if not args.approved or body["approval_digest"] != args.approval_digest:
        raise Problem("Approve the exact regrade preview first.")
    op.pending.pop(args.preview_id)
    result = await op.request(path, {**body, "approved": True})
    if result["approval_digest"] != args.approval_digest or not any(
        item["approval_digest"] == args.approval_digest for item in result["history"]
    ):
        raise Problem("Verify the saved scorecard in Studio.")
    return result
