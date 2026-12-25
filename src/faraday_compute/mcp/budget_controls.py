"""Workspace-scoped monthly policy changes for the Studio directory client."""

import httpx
from pydantic import TypeAdapter

from .. import budget_preview, workspace_budget
from ..learning_models import Digest
from ..source_data import encode, sha
from .operator import OperatorConflict, Problem, fields


def compute_profile(op, row):
    """Expose only the reviewed destination and allowance, never the private profile."""
    from .training import compute_owner

    if "compute_profile" not in row:
        return {}
    data = row["compute_profile"]
    result = fields(
        data,
        "name project limit_usd available_usd recorded_charges_usd held_usd finished_held_usd",
    )
    if "customer_compute" in data or "profile_sha256" in data or "execution" in data:
        if "customer_compute" not in data or "customer_setup_only" in data:
            raise Problem("Check the connected compute profile in Studio.")
        result.update(
            **compute_owner(op, data),
            execution=data["execution"],
            profile_sha256=TypeAdapter(Digest).validate_python(data.get("profile_sha256")),
        )
    return {"compute_profile": result}


def summary(op, row):
    # Never send history, contacts, credentials or arbitrary API response fields.
    keys = "held_usd recorded_usd limit_usd available_usd over_limit_usd status archive_reserve_usd"
    return dict(
        **fields(
            row,
            keys + " revision reset_day period_start next_reset storage_reserve_usd"
            " archive_usd_per_gib_month",
        ),
        projects=[fields(p, "project " + keys) for p in row["projects"]],
        **compute_profile(op, row),
    )


async def preview(op, space, edit, enabled):
    current = await op.request("workspace-budget")
    # Reuse the admin snapshot when possible. It includes the compute profile
    # and project commitments at the same point in time.
    usage = current
    if edit.reset_day is not None and edit.reset_day != current["reset_day"]:
        usage = await op.request(
            f"workspace-budget/preview?reset_day={edit.reset_day}&include_projects=true"
        )
    try:
        policy, projection = budget_preview.calculate(current, usage, edit)
    except budget_preview.PreviewError as exc:
        raise Problem(str(exc)) from None
    plan = dict(
        workspace_id=space.id,
        workspace_name=space.name,
        studio_path=op.budget_path,
        current=summary(op, current),
        **projection,
        removed_project_limits=edit.remove_projects,
        effect="Only spending limits change. Existing charges, holds and jobs remain. "
        "Balances can change with usage. Provider and application limits still apply.",
    )
    if target := projection.get("balance_target"):
        plan["effect"] = (
            "The calculated monthly cap repeats at reset. Spending can change the balance "
            "before you save. Each tighter limit applies separately to its project or compute "
            "profile. Endpoint allowances still apply. No money is reserved."
        )
        if target["compute_check"]["status"] == "unavailable":
            plan["effect"] += " " + target["compute_check"]["message"]
        if not target["change_required"]:
            enabled = False
            plan["effect"] = "The saved budget already matches. " + plan["effect"]
    digest = sha(encode(plan))
    result = dict(**plan, apply_enabled=enabled)
    if enabled:
        change = budget_preview.reviewed_change(current, policy)
        key = op.remember("monthly-budget", (digest, space.name, change), lifetime=300)
        result.update(preview_id=key, approval_digest=digest, expires_in_seconds=300)
    return result


async def apply(op, space, args):
    if not args.approved:
        raise Problem("Explicit approval of the exact monthly policy is required.")
    digest, name, change = op.review("monthly-budget", args.preview_id)
    if name != space.name or digest != args.approval_digest:
        raise Problem("Review a fresh preview for this workspace.")
    # Consume before submission. A second attempt cannot replay an uncertain write.
    op.pending.pop(args.preview_id)
    uncertain = (
        "Budget save unconfirmed. Read list_budgets for this workspace before making a new preview."
    )
    try:
        saved = await op.request("workspace-budget", change)
        view = summary(op, saved)
        if (
            saved["revision"] <= change["expected_revision"]
            or view.get("compute_profile", {}).get("profile_sha256")
            != change.get("expected_profile_sha256")
            or budget_preview.policy_from_report(saved)
            != workspace_budget.Policy.model_validate(
                {k: change[k] for k in workspace_budget.Policy.model_fields}
            )
        ):
            raise Problem(uncertain)
        return dict(workspace_id=space.id, studio_path=op.budget_path, workspace=view)
    except OperatorConflict:
        raise Problem(
            "The budget changed or cannot be saved. Check list_budgets and preview again."
        ) from None
    except (Problem, httpx.HTTPError, ValueError, KeyError, TypeError):
        raise Problem(uncertain) from None
