"""Monthly limits across one workspace's existing compute and inference ledgers.

Use the same database snapshot for policy, usage and admission. There is no third
copy of the money to synchronise or release when a provider call fails.
"""

import calendar
import json
from collections import defaultdict
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from typing import TYPE_CHECKING, Annotated, NamedTuple

from pydantic import Field, model_validator

from . import archive_budget, inference_daily
from .inference_budget import USD, dollars, micro
from .learning_models import Contract, Digest, Name
from .store import Conflict

if TYPE_CHECKING:
    from .managed_models import ManagedProfile
    from .managed_store import ManagedStore


class OperatorBudget(NamedTuple):
    """A mounted operator can inspect the ledger offline, without starting a controller."""

    journal: "ManagedStore"
    profile: "ManagedProfile"


class ProjectLimit(Contract):
    project: Name
    limit_usd: USD


class Policy(Contract):
    limit_usd: USD
    reset_day: Annotated[int, Field(strict=True, ge=1, le=31)]
    storage_reserve_usd: USD
    archive_usd_per_gib_month: (
        Annotated[str, Field(pattern=r"^(?:0|[1-9][0-9]{0,3})(?:\.[0-9]{1,8})?$")] | None
    ) = None
    projects: list[ProjectLimit] = Field(max_length=32)

    @model_validator(mode="after")
    def validate_limits(self):
        if self.archive_usd_per_gib_month is not None and not Decimal(
            self.archive_usd_per_gib_month
        ):
            raise ValueError("Use a positive archive rate or null to turn off automatic reserves")
        if self.storage_reserve_usd > self.limit_usd:
            raise ValueError("Storage reserve exceeds the workspace limit")
        if any(p.limit_usd > self.limit_usd for p in self.projects):
            raise ValueError("Project limits cannot exceed the workspace limit")
        if len({p.project for p in self.projects}) != len(self.projects):
            raise ValueError("Each project can have only one monthly limit")
        return self


class Change(Policy):
    expected_profile_sha256: Digest | None = None
    expected_revision: Annotated[int, Field(strict=True, ge=0, le=2**53 - 1)]


class BudgetExceeded(Conflict):
    def __init__(self, scope, available, required, *, over_limit_usd="0.000000"):
        self.scope, self.available, self.required = scope, dollars(available), dollars(required)
        self.over_limit_usd = over_limit_usd
        super().__init__(
            f"Monthly {scope} budget has ${self.available} available. "
            f"This needs ${self.required}. Ask a workspace admin to review Budgets."
        )


def utc_now():
    return datetime.now(UTC)


def boundaries(day: int, at: date):
    """UTC midnight. The 31st falls on the last day of shorter months."""

    def anchor(month):
        return month.replace(day=min(day, calendar.monthrange(month.year, month.month)[1]))

    first = at.replace(day=1)
    current = anchor(first)
    if at < current:
        return anchor(first - timedelta(days=1)), current
    return current, anchor(first + timedelta(days=32))


def _latest(db):
    return db.execute(
        "SELECT * FROM workspace_budget_versions ORDER BY revision DESC LIMIT 1"
    ).fetchone()


def _period(row, at):
    start, end = boundaries(row["reset_day"], at)
    # A reset-day edit must not discard charges already in the open period.
    if start <= date.fromisoformat(row["changed_at"][:10]):
        start = date.fromisoformat(row["period_start"])
    return start, end


def _edit_period(row, day, at):
    """A first cap starts on its selected day. Edits retain the current period's spend."""
    if row and row["reset_day"] == day:
        return _period(row, at)
    start, end = boundaries(day, at)
    if row:
        start = _period(row, at)[0]
    return start, end


def _entries(db, start):
    """Count outstanding holds of any age and the final amount of each charge
    posted or corrected since the reset. A correction replaces a charge.

    A run the Go operator admitted has no managed_runs row; its project and phase
    come from run_orders.
    """
    from .managed_store import TERMINAL

    rows = db.execute(
        """
        SELECT COALESCE(json_extract(p.body, '$.project'), o.project) AS project,
               CASE WHEN h.stage='serving' AND
                   json_extract(r.body, '$.serving_from.evaluation_only') IS NOT NULL
                   THEN 'evaluation' ELSE h.stage END AS kind,
               h.held_micro, h.charge_micro, COALESCE(r.phase, o.phase)
        FROM managed_compute_holds h
        LEFT JOIN managed_runs r ON r.id=h.run_id
        LEFT JOIN run_orders o ON o.id=h.run_id
        LEFT JOIN managed_profiles p ON p.name=r.profile AND p.tenant=r.tenant
        WHERE h.held_micro>0 OR (h.run_id,h.stage) IN (
            SELECT run_id, json_extract(detail, '$.stage')
            FROM managed_events WHERE action='charge_reconciled' AND at>=?
        )
    """,
        (start.isoformat(),),
    )
    for project, kind, held, charged, phase in rows:
        yield project, kind, held, charged, phase in TERMINAL
    for project, kind, held, charged in _inference_entries(db, start):
        yield project, kind, held, charged, False


