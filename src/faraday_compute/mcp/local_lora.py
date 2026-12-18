"""Preview and control the optional offline Studio exercise without exposing model files."""

from uuid import UUID, uuid4

from pydantic import Field, TypeAdapter

from ..learning_models import Contract
from ..local_lora.recipe import PIN, RECIPE, Progress
from ..local_lora.runs import Attempt
from ..source_data import encode, sha
from .operator import Problem


class Score(Contract):
    correct: int = Field(strict=True, ge=0, le=48)
    false_releases: int = Field(strict=True, ge=0, le=48)
    p50_ms: float = Field(strict=True, ge=0, le=600000)
    p95_ms: float = Field(strict=True, ge=0, le=600000)


def summary(record):
    if record["recipe_sha256"] != PIN or record["recipe"] != RECIPE:
        raise Problem("Local recipe changed. Update the MCP server.")
    status = {
        "ready": record["ready"] is True,
        "attempt": Attempt.model_validate(record["attempt"]).model_dump(mode="json")
        if record["attempt"]
        else None,
        "progress": Progress.model_validate(record["progress"]).model_dump()
        if record["progress"]
        else None,
    }
    if result := record["result"]:
        status["last_completed"] = {
            "run_id": str(TypeAdapter(UUID).validate_python(record["result_id"])),
            "base": Score.model_validate(result["base"]).model_dump(),
            "tuned": Score.model_validate(result["tuned"]).model_dump(),
            "cases": RECIPE["cases"],
        }
    return status


async def local_lora_status(op, args):
    """Read the latest local Qwen3-4B trial and last verified results. No model calls."""
    return summary(await op.request("local-lora"))


async def quote_local_lora(op, args):
    """Preview a synthetic-only, offline Apple GPU trial. A success replaces the last export."""
    status = await local_lora_status(op, args)
    last = status["attempt"]
    if not status["ready"] or (last and last["status"] == "running"):
        raise Problem("Check local_lora_status and the local MLX installation in Studio.")
    identifier = uuid4()
    body = {
        "run_id": str(identifier),
        "previous_id": last["run_id"] if last else None,
        "recipe_sha256": PIN,
    }
    preview = {
        **body,
        "recipe": RECIPE,
        "total_hold_usd": "0.00",
        "replaces_export": "last_completed" in status,
    }
    preview["approval_digest"] = sha(encode(preview))
    op.remember("local_lora", {"request": body, **preview}, identifier)
    return preview


async def start_local_lora(op, args):
    """After explicit approval of quote_local_lora, train and grade on the operator's Mac."""
    quote = op.approve("local_lora", args)
    status = summary(await op.request("local-lora", {**quote["request"], "approved": True}))
    if status["attempt"]["run_id"] != str(args.run_id):
        raise Problem("Unexpected training receipt. Check Studio.")
    return status


async def stop_local_lora(op, args):
    """Stop only the confirmed local trial. The previous verified export is retained."""
    args.check(op)
    status = summary(await op.request(f"local-lora/{args.run_id}/stop", {}))
    if status["attempt"]["run_id"] != str(args.run_id) or status["attempt"]["status"] != "stopped":
        raise Problem("Could not confirm the stop. Check Studio.")
    return status
