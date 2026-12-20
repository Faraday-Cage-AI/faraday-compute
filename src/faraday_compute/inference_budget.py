"""Local admission accounting. Holds are never released on a token estimate."""

from __future__ import annotations

import json
import sqlite3
from decimal import ROUND_CEILING, Decimal
from typing import Annotated

from pydantic import Field, model_validator

from . import inference_daily
from .inference_models import InferenceError
from .learning_models import Contract, Name
from .portable_runtime import content_digest
from .store import Conflict, now

# Persist integer microdollars, never binary floats. JSON uses decimal strings.
USD = Annotated[Decimal, Field(ge=0, le=1_000_000_000, decimal_places=6, allow_inf_nan=False)]
Reference = Annotated[str, Field(min_length=1, max_length=500)]


def micro(value: Decimal) -> int:
    return int(value * 1_000_000)


def dollars(value: int) -> str:
    return format(Decimal(value) / 1_000_000, ".6f")


class InferenceBudget(Contract):
    name: Name
    project: Name
    max_usd: USD
    reserve_per_request_usd: USD
    max_concurrency: Annotated[int, Field(ge=1, le=128)] = 4
    approval_ref: Reference

    @model_validator(mode="after")
    def positive_allowance(self):
        if not 0 < self.reserve_per_request_usd <= self.max_usd <= 1_000_000:
            raise ValueError("Use a positive reservation within a budget of at most USD 1,000,000")
        return self


class ReconcileCharge(Contract):
    charge_usd: USD
    evidence_ref: Reference
    expected_revision: Annotated[int, Field(ge=0, le=2_147_483_647)]


class BudgetState(Contract):
    enabled: bool
    reason: Reference


class BudgetBinding(Contract):
    budget: Name


def ledger_totals(db, identifier, *, application=False):
    """Count actual receipts in this snapshot. No process-local counters or floating sums."""
    if not application and inference_daily.ready(db):
        return inference_daily.usage(db, identifier)
    if application:
        source = (
            "FROM inference_credential_requests c "
            "LEFT JOIN inference_requests r ON r.id=c.request_id "
            "LEFT JOIN inference_budget_reservations b ON b.request_id=c.request_id "
            "WHERE c.credential_id=?"
        )
    else:
        source = (
            "FROM inference_budget_reservations b "
            "LEFT JOIN inference_requests r ON r.id=b.request_id WHERE b.budget=?"
        )
    args = (str(identifier),)
    try:
        return db.execute(
            """SELECT COUNT(*) AS requests,
                      COUNT(*) FILTER (WHERE r.status='pending') AS pending,
                      COUNT(*) FILTER (WHERE b.estimated_usd IS NULL) AS unknown_estimates,
                      COUNT(*) FILTER (WHERE r.status IS NULL OR b.held_micro IS NULL) AS missing,
                      COALESCE(SUM(b.review_required), 0) AS reviews,
                      COALESCE(SUM(b.held_micro), 0) AS held,
                      COALESCE(SUM(b.charge_micro), 0) AS charged """
            + source,
            args,
        ).fetchone()
    except sqlite3.OperationalError as exc:
        if str(exc) != "integer overflow":
            raise
    # Many large historical corrections can exceed SQLite's signed integer range.
    # Recompute using Python integers rather than rounding money with TOTAL().
    counts = dict(
        held=0, charged=0, requests=0, unknown_estimates=0, reviews=0, pending=0, missing=0
    )
    for entry in db.execute("SELECT b.*, r.status " + source, args):
        counts["held"] += entry["held_micro"] or 0
        counts["charged"] += entry["charge_micro"] or 0
        counts["requests"] += 1
        counts["unknown_estimates"] += entry["estimated_usd"] is None
        counts["reviews"] += entry["review_required"] or 0
        counts["pending"] += entry["status"] == "pending"
        counts["missing"] += entry["status"] is None or entry["held_micro"] is None
    return counts