def _inference_entries(db, start):
    if inference_daily.ready(db):
        yield from inference_daily.monthly(db, start)
        return
    # A corrected request can have several events. Select its current row once.
    source = """
        FROM inference_budget_reservations
        WHERE held_micro>0 OR request_id IN (
            SELECT request_id FROM inference_budget_events
            WHERE action='charge_reconciled' AND at>=?
        )
    """
    params = (start.isoformat(),)
    # Group before decoding the budget configuration. Keep holds and charges
    # separate so one request with both values still fails validation.
    # SUM over BIGINT yields NUMERIC in Postgres, so these totals cannot overflow.
    rows = db.execute(
        f"""
        WITH totals AS (
            SELECT budget, SUM(held_micro) AS held, SUM(charge_micro) AS charged,
                   MIN(held_micro)<0 OR MIN(charge_micro)<0 AS invalid
            {source}
            GROUP BY budget, charge_micro IS NULL
        )
        SELECT json_extract(b.body,'$.config.project'), t.held, t.charged, t.invalid
        FROM totals t LEFT JOIN inference_budgets b ON b.name=t.budget
        """,
        params,
    ).fetchall()
    for project, held, charged, invalid in rows:
        if invalid:
            raise Conflict("Incomplete workspace budget accounting. Ask the operator to review.")
        yield project, "inference", held, charged


def _amounts(held, charged, limit=None, reserve=0):
    result = {"held_usd": dollars(held), "recorded_usd": dollars(charged)}
    if limit is not None:
        available = limit - held - charged - reserve
        result.update(
            limit_usd=dollars(limit),
            available_usd=dollars(max(0, available)),
            over_limit_usd=dollars(max(0, -available)),
            status="exhausted" if available <= 0 else "near" if available * 5 <= limit else "ok",
        )
    return result


def _project_usage(by_project, activity, finished, sizes, rate):
    """Include uncapped projects, even those with only retained archives."""

    def committed(project):
        return sum(by_project[project]) + archive_budget.price(sizes.get(project, 0), rate)

    names = by_project.keys() | sizes.keys()
    rows = []
    for project in sorted(names, key=lambda name: (-committed(name), name)):
        size = sizes.get(project, 0)
        amounts = activity[project]
        compute = sum(v[0] for k, v in amounts.items() if k != "inference")
        rows.append(
            {
                "project": project,
                **_amounts(*by_project[project]),
                "usage": {k: _amounts(*v) for k, v in amounts.items()},
                "active_compute_held_usd": dollars(compute - finished[project]),
                "finished_compute_held_usd": dollars(finished[project]),
                "archive_bytes": size,
                "archive_reserve_usd": dollars(archive_budget.price(size, rate)),
            }
        )
    return rows


