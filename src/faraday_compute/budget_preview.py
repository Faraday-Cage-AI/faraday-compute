"""Project a monthly budget in the CLI and Studio MCP without changing the ledger."""

import re
from decimal import Decimal
from typing import Annotated

from pydantic import Field, ValidationError, model_validator

from . import archive_budget, workspace_budget
from .inference_budget import dollars, micro
from .learning_models import Contract, Name


class PreviewError(ValueError):
    """A safe explanation for an incomplete or invalid budget projection."""


# Avoid binary rounding and implicit truthy/falsey values in agent proposals.
Amount = Annotated[str, Field(pattern=r"^(?:0|[1-9][0-9]{0,9})(?:\.[0-9]{1,6})?$")]
Rate = Annotated[str, Field(pattern=r"^(?:0|[1-9][0-9]{0,3})(?:\.[0-9]{1,8})?$")]


class Limit(Contract):
    project: Name
    limit_usd: Amount


class Edit(Contract):
    limit_usd: Amount | None = None
    desired_balance_usd: Amount | None = Field(
        default=None, description="USD to leave after commitments. Use instead of limit_usd."
    )
    reset_day: int | None = Field(default=None, strict=True, ge=1, le=31)
    storage_reserve_usd: Amount | None = None
    archive_usd_per_gib_month: Rate | None = None
    disable_archive_reserve: bool = Field(default=False, strict=True)
    projects: list[Limit] = Field(default_factory=list, max_length=32)
    remove_projects: list[Name] = Field(default_factory=list, max_length=32)

    @model_validator(mode="after")
    def unique(self):
        if self.limit_usd is not None and self.desired_balance_usd is not None:
            raise ValueError("Choose a monthly cap or a desired balance.")
        names = [p.project for p in self.projects] + self.remove_projects
        if len(set(names)) != len(names):
            raise ValueError("Specify each project only once")
        if self.disable_archive_reserve and self.archive_usd_per_gib_month is not None:
            raise ValueError("Choose an archive rate or turn it off")
        return self


def policy_from_report(row):
    if row["revision"] == 0:
        return None
    if "archive_usd_per_gib_month" not in row:
        raise PreviewError(
            "Cannot verify the saved archive rate. Check archive accounting in Studio."
        )
    return workspace_budget.Policy(
        limit_usd=row["limit_usd"],
        reset_day=row["reset_day"],
        storage_reserve_usd=row["storage_reserve_usd"],
        archive_usd_per_gib_month=row["archive_usd_per_gib_month"],
        projects=[dict(project=p["project"], limit_usd=p["limit_usd"]) for p in row["projects"]],
    )


def _proposed(current, usage, edit):
    if current is None and edit.limit_usd is None and edit.desired_balance_usd is None:
        raise PreviewError("Set limit_usd or desired_balance_usd for the first monthly budget.")
    limits = {p.project: p.limit_usd for p in current.projects} if current else {}
    for name in edit.remove_projects:
        if name not in limits:
            raise PreviewError("Only an existing project limit can be removed.")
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
    if edit.desired_balance_usd is not None:
        # Only the calculated absolute cap is ever passed to the write path.
        committed = (
            _money(usage["recorded_usd"])
            + _money(usage["held_usd"])
            + micro(Decimal(values["storage_reserve_usd"]))
            + _archive(usage, values.get("archive_usd_per_gib_month"))
        )
        cap = committed + _money(edit.desired_balance_usd)
        if cap > 1_000_000_000 * 1_000_000:
            raise PreviewError("The monthly limit would exceed $1 billion.")
        if any(micro(Decimal(v)) > cap for v in limits.values()):
            raise PreviewError(
                "The calculated cap is below a project limit. "
                "Choose a larger balance or explicitly edit the project limit."
            )
        values["limit_usd"] = dollars(cap)
    try:
        proposal = workspace_budget.Policy.model_validate(values)
    except ValidationError:
        raise PreviewError(
            "Check the cap, storage reserve, archive rate and up to 32 project limits. "
            "Each limit and the fixed reserve must fit the workspace cap."
        ) from None
    if proposal == current and edit.desired_balance_usd is None:
        raise PreviewError("The saved budget already matches these settings.")
    return proposal


def _money(value):
    if not isinstance(value, str) or not re.fullmatch(r"[0-9]{1,20}(?:\.[0-9]{1,6})?", value):
        raise PreviewError("Check the monthly usage in Studio.")
    return micro(Decimal(value))


