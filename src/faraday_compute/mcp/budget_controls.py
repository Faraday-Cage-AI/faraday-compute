"""Workspace-scoped monthly policy changes for the Studio directory client."""

import re
from decimal import Decimal
from typing import Annotated

import httpx
from pydantic import Field, TypeAdapter, ValidationError, model_validator

from .. import archive_budget, workspace_budget
from ..inference_budget import dollars, micro
from ..learning_models import Contract, Digest, Name
from ..source_data import encode, sha
from .operator import OperatorConflict, Problem, fields

# Avoid binary rounding and implicit truthy/falsey values in agent proposals.
Amount = Annotated[str, Field(pattern=r"^(?:0|[1-9][0-9]{0,9})(?:\.[0-9]{1,6})?$")]
Rate = Annotated[str, Field(pattern=r"^(?:0|[1-9][0-9]{0,3})(?:\.[0-9]{1,8})?$")]


class Limit(Contract):
    project: Name
    limit_usd: Amount


class Edit(Contract):
    limit_usd: Amount | None = None
    reset_day: int | None = Field(default=None, strict=True, ge=1, le=31)
    storage_reserve_usd: Amount | None = None
    archive_usd_per_gib_month: Rate | None = None
    disable_archive_reserve: bool = Field(default=False, strict=True)
    projects: list[Limit] = Field(default_factory=list, max_length=32)
    remove_projects: list[Name] = Field(default_factory=list, max_length=32)

    @model_validator(mode="after")
    def unique(self):
        names = [p.project for p in self.projects] + self.remove_projects
        if len(set(names)) != len(names):
            raise ValueError("Specify each project only once")
        if self.disable_archive_reserve and self.archive_usd_per_gib_month is not None:
            raise ValueError("Choose an archive rate or turn it off")
        return self


def _policy(row):
    if row["revision"] == 0:
        return None
    if "archive_usd_per_gib_month" not in row:
        raise Problem("Cannot verify the saved archive rate. Check archive accounting in Studio.")
    return workspace_budget.Policy(
        limit_usd=row["limit_usd"],
        reset_day=row["reset_day"],
        storage_reserve_usd=row["storage_reserve_usd"],
        archive_usd_per_gib_month=row["archive_usd_per_gib_month"],
        projects=[fields(p, "project limit_usd") for p in row["projects"]],
    )


def proposed(row, edit):
    current = _policy(row)
    if current is None and edit.limit_usd is None:
        raise Problem("Set limit_usd for the first monthly budget.")
    limits = {p.project: p.limit_usd for p in current.projects} if current else {}
    for name in edit.remove_projects:
        if name not in limits:
            raise Problem("Only an existing project limit can be removed.")
        del limits[name]
    limits.update((p.project, p.limit_usd) for p in edit.projects)
    values = current.model_dump() if current else dict(reset_day=1, storage_reserve_usd="0")
    values.update(
        edit.model_dump(
            include={"limit_usd", "storage_reserve_usd", "reset_day", "archive_usd_per_gib_month"},
            exclude_none=True,
        )
    )
    if edit.disable_archive_reserve:
        values["archive_usd_per_gib_month"] = None
    values["projects"] = [dict(project=k, limit_usd=v) for k, v in limits.items()]
    try:
        proposal = workspace_budget.Policy.model_validate(values)
    except ValidationError:
        raise Problem(
            "Check the cap, storage reserve, archive rate and up to 32 project limits. "
            "Each limit and the fixed reserve must fit the workspace cap."
        ) from None
    if proposal == current:
        raise Problem("The saved budget already matches these settings.")
    return proposal


def _money(value):
    if not isinstance(value, str) or not re.fullmatch(r"[0-9]{1,20}(?:\.[0-9]{1,6})?", value):
        raise Problem("Check the monthly usage in Studio.")
    return micro(Decimal(value))


def _balance(record, limit, rate, fixed=0):
    size = record.get("archive_bytes", 0)
    if type(size) is not int or size < 0:
        raise Problem("Check the archive size in Studio.")
    reserve = archive_budget.price(size, rate)
    return dict(
        **workspace_budget._amounts(
            _money(record["held_usd"]),
            _money(record["recorded_usd"]),
            micro(limit),
            fixed + reserve,
        ),
        archive_reserve_usd=dollars(reserve),
    )


def impact(usage, policy):
    rate = policy.archive_usd_per_gib_month
    if rate and usage.get("archive_accounting_unavailable"):
        raise Problem("Check archive accounting before enabling automatic storage reserves.")
    rows = {r["project"]: r for r in usage["project_usage"]}
    if len(rows) != len(usage["project_usage"]):
        raise Problem("Duplicate projects in the budget preview.")
    for key in ("held_usd", "recorded_usd"):
        if sum(_money(r[key]) for r in rows.values()) != _money(usage[key]):
            raise Problem("Incomplete project usage. Check the monthly budget in Studio.")
    if rate and sum(r["archive_bytes"] for r in rows.values()) != usage.get("archive_bytes", 0):
        raise Problem("Incomplete archive sizes. Check storage in Studio.")
    empty = dict(held_usd="0", recorded_usd="0")
    return dict(
        **fields(usage, "period_start next_reset"),
        **_balance(usage, policy.limit_usd, rate, micro(policy.storage_reserve_usd)),
        storage_reserve_usd=dollars(micro(policy.storage_reserve_usd)),
        reset_day=policy.reset_day,
        archive_usd_per_gib_month=rate,
        projects=[
            dict(project=p.project, **_balance(rows.get(p.project, empty), p.limit_usd, rate))
            for p in policy.projects
        ],
    )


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
    policy = proposed(current, edit)
    usage = await op.request(
        f"workspace-budget/preview?reset_day={policy.reset_day}&include_projects=true"
    )
    if usage["revision"] != current["revision"] or usage["reset_day"] != policy.reset_day:
        raise Problem("The budget changed. Review a new preview.")
    if "project_usage" not in usage:
        raise Problem("Upgrade the Studio operator to preview project balances.")
    plan = dict(
        workspace_id=space.id,
        workspace_name=space.name,
        studio_path=op.budget_path,
        current=summary(op, current),
        proposed=impact(usage, policy),
        removed_project_limits=edit.remove_projects,
        effect="Only spending limits change. Existing charges, holds and jobs remain. "
        "Balances can change with usage. Provider and application limits still apply.",
    )
    digest = sha(encode(plan))
    result = dict(**plan, apply_enabled=enabled)
    if enabled:
        change = policy.model_dump(mode="json") | {"expected_revision": current["revision"]}
        profile = plan["current"].get("compute_profile", {})
        if "profile_sha256" in profile:
            change["expected_profile_sha256"] = profile["profile_sha256"]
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
            or _policy(saved)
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