def snapshot(
    db, *, history=False, at=None, preview_day=None, include_archives=False, include_projects=False
):
    at = at or utc_now().date()
    row = _latest(db)
    policy = Policy.model_validate_json(row["policy"]) if row else None
    day = preview_day if preview_day is not None else (policy.reset_day if policy else 1)
    start, end = _edit_period(row, day, at)
    by_project = defaultdict(lambda: [0, 0])
    by_kind = defaultdict(lambda: [0, 0])
    # Extra detail is for workspace admins. Keep it off the admission and notice paths.
    activity = defaultdict(lambda: defaultdict(lambda: [0, 0]))
    finished = defaultdict(int)
    held = charged = 0
    # Combine budget and compute subtotals in integer microdollars.
    for project, kind, hold, charge, terminal in _entries(db, start):
        if not project or hold < 0 or (charge is not None and (charge < 0 or hold)):
            raise Conflict("Incomplete workspace budget accounting. Ask the operator to review.")
        for pair in (by_project[project], by_kind[kind]):
            pair[0] += hold
            pair[1] += charge or 0
        if include_projects:
            amounts = activity[project][kind]
            amounts[0] += hold
            amounts[1] += charge or 0
            if terminal:
                finished[project] += hold
        held += hold
        charged += charge or 0
    fixed = micro(policy.storage_reserve_usd) if policy else 0
    reserved = 0
    rate = policy.archive_usd_per_gib_month if policy else None
    per_project = {}
    archive = {}
    if rate or include_archives:
        try:
            per_project, published, pending, verified, awaiting = archive_budget.totals(db)
        except Conflict:
            if rate:
                raise
            archive["archive_accounting_unavailable"] = True
        else:
            total = published + pending
            reserved = archive_budget.price(total, rate)
            archive = {
                "archive_usd_per_gib_month": rate,
                "archive_bytes": total,
                "archive_pending_bytes": pending,
                "verified_archives": verified,
                "pending_archives": awaiting,
                "archive_reserve_usd": dollars(reserved),
            }

    def project_summary(p):
        size = per_project.get(p.project, 0)
        amount = archive_budget.price(size, rate)
        return {
            "project": p.project,
            **_amounts(*by_project[p.project], micro(p.limit_usd), amount),
            **({"archive_bytes": size, "archive_reserve_usd": dollars(amount)} if rate else {}),
        }

    summary = _amounts(held, charged, micro(policy.limit_usd) if policy else None, fixed + reserved)
    result = {
        **summary,
        **archive,
        "revision": row["revision"] if row else 0,
        "reset_day": day,
        "period_start": start.isoformat(),
        "next_reset": end.isoformat(),
        "storage_reserve_usd": dollars(fixed),
        "usage": {k: _amounts(*v) for k, v in by_kind.items()},
        "projects": [project_summary(p) for p in (policy.projects if policy else ())],
    }
    if include_projects:
        result["project_usage"] = _project_usage(by_project, activity, finished, per_project, rate)
        pending = sum(finished.values())
        result["finished_compute_held_usd"] = dollars(pending)
        result["active_compute_held_usd"] = dollars(held - pending - by_kind["inference"][0])
        if archive.get("archive_accounting_unavailable"):
            for item in result["project_usage"]:
                del item["archive_bytes"], item["archive_reserve_usd"]
    if history:
        result["history"] = [
            {
                "revision": r["revision"],
                "changed_at": r["changed_at"],
                "actor": r["actor"],
                "policy": json.loads(r["policy"]),
            }
            for r in db.execute(
                "SELECT * FROM workspace_budget_versions ORDER BY revision DESC LIMIT 10"
            )
        ]
    return result


def _available(item):
    return micro(Decimal(item["available_usd"]))


def current_limits(db) -> tuple[int | None, dict[str, int]]:
    """Monthly balances in microdollars. An unset policy adds no restrictions."""
    if not _latest(db):
        return None, {}
    summary = snapshot(db)
    return _available(summary), {p["project"]: _available(p) for p in summary["projects"]}


def notice(store):
    with store.connection() as db:
        db.execute("BEGIN")
        if not _latest(db):
            return {}
        info = snapshot(db)
        warnings = [row for row in [info, *info["projects"]] if row["status"] != "ok"]
        if not warnings:
            return {}
        top = min(warnings, key=_available)
        return {
            "budget_alert": {
                "status": top["status"],
                "available_usd": top["available_usd"],
                "project": top.get("project"),
                "next_reset": info["next_reset"],
                "other_alerts": len(warnings) - 1,
            }
        }


def archive_allowance(db, size):
    """A stable upper bound for a reviewed run, unaffected by other projects' rounding."""
    if size and (row := _latest(db)):
        rate = Policy.model_validate_json(row["policy"]).archive_usd_per_gib_month
        return archive_budget.price(size, rate)
    return 0


def require_funds(db, required: dict[str, int], *, archive_bytes=0):
    """Call under the caller's write lock before dispatch. Also safe in previews."""
    for issue in funding_blocks(db, required, archive_bytes=archive_bytes):
        raise issue


