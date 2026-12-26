"""Workspace-scoped budget receipts. Never read provider operations or return billing keys."""

import json
from dataclasses import dataclass
from decimal import ROUND_CEILING, Decimal, InvalidOperation, localcontext
from itertools import batched
from typing import Annotated, Literal, get_args

from pydantic import AwareDatetime, Field, model_validator

from .db import DatabaseError, Row
from .inference_budget import dollars
from .learning_models import Contract, Name
from .ledger_pages import Amount, Amounts, Cursor, check_totals
from .managed_models import ManagedProfile
from .managed_store import TERMINAL, TRANSITIONS
from .source_data import encode, sha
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
    operator: Literal["go"] | None = Field(default=None, exclude_if=lambda v: v is None)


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
        for item in self.items:
            if self.profile and item.profile != self.profile:
                raise ValueError("Unexpected compute profile")
            if item.operator and item.kind != "training":
                raise ValueError("Unexpected order stage")
        return self


@dataclass(frozen=True, repr=False)
class _Receipt:
    item: Item
    run: dict | None  # Go orders have no Python run or managed operation.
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


def _outstanding(journal, db, query):
    # Ledger row IDs are the cursor across both operators. Never join a hold
    # to two runs, or infer ownership just from a matching profile name.
    rows = db.execute(
        """
        SELECT h.rowid AS cursor, h.*, r.id AS managed, o.id AS ordered,
               COALESCE(r.profile, o.plan->>'profile') AS profile,
               o.plan->'binding'->>'tenant' AS order_tenant,
               COALESCE(r.phase, o.phase) AS phase,
               CASE WHEN o.id IS NULL THEN json_type(r.body,'$.result.cleanup_complete')='true'
                    ELSE o.result->'cleanup_complete'='true'::jsonb END AS cleaned,
               COALESCE(json_extract(p.body,'$.project'), o.project) AS project
        FROM managed_compute_holds h
        LEFT JOIN managed_runs r ON r.id=h.run_id
        LEFT JOIN run_orders o ON o.id=h.run_id
        LEFT JOIN managed_profiles p ON p.name=r.profile AND p.tenant=r.tenant
        WHERE h.held_micro!=0 AND
              (r.tenant=? OR o.plan->'binding'->>'tenant'=?
               OR (r.id IS NULL AND NULLIF(o.plan->'binding'->>'tenant','') IS NULL))
          AND (?::text IS NULL OR COALESCE(r.profile, o.plan->>'profile')=?)
        ORDER BY h.rowid
        """,
        (journal.tenant, journal.tenant, query.profile, query.profile),
    )
    for row in rows:
        if (
            not row["project"]
            or not row["profile"]
            or (row["managed"] and row["ordered"])
            or (
                row["ordered"]
                and (row["order_tenant"] != journal.tenant or row["stage"] != "training")
            )
            or (row["phase"] not in TERMINAL and row["phase"] not in TRANSITIONS)
        ):
            raise ValueError()
        if query.project and query.project != row["project"]:
            continue
        check_hold(row)
        yield row, hold_status(row["phase"], bool(row["cleaned"]))


def _order_amount(value):
    # Match budget.CeilMicro, including sub-microdollar stage estimates.
    if not isinstance(value, str):
        raise ValueError("Invalid training reservation")
    try:
        amount = Decimal(value)
        if not amount.is_finite() or not 0 < amount <= 1_000_000:
            raise ValueError()
        with localcontext() as ctx:
            ctx.prec = max(ctx.prec, len(value))
            return max(1, int((amount * 1_000_000).to_integral_value(rounding=ROUND_CEILING)))
    except InvalidOperation:
        raise ValueError("Invalid training reservation") from None


def _orders(journal, db, identifiers):
    if not identifiers:
        return {}
    marks = ",".join("?" for _ in identifiers)
    rows = db.execute(
        f"""SELECT o.id, o.created_at, o.plan::text AS plan, o.plan_digest, p.body, p.digest
            FROM run_orders o JOIN managed_profiles p ON p.name=o.plan->>'profile'
            WHERE p.tenant=? AND o.plan->'binding'->>'tenant'=? AND o.id IN ({marks})""",
        (journal.tenant, journal.tenant, *identifiers),
    )
    return {r["id"]: r for r in rows}


def _order_receipt(journal, order, row, status):
    plan = json.loads(order["plan"])
    binding = plan["binding"]
    profile = journal._decode_profile(
        order, {"profile": row["profile"], "profile_digest": binding["profile_sha256"]}
    )
    targets = {
        "aws-sagemaker": "sagemaker",
        "kubernetes": "kubernetes",
        "local-qualification": "local",
    }
    if (
        sha(encode(plan)) != order["plan_digest"]
        or binding["tenant"] != journal.tenant
        or plan["project"] != row["project"]
        or profile.project != row["project"]
        or plan["target"] != targets[profile.compute.backend]
        or _order_amount(plan["max_training_usd"]) != row["reserved_micro"]
    ):
        raise ValueError("Inconsistent training order")
    item = Item(
        run_id=order["id"],
        project=profile.project,
        profile=profile.name,
        kind="training",
        status=status,
        created_at=order["created_at"],
        held_usd=dollars(row["held_micro"]),
        operator="go",
    )
    return _Receipt(item, None, profile, row)


def _receipts(journal, db, selected):
    runs = journal.runs_with_profiles(db, (row["managed"] for row, _ in selected if row["managed"]))
    orders = _orders(journal, db, [row["ordered"] for row, _ in selected if row["ordered"]])
    for row, status in selected:
        if row["ordered"]:
            yield _order_receipt(journal, orders[row["ordered"]], row, status)
        else:
            run, profile = runs[row["managed"]]
            yield _Receipt(_item(run, profile, row, status), run, profile, row)


def all_receipts(journal, db, profile):
    for selected in batched(_outstanding(journal, db, Query(profile=profile)), 50):
        yield from _receipts(journal, db, selected)


def read_page(journal, db, query):
    return read_snapshot(journal, db, query)[0]


def read_snapshot(journal, db, query) -> tuple[Page, list[_Receipt]]:
    """Check full receipts only on the requested page, in the original snapshot."""
    counts = dict.fromkeys(get_args(Status), 0)
    amounts = counts.copy()
    selected = []
    last = next_after = None
    for row, status in _outstanding(journal, db, query):
        counts[status] += 1
        amounts[status] += row["held_micro"]
        if row["cursor"] <= query.after or (query.status and status != query.status):
            continue
        if len(selected) == query.limit:
            next_after = last
            continue
        selected.append((row, status))
        last = row["cursor"]
    receipts = list(_receipts(journal, db, selected))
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
    except (Conflict, KeyError, ValueError, TypeError, AttributeError, DatabaseError) as exc:
        raise Conflict(
            "Cannot confirm compute holds. Ask the operator to review the ledger."
        ) from exc
