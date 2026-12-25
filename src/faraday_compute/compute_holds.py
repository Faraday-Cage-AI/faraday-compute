"""Workspace-scoped budget receipts. Never read provider operations or return billing keys."""

import sqlite3
from dataclasses import dataclass
from typing import Annotated, Literal, get_args

from pydantic import AwareDatetime, Field, model_validator

from .db import Row
from .inference_budget import dollars
from .learning_models import Contract, Name
from .ledger_pages import Amount, Amounts, Cursor, check_totals
from .managed_models import ManagedProfile
from .managed_store import TERMINAL, TRANSITIONS
from .store import Conflict

Status = Literal["active", "needs_cleanup", "needs_evidence"]


class Query(Contract):
    project: Name | None = None
    profile: Name | None = None
    status: Status | None = None
    after: Cursor = 0
    limit: Annotated[int, Field(ge=1, le=50)] = 20


class Item(Contract):
    run_id: str = Field(pattern="^[0-9a-f]{32}$")
    project: Name
    profile: Name
    kind: Literal["training", "serving", "evaluation"]
    status: Status
    created_at: AwareDatetime
    held_usd: Amount


class Page(Contract):
    project: Name | None
    profile: Name | None
    status: Status | None
    total: Amounts
    by_status: dict[Status, Amounts]
    items: list[Item] = Field(max_length=50)
    next_after: Cursor | None

    @model_validator(mode="after")
    def consistent(self):
        check_totals(self, Status)
        if self.profile and any(item.profile != self.profile for item in self.items):
            raise ValueError("Unexpected compute profile")
        return self


@dataclass(frozen=True, repr=False)
class _Receipt:
    item: Item
    run: dict
    profile: ManagedProfile
    hold: Row


def check_hold(row):
    stage, held = row["stage"], row["held_micro"]
    if (
        stage not in {"training", "serving"}
        or type(held) is not int
        or held < 0
        or held != row["reserved_micro"]
        or row["charge_micro"] is not None
        or row["revision"] != 0
    ):
        raise Conflict("Inconsistent compute hold")


def hold_status(phase, cleanup_complete):
    if phase not in TERMINAL:
        return "active"
    return "needs_evidence" if cleanup_complete is True else "needs_cleanup"


def _item(run, profile, row, status):
    if profile.project != row["project"]:
        raise ValueError()
    kind = row["stage"]
    # Match the activity table. An evaluation-only endpoint uses a serving reservation.
    if kind == "serving" and (run.get("serving_from") or {}).get("evaluation_only") is not None:
        kind = "evaluation"
    return Item(
        run_id=run["id"],
        project=profile.project,
        profile=profile.name,
        kind=kind,
        status=status,
        created_at=run["created_at"],
        held_usd=dollars(row["held_micro"]),
    )


def read_page(journal, db, query):
    return read_snapshot(journal, db, query)[0]


def read_snapshot(journal, db, query) -> tuple[Page, list[_Receipt]]:
    """Keep the private inputs alongside the public page for same-transaction checks."""
    # Count every outstanding stage, including earlier billing periods. Load and
    # validate full receipts only for this page, never the operator's ARN report.
    rows = db.execute(
        """
        SELECT h.rowid AS cursor, h.*, r.profile, r.phase,
               json_type(r.body,'$.result.cleanup_complete') AS cleaned,
               json_extract(p.body,'$.project') AS project
        FROM managed_compute_holds h
        JOIN managed_runs r ON r.id=h.run_id
        LEFT JOIN managed_profiles p ON p.name=r.profile AND p.tenant=r.tenant
        WHERE r.tenant=? AND h.held_micro!=0
          AND r.profile=COALESCE(?, r.profile)
        ORDER BY h.rowid
        """,
        (journal.tenant, query.profile),
    )
    counts = dict.fromkeys(get_args(Status), 0)
    amounts = counts.copy()
    selected = []
    last = next_after = None
    for row in rows:
        if not row["project"] or (row["phase"] not in TERMINAL and row["phase"] not in TRANSITIONS):
            raise ValueError()
        if query.project and query.project != row["project"]:
            continue
        check_hold(row)
        status = hold_status(row["phase"], row["cleaned"] == "true")
        counts[status] += 1
        amounts[status] += row["held_micro"]
        if row["cursor"] <= query.after or (query.status and status != query.status):
            continue
        if len(selected) == query.limit:
            next_after = last
            continue
        selected.append((row, status))
        last = row["cursor"]
    runs = journal.runs_with_profiles(db, (row["run_id"] for row, _ in selected))
    receipts = []
    for row, status in selected:
        run, profile = runs[row["run_id"]]
        receipts.append(_Receipt(_item(run, profile, row, status), run, profile, row))
    page = Page(
        project=query.project,
        profile=query.profile,
        status=query.status,
        total=Amounts(count=sum(counts.values()), held_usd=dollars(sum(amounts.values()))),
        by_status={s: Amounts(count=counts[s], held_usd=dollars(amounts[s])) for s in counts},
        items=[receipt.item for receipt in receipts],
        next_after=next_after,
    )
    return page, receipts


def read(journal, query: Query):
    try:
        with journal.store.connection() as db:
            db.execute("BEGIN")
            return read_page(journal, db, query)
    except (Conflict, KeyError, ValueError, TypeError, AttributeError, sqlite3.Error) as exc:
        raise Conflict(
            "Cannot confirm compute holds. Ask the operator to review the ledger."
        ) from exc