def funding_blocks(db, required: dict[str, int], *, archive_bytes=0):
    """Check all applicable caps once. Admission stops at the first failure."""
    if not _latest(db):
        return
    summary = snapshot(db)

    def increase(scope):
        # Round the whole scope once, exactly as the post-admission snapshot will.
        rate = summary.get("archive_usd_per_gib_month")
        if not rate or not archive_bytes:
            return 0
        before = scope["archive_bytes"]
        return archive_budget.price(before + archive_bytes, rate) - archive_budget.price(
            before, rate
        )

    if archive_bytes and len(required) != 1:
        raise Conflict("A new archive must belong to one project")
    total = sum(required.values()) + increase(summary)
    if total > _available(summary):
        yield BudgetExceeded(
            "workspace", _available(summary), total, over_limit_usd=summary["over_limit_usd"]
        )
    for project in summary["projects"]:
        if project["project"] not in required:
            continue
        amount = required[project["project"]] + increase(project)
        if amount > _available(project):
            yield BudgetExceeded(
                "project", _available(project), amount, over_limit_usd=project["over_limit_usd"]
            )


def _with_compute(db, report, managed):
    """Keep the active profile separate. Its lifetime costs overlap the monthly ledger."""
    if isinstance(managed, OperatorBudget):
        journal, profile = managed
    elif managed is not None and managed.profile and not managed.placement_blocked():
        journal, profile = managed.journal, managed.profile
    else:
        return report
    allowance, holds = journal.capacity_with_holds(db, profile)
    report["compute_profile"] = {
        "name": profile.name,
        "project": profile.project,
        "limit_usd": allowance["limit_usd"],
        "available_usd": allowance["available_usd"],
        "recorded_charges_usd": allowance["recorded_charges_usd"],
        "held_usd": allowance["held_usd"],
        "finished_held_usd": holds["finished"]["total_usd"],
    }
    if profile.customer_cloud:
        # A same-name replacement must not inherit another account's balance.
        digest = journal.profile(db, profile, register=False)
        report["compute_profile"].update(
            customer_compute=profile.customer_cloud.summary(),
            execution=profile.compute.backend,
            profile_sha256=digest,
        )
    return report


def read(store, *, history=False, include_projects=False, managed=None):
    with store.connection() as db:
        db.execute("BEGIN")
        report = snapshot(
            db, history=history, include_archives=True, include_projects=include_projects
        )
        return _with_compute(db, report, managed) if include_projects else report


def preview(store, reset_day, *, include_projects=False):
    """Amounts already committed in the proposed period, without writing a policy."""
    with store.connection() as db:
        db.execute("BEGIN")
        info = snapshot(
            db, preview_day=reset_day, include_archives=True, include_projects=include_projects
        )
    keys = ("revision", "reset_day", "period_start", "next_reset", "held_usd", "recorded_usd")
    if info.get("archive_bytes"):
        keys += ("archive_bytes",)
    if include_projects:
        keys += ("project_usage",)
        if info.get("archive_accounting_unavailable"):
            keys += ("archive_accounting_unavailable",)
    return {key: info[key] for key in keys}


def save(store, change: Change, actor: str, *, managed=None, authorize=None):
    policy = change.model_dump(mode="json", include=set(Policy.model_fields))
    with store.connection() as db:
        db.execute("BEGIN IMMEDIATE")
        if authorize is not None:
            authorize(db)
        row = _latest(db)
        current = row["revision"] if row else 0
        if change.expected_revision != current:
            raise Conflict("This budget changed. Reload Budgets before saving again.")
        if (
            row
            and "archive_usd_per_gib_month" not in change.model_fields_set
            and json.loads(row["policy"]).get("archive_usd_per_gib_month")
        ):
            raise Conflict("Include the current archive rate or explicitly set it to null.")
        # Check the reviewed destination in the same transaction as the revision.
        # Keep both concurrency checks out of the persisted policy and audit history.
        compute = _with_compute(db, {}, managed)
        if "expected_profile_sha256" in change.model_fields_set and (
            compute.get("compute_profile", {}).get("profile_sha256")
            != change.expected_profile_sha256
        ):
            raise Conflict("Compute profile changed. Reload Budgets before saving again.")
        stamp = utc_now()
        at = stamp.date()
        start, _ = _edit_period(row, change.reset_day, at)
        db.execute(
            "INSERT INTO workspace_budget_versions(changed_at,actor,period_start,reset_day,policy) "
            "VALUES(?,?,?,?,?)",
            (stamp.isoformat(), actor, start.isoformat(), change.reset_day, json.dumps(policy)),
        )
        report = snapshot(db, history=True, at=at, include_archives=True, include_projects=True)
        return report | compute