def _archive(record, rate):
    if rate and record.get("archive_accounting_unavailable"):
        raise PreviewError("Check archive accounting before enabling automatic storage reserves.")
    size = record.get("archive_bytes", 0)
    if type(size) is not int or size < 0:
        raise PreviewError("Check the archive size in Studio.")
    return archive_budget.price(size, rate)


def _balance(record, limit, rate, fixed=0):
    reserve = _archive(record, rate)
    return dict(
        **workspace_budget._amounts(
            _money(record["held_usd"]),
            _money(record["recorded_usd"]),
            micro(limit),
            fixed + reserve,
        ),
        archive_reserve_usd=dollars(reserve),
    )


def _impact(usage, policy):
    rate = policy.archive_usd_per_gib_month
    rows = {r["project"]: r for r in usage["project_usage"]}
    if len(rows) != len(usage["project_usage"]):
        raise PreviewError("Duplicate projects in the budget preview.")
    for key in ("held_usd", "recorded_usd"):
        if sum(_money(r[key]) for r in rows.values()) != _money(usage[key]):
            raise PreviewError("Incomplete project usage. Check the monthly budget in Studio.")
    if rate and (
        any(
            type(r.get("archive_bytes")) is not int or r["archive_bytes"] < 0 for r in rows.values()
        )
        or sum(r["archive_bytes"] for r in rows.values()) != usage.get("archive_bytes", 0)
    ):
        raise PreviewError("Incomplete archive sizes. Check storage in Studio.")
    empty = dict(held_usd="0", recorded_usd="0")
    return dict(
        period_start=usage["period_start"],
        next_reset=usage["next_reset"],
        **_balance(usage, policy.limit_usd, rate, micro(policy.storage_reserve_usd)),
        storage_reserve_usd=dollars(micro(policy.storage_reserve_usd)),
        reset_day=policy.reset_day,
        archive_usd_per_gib_month=rate,
        projects=[
            dict(project=p.project, **_balance(rows.get(p.project, empty), p.limit_usd, rate))
            for p in policy.projects
        ],
    )


def _tighter_limits(proposed, compute):
    """Compare each independent ceiling. Never add the balances together."""
    desired = _money(proposed["available_usd"])
    for scope, rows, owner in (
        ("project", proposed["projects"], "workspace_admin"),
        ("compute_profile", [compute] if compute else [], "operator"),
    ):
        for row in rows:
            available = _money(row["available_usd"])
            if available < desired:
                if scope == "project":
                    over = _money(row["over_limit_usd"])
                else:
                    over = max(
                        0,
                        _money(row["held_usd"])
                        + _money(row["recorded_charges_usd"])
                        - _money(row["limit_usd"]),
                    )
                yield dict(
                    scope=scope,
                    project=row["project"],
                    review_with=owner,
                    available_usd=dollars(available),
                    over_limit_usd=dollars(over),
                    shortfall_usd=dollars(desired - available + over),
                )


def calculate(row, usage, edit):
    """Calculate against the selected period and the policy revision the caller saw."""
    if usage["revision"] != row["revision"] or usage["reset_day"] != (
        edit.reset_day or row["reset_day"]
    ):
        raise PreviewError("The budget changed. Review a new preview.")
    if "project_usage" not in usage:
        raise PreviewError("Upgrade the Studio operator to preview project balances.")
    current = policy_from_report(row)
    policy = _proposed(current, usage, edit)
    proposed = _impact(usage, policy)
    result = dict(proposed=proposed)
    if edit.desired_balance_usd is not None:
        if _money(proposed["available_usd"]) != _money(edit.desired_balance_usd):
            raise PreviewError(
                "Could not verify the calculated balance. Check the usage in Studio."
            )
        compute = row.get("compute_profile")
        tighter = list(_tighter_limits(proposed, compute))
        # The Go operator and some local ledgers omit the profile. A missing
        # allowance is not evidence that a compute reservation will fit.
        if compute:
            short = any(item["scope"] == "compute_profile" for item in tighter)
            check = dict(status="below_target" if short else "covers_target")
        else:
            check = dict(
                status="unavailable",
                review_with="operator",
                message="Compute allowance unverified. Ask your operator before a run.",
            )
        result["balance_target"] = dict(
            change_required=policy != current,
            desired_balance_usd=proposed["available_usd"],
            committed_usd=dollars(micro(policy.limit_usd) - _money(proposed["available_usd"])),
            tighter_limits=tighter,
            compute_check=check,
        )
    return policy, result


def reviewed_change(row, policy):
    return workspace_budget.Change(
        **policy.model_dump(),
        expected_revision=row["revision"],
        expected_profile_sha256=row.get("compute_profile", {}).get("profile_sha256"),
    ).model_dump(mode="json")