class BudgetLedger:
    def __init__(self, store):
        self.store = store
        with store.connection() as db:
            db.executescript("""
                CREATE TABLE IF NOT EXISTS inference_budgets (
                    name TEXT PRIMARY KEY, enabled INTEGER NOT NULL, body TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS inference_budget_bindings (
                    endpoint TEXT PRIMARY KEY, budget TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS inference_budget_reservations (
                    request_id TEXT PRIMARY KEY, budget TEXT NOT NULL,
                    reserved_micro INTEGER NOT NULL, held_micro INTEGER NOT NULL,
                    charge_micro INTEGER, estimated_usd TEXT,
                    review_required INTEGER NOT NULL DEFAULT 0,
                    revision INTEGER NOT NULL DEFAULT 0
                );
                CREATE INDEX IF NOT EXISTS unsettled_request_holds
                    ON inference_budget_reservations(held_micro) WHERE held_micro > 0;
                CREATE INDEX IF NOT EXISTS inference_budget_requests
                    ON inference_budget_reservations(budget);
                CREATE TABLE IF NOT EXISTS inference_budget_events (
                    seq INTEGER PRIMARY KEY AUTOINCREMENT, budget TEXT NOT NULL,
                    request_id TEXT, at TEXT NOT NULL, action TEXT NOT NULL, detail TEXT NOT NULL
                );
                CREATE INDEX IF NOT EXISTS request_charge_dates
                    ON inference_budget_events(at, request_id) WHERE action='charge_reconciled';
            """)
            inference_daily.install(db)

    @staticmethod
    def event(db, budget, action, detail, request_id=None):
        db.execute(
            "INSERT INTO inference_budget_events(budget,request_id,at,action,detail) "
            "VALUES (?,?,?,?,?)",
            (budget, request_id, now(), action, json.dumps(detail)),
        )

    def create(self, config: InferenceBudget) -> dict:
        body = {"config": config.model_dump(mode="json"), "created_at": now()}
        body["digest"] = content_digest(body["config"])
        with self.store.connection() as db:
            db.execute("BEGIN IMMEDIATE")
            if db.execute(
                "SELECT 1 FROM inference_budgets WHERE name=?", (config.name,)
            ).fetchone():
                raise Conflict("Budget names and allowances are immutable. Review a new budget.")
            db.execute(
                "INSERT INTO inference_budgets VALUES (?,1,?)", (config.name, json.dumps(body))
            )
            self.event(db, config.name, "created", body)
        return self.get(config.name)

    @staticmethod
    def definition(db, name: str) -> dict:
        row = db.execute("SELECT * FROM inference_budgets WHERE name=?", (name,)).fetchone()
        if row is None:
            raise KeyError(name)
        body = json.loads(row["body"])
        if body["config"]["name"] != name or content_digest(body["config"]) != body["digest"]:
            raise Conflict("Budget configuration failed its integrity check")
        return {**body, "enabled": bool(row["enabled"])}

    @staticmethod
    def summary(db, name: str) -> dict:
        body = BudgetLedger.definition(db, name)
        config = InferenceBudget.model_validate(body["config"])
        counts = ledger_totals(db, name)
        if counts["missing"]:
            raise Conflict("Incomplete inference budget accounting")
        committed = counts["held"] + counts["charged"]
        available = max(0, micro(config.max_usd) - committed)
        return {
            **body,
            "held_usd": dollars(counts["held"]),
            "recorded_charges_usd": dollars(counts["charged"]),
            "available_usd": dollars(available),
            "over_limit_usd": dollars(max(0, committed - micro(config.max_usd))),
            "requests": counts["requests"],
            "unknown_estimates": counts["unknown_estimates"],
            "review_required": counts["reviews"],
            "pending": counts["pending"],
            "can_dispatch": body["enabled"]
            and available >= micro(config.reserve_per_request_usd)
            and counts["pending"] < config.max_concurrency,
        }

    def get(self, name: str) -> dict:
        with self.store.connection() as db:
            db.execute("BEGIN")
            return self.summary(db, name)

    def list(self) -> list[dict]:
        with self.store.connection() as db:
            db.execute("BEGIN")
            names = db.execute("SELECT name FROM inference_budgets ORDER BY rowid DESC").fetchall()
            return [self.summary(db, row["name"]) for row in names]

    def audit(self, name: str, after: int = 0) -> list[dict]:
        self.get(name)
        with self.store.connection() as db:
            rows = db.execute(
                "SELECT * FROM inference_budget_events WHERE budget=? AND seq>? "
                "ORDER BY seq LIMIT 200",
                (name, after),
            ).fetchall()
        return [{**dict(r), "detail": json.loads(r["detail"])} for r in rows]

    def held_requests(self, name: str, after: int = 0) -> dict:
        with self.store.connection() as db:
            db.execute("BEGIN")
            self.summary(db, name)
            rows = db.execute(
                "SELECT b.rowid AS cursor, r.body, r.id FROM inference_budget_reservations b "
                "JOIN inference_requests r ON r.id=b.request_id "
                "WHERE b.budget=? AND b.charge_micro IS NULL AND b.rowid>? "
                "ORDER BY b.rowid LIMIT 51",
                (name, after),
            ).fetchall()
            return {
                "items": [
                    {**json.loads(r["body"]), "budget": self.reservation(db, r["id"])}
                    for r in rows[:50]
                ],
                "next_cursor": rows[49]["cursor"] if len(rows) > 50 else None,
            }

    def bind(self, db, endpoint: str, budget: str):
        self.summary(db, budget)
        if db.execute(
            "SELECT 1 FROM inference_budget_bindings WHERE endpoint=?", (endpoint,)
        ).fetchone():
            raise Conflict("This endpoint already has an immutable budget binding")
        db.execute("INSERT INTO inference_budget_bindings VALUES (?,?)", (endpoint, budget))
        self.event(db, budget, "endpoint_bound", {"endpoint": endpoint})

    def for_endpoint(self, db, endpoint: str, *, usage=True) -> dict | None:
        row = db.execute(
            "SELECT budget FROM inference_budget_bindings WHERE endpoint=?",
            (endpoint,),
        ).fetchone()
        read = self.summary if usage else self.definition
        return read(db, row["budget"]) if row else None

    def reserve(self, db, budget: dict | None, request_ids: list[str]) -> dict:
        """Use only the profile read under the current admission write transaction."""
        if budget is None:
            raise InferenceError(
                403, "Attach a reviewed inference budget first.", code="missing_budget"
            )
        if not budget["enabled"]:
            raise InferenceError(
                403,
                "This inference budget is paused. Review charges before resuming.",
                code="budget_paused",
            )
        config = InferenceBudget.model_validate(budget["config"])
        if Decimal(budget["available_usd"]) < len(request_ids) * config.reserve_per_request_usd:
            raise InferenceError(
                429,
                "This budget has insufficient available funds for the next request hold.",
                code="budget_request_allowance",
            )
        if budget["pending"] + len(request_ids) > config.max_concurrency:
            raise InferenceError(
                429,
                "This budget is at its shared concurrency limit.",
                code="budget_busy",
            )
        held = micro(config.reserve_per_request_usd)
        db.executemany(
            "INSERT INTO inference_budget_reservations "
            "(request_id,budget,reserved_micro,held_micro) VALUES (?,?,?,?)",
            [(rid, config.name, held, held) for rid in request_ids],
        )
        detail = {"name": config.name, "digest": budget["digest"], "reserved_usd": dollars(held)}
        for request_id in request_ids:
            self.event(db, config.name, "reserved", detail, request_id)
        return detail

    def estimate(self, db, request_id: str, cost: Decimal | None):
        if cost is None:
            return
        row = db.execute(
            "SELECT * FROM inference_budget_reservations WHERE request_id=?",
            (request_id,),
        ).fetchone()
        if row is None:  # Historical requests have no budget accounting.
            return
        estimated = cost
        # Counts are bounded at 10**12 per field and rates at 10,000 USD/million.
        # Their largest possible estimate fits SQLite's signed 64-bit integer.
        exposure = int((estimated * 1_000_000).to_integral_value(rounding=ROUND_CEILING))
        overrun = exposure > row["reserved_micro"]
        db.execute(
            "UPDATE inference_budget_reservations SET estimated_usd=?, held_micro=?, "
            "review_required=? WHERE request_id=?",
            (str(estimated), max(row["held_micro"], exposure), overrun, request_id),
        )
        if overrun:
            db.execute("UPDATE inference_budgets SET enabled=0 WHERE name=?", (row["budget"],))
            self.event(
                db, row["budget"], "estimate_overrun", {"estimated_usd": str(estimated)}, request_id
            )

    @staticmethod
    def reservation(db, request_id: str) -> dict | None:
        row = db.execute(
            "SELECT * FROM inference_budget_reservations WHERE request_id=?",
            (request_id,),
        ).fetchone()
        if row is None:
            return None
        return {
            "name": row["budget"],
            "reserved_usd": dollars(row["reserved_micro"]),
            "held_usd": dollars(row["held_micro"]),
            "recorded_charge_usd": None
            if row["charge_micro"] is None
            else dollars(row["charge_micro"]),
            "estimated_usd": row["estimated_usd"],
            "review_required": bool(row["review_required"]),
            "revision": row["revision"],
        }

    def reconcile(self, request_id: str, charge: ReconcileCharge) -> dict:
        with self.store.connection() as db:
            inference_daily.begin_write(db)
            row = db.execute(
                "SELECT b.*, r.status FROM inference_budget_reservations b "
                "JOIN inference_requests r ON r.id=b.request_id WHERE request_id=?",
                (request_id,),
            ).fetchone()
            if row is None:
                raise KeyError(request_id)
            if row["status"] == "pending":
                raise Conflict(
                    "Check that the runner has stopped and acknowledge the unknown outcome first"
                )
            if row["revision"] != charge.expected_revision:
                raise Conflict(
                    "Charge revision changed. Reload the request before reconciling again."
                )
            before = self.reservation(db, request_id)
            amount = micro(charge.charge_usd)
            db.execute(
                "UPDATE inference_budget_reservations SET held_micro=0, charge_micro=?, "
                "review_required=0, revision=revision+1 WHERE request_id=?",
                (amount, request_id),
            )
            summary = self.summary(db, row["budget"])
            if amount > row["reserved_micro"] or Decimal(summary["over_limit_usd"]) > 0:
                db.execute("UPDATE inference_budgets SET enabled=0 WHERE name=?", (row["budget"],))
            self.event(
                db,
                row["budget"],
                "charge_reconciled",
                {
                    "before": before,
                    "after": self.reservation(db, request_id),
                    "evidence_ref": charge.evidence_ref,
                    "recorded_by": "operator",
                    "provider_verified": False,
                },
                request_id,
            )
            return self.reservation(db, request_id)

    def set_state(self, name: str, change: BudgetState) -> dict:
        with self.store.connection() as db:
            db.execute("BEGIN IMMEDIATE")
            current = self.summary(db, name)
            if change.enabled and (
                current["review_required"] or Decimal(current["over_limit_usd"]) > 0
            ):
                raise Conflict(
                    "Reconcile overrun requests and resolve the excess before resuming this budget"
                )
            db.execute(
                "UPDATE inference_budgets SET enabled=? WHERE name=?", (change.enabled, name)
            )
            self.event(
                db, name, "resumed" if change.enabled else "paused", {"reason": change.reason}
            )
            return self.summary(db, name)
