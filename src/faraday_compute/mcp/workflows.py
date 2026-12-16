"""Reviewed workflow tasks, reference checks, and cost evidence without raw trace content."""

from uuid import UUID

from pydantic import Field, StrictBool

from ..learning_models import Contract, Digest, Name
from ..trace_models import TraceEnvironmentBuild
from .operator import Problem, fields
from .training import Run


class TracePage(Contract):
    after: int = Field(default=0, strict=True, ge=0, le=2**63 - 1)


class Environment(Contract):
    environment_id: Digest


class Build(TraceEnvironmentBuild):
    confirm_workspace: str
    approved: StrictBool


class Economics(Run):
    baseline: Name | None = None
    deadline_ms: int = Field(strict=True, ge=1, le=600000)


async def list_traces(op, args):
    """List captured work and review status. No prompts, raw records, feedback or personal IDs.
    Only use approved capture IDs, not the external correlation IDs, to build an environment.
    """
    page = await op.request(f"traces?after={args.after}")
    return {
        "items": [
            {
                **fields(t, "id status expires_at created_at"),
                **fields(t["body"], "project workflow operation evidence_kind source_kind"),
                "consented_fields": (t["body"].get("consent") or {}).get("fields", []),
                "review": fields(t.get("review") or {}, "decision at"),
            }
            for t in page["items"]
        ],
        "next_cursor": page["next_cursor"],
        "integrity_errors": len(page["errors"]),
    }


async def preview_trace_environment(op, args):
    """Preview a task environment from approved traces. No copy, training or inference."""
    plan = await op.request("traces/environment-plan", args.model_dump(mode="json"))
    if (
        plan["model_requests"] != 0
        or plan["selection"]["name"] != args.name
        or sorted(UUID(x) for x in plan["selection"]["trace_ids"]) != sorted(args.trace_ids)
    ):
        raise Problem("Unexpected trace selection. Review again in Studio.")
    return {
        **fields(
            plan,
            "environment_id task_count counts group_counts tool_names evidence_kind "
            "source_expires_at ready blockers model_requests selection",
        ),
        "separate_retained_copy": True,
        "approved_plan": plan["digest"] if plan["ready"] else None,
    }


async def build_trace_environment(op, args):
    """Save a separate copy of approved trace tasks after reviewing this plan and retention.
    Require human approval, acknowledge_copy=true and the exact workspace ID.
    """
    if not args.approved or op.workspace != args.confirm_workspace:
        raise Problem("Confirm the workspace and retention of this environment.")
    # The operator recomputes the approved digest and rechecks withdrawal before publishing.
    result = await op.request(
        "traces/environments",
        args.model_dump(mode="json", exclude={"approved", "confirm_workspace"}),
    )
    return fields(result, "id name counts group_counts tool_names task_count evidence_kind")


async def verify_environment(op, args):
    """Replay the recorded tool calls and reference answers. No model calls or accuracy claim."""
    result = await op.request(f"environments/{args.environment_id}/verify", {})
    if result["environment_id"] != args.environment_id or result["model_requests"] != 0:
        raise Problem("Unexpected verification result.")
    return fields(result, "environment_id checked passed evidence_kind model_requests meaning")


async def environment_status(op, args):
    """Check training splits, available tools, source eligibility and expiry by environment ID."""
    result = await op.request(f"environments/{args.environment_id}")
    if result["id"] != args.environment_id:
        raise Problem("Environment ID mismatch.")
    return {
        **fields(
            result, "id name dataset_id task_count counts group_counts evidence_kind tool_names"
        ),
        "source": fields(result["source_eligibility"], "state usable expires_at"),
    }


async def task_economics(op, args):
    """Compare cost per correct answer within a latency deadline. Uses saved paired trials only.
    Unknown costs stay unknown. The operator excludes warmups.
    """
    query = f"deadline_ms={args.deadline_ms}"
    if args.baseline:
        query += f"&baseline={args.baseline}"
    result = await op.request(f"environments/reports/{args.run_id}/task-economics?{query}")
    if UUID(result["run_id"]) != args.run_id or result["model_requests_made"] != 0:
        raise Problem("Unexpected comparison response.")
    return {
        "deadline_ms": args.deadline_ms,
        **fields(
            result,
            "run_id baseline models environment_id partition evidence_kind "
            "exploratory state reason groups trials_per_model rows method warmup_excluded "
            "model_requests_made production_changed basis_digest",
        ),
    }


async def cost_plan(op, args):
    """Read saved cost projections and their basis. Omit free-text references."""
    result = await op.request(f"environments/reports/{args.run_id}/cost-plan")
    basis = result["basis"]
    if UUID(basis["run_id"]) != args.run_id:
        raise Problem("Unexpected cost evidence.")
    return {
        **fields(result, "stale revision projection"),
        "basis": fields(
            basis, "run_id environment_id digest active partition status models evidence_kind"
        ),
        "volumes": fields(
            result["spec"],
            "monthly_tasks_low monthly_tasks_expected monthly_tasks_peak amortization_months",
        ),
    }
