"""On-demand, read-only breakdown of the request holds counted in monthly budgets."""

import json
from typing import Annotated, Literal, get_args
from uuid import UUID

from pydantic import AwareDatetime, Field, model_validator

from .db import DatabaseError
from .inference_budget import BudgetLedger, InferenceBudget, dollars
from .learning_models import Contract, Name
from .store import Conflict

Outcome = Literal["pending", "completed", "failed", "unknown"]
Amount = Annotated[str, Field(pattern=r"^(0|[1-9][0-9]{0,24})\.[0-9]{6}$")]
Cursor = Annotated[int, Field(ge=0, le=2**53 - 1)]


class Query(Contract):
    project: Name | None = None
    status: Outcome | None = None
    after: Cursor = 0
    limit: int = Field(default=20, ge=1, le=50)


class Amounts(Contract):
    count: int = Field(strict=True, ge=0)
    held_usd: Amount


class Item(Contract):
    request_id: UUID
    project: Name
    budget: Name
    endpoint: Name
    status: Outcome
    started_at: AwareDatetime
    held_usd: Amount
    review_required: bool


class Page(Contract):
    project: Name | None
    status: Outcome | None
    total: Amounts
    by_status: dict[Outcome, Amounts]
    items: list[Item] = Field(max_length=50)
    next_after: Cursor | None

    @model_validator(mode="after")
    def consistent(self):
        if (
            set(self.by_status) != set(get_args(Outcome))
            or sum(v.count for v in self.by_status.values()) != self.total.count
            or sum(int(v.held_usd.replace(".", "")) for v in self.by_status.values())
            != int(self.total.held_usd.replace(".", ""))
            or any(
                (self.project and row.project != self.project)
                or (self.status and row.status != self.status)
                for row in self.items
            )
        ):
            raise ValueError("Inconsistent request holds")
        return self


def _summary(db, project):
    """Group across the entire scope, including older holds. Never load request bodies here."""
    counts = {kind: 0 for kind in get_args(Outcome)}
    amounts = counts.copy()
    projects = {}
    for name, status, n, units, fraction, invalid in db.execute(
        """
        SELECT h.budget, r.status, COUNT(*), SUM(h.held_micro / 1000000),
               SUM(h.held_micro % 1000000),
               bool_or(h.charge_micro IS NOT NULL)
        FROM inference_budget_reservations h
        LEFT JOIN inference_requests r ON r.id=h.request_id
        WHERE h.held_micro>0 GROUP BY h.budget, r.status
        """
    ):
        if invalid or status not in counts:
            raise ValueError()
        if name not in projects:
            config = BudgetLedger.definition(db, name)["config"]
            projects[name] = InferenceBudget.model_validate(config).project
        if not project or project == projects[name]:
            counts[status] += n
            amounts[status] += units * 1_000_000 + fraction
    return (
        projects,
        Amounts(count=sum(counts.values()), held_usd=dollars(sum(amounts.values()))),
        {s: Amounts(count=counts[s], held_usd=dollars(amounts[s])) for s in counts},
    )


def _item(row, projects):
    body = json.loads(row["body"])
    if any(body[key] != row[key] for key in ("id", "endpoint", "status")):
        raise ValueError()
    return Item(
        request_id=row["id"],
        project=projects[row["budget"]],
        budget=row["budget"],
        endpoint=row["endpoint"],
        status=row["status"],
        started_at=body["started_at"],
        held_usd=dollars(row["held_micro"]),
        review_required=row["review_required"],
    )


def read(store, query: Query):
    """The status filter applies to the page. Counts and money cover the whole project."""
    try:
        with store.connection() as db:
            db.execute("BEGIN")
            projects, total, by_status = _summary(db, query.project)
            # Avoid a second scan of settled receipts when a filter has no matches.
            if not (by_status[query.status] if query.status else total).count:
                return Page(
                    project=query.project,
                    status=query.status,
                    total=total,
                    by_status=by_status,
                    items=[],
                    next_after=None,
                )
            rows = db.execute(
                """
                SELECT h.rowid AS cursor,h.budget,h.held_micro,h.review_required,
                       r.id,r.endpoint,r.status,r.body
                FROM inference_budget_reservations h
                JOIN inference_requests r ON r.id=h.request_id
                WHERE h.held_micro>0 AND h.rowid>?
                  AND (?::text IS NULL OR r.status=?)
                  AND (?::text IS NULL OR h.budget IN (
                      SELECT name FROM inference_budgets
                      WHERE json_extract(body,'$.config.project')=?
                  ))
                ORDER BY h.rowid LIMIT ?
                """,
                (
                    query.after,
                    query.status,
                    query.status,
                    query.project,
                    query.project,
                    query.limit + 1,
                ),
            ).fetchall()
            return Page(
                project=query.project,
                status=query.status,
                total=total,
                by_status=by_status,
                items=[_item(r, projects) for r in rows[: query.limit]],
                next_after=rows[query.limit - 1]["cursor"] if len(rows) > query.limit else None,
            )
    except (KeyError, ValueError, TypeError, DatabaseError) as exc:
        raise Conflict(
            "Cannot confirm request holds. Ask the operator to review the ledger."
        ) from exc
