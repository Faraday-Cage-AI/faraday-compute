from __future__ import annotations

import json
from contextlib import contextmanager
from datetime import UTC, datetime
from typing import Any

from .db import database


class Conflict(ValueError):
    pass


def now() -> str:
    return datetime.now(UTC).isoformat()


def record_download(db, tenant, kind, identifier, filename, actor):
    """Permission granted by the operator. This is not a delivery receipt."""
    db.execute(
        "INSERT INTO download_authorizations VALUES (?,?,?,?,?,?)",
        (tenant, kind, identifier, filename, actor, now()),
    )


class Store:
    """One workspace's durable state. State transitions and audit entries commit together."""

    def __init__(self, settings, *, schema: str | None = None, read_only=False):
        self.read_only = read_only
        if not read_only:
            # Artifacts still live under the data directory; only state moved to Postgres.
            settings.data_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
        self.database = database(settings.database_url)
        self.schema = schema or settings.database_schema

    @contextmanager
    def connection(self, *, timeout=10):
        with self.database.connect(self.schema, timeout=timeout, read_only=self.read_only) as db:
            yield db

    def lock(self, name: str):
        """A named lock held across transactions; raises ``LockBusy`` when taken."""
        return self.database.session_lock(self.schema, name)

    def create(self, plan: dict[str, Any]) -> dict[str, Any]:
        with self.connection() as db:
            self.insert(db, plan)
        return self.get(plan["id"])

    def insert(self, db, plan: dict[str, Any]):
        """Insert a plan and its audit in the caller's transaction."""
        db.execute("INSERT INTO plans VALUES (?, ?, ?)", (plan["id"], "draft", json.dumps(plan)))
        self._event(db, plan["id"], "planned", {"digest": plan["digest"]})

    def get(self, plan_id: str) -> dict[str, Any]:
        with self.connection() as db:
            row = db.execute("SELECT * FROM plans WHERE id = ?", (plan_id,)).fetchone()
        if not row:
            raise KeyError(plan_id)
        return {**json.loads(row["body"]), "status": row["status"]}

    def list(self) -> list[dict[str, Any]]:
        with self.connection() as db:
            rows = db.execute("SELECT * FROM plans ORDER BY rowid DESC LIMIT 200").fetchall()
        return [{**json.loads(r["body"]), "status": r["status"]} for r in rows]

    def transition(self, plan_id: str, expected: str, target: str, **detail: Any):
        with self.connection() as db:
            self.transition_in(db, plan_id, expected, target, **detail)
        return self.get(plan_id)

    def transition_in(self, db, plan_id, expected, target, **detail):
        result = db.execute(
            "UPDATE plans SET status = ? WHERE id = ? AND status = ?",
            (target, plan_id, expected),
        )
        if result.rowcount != 1:
            raise Conflict(f"Plan must be {expected}; refresh its state before retrying")
        self._event(db, plan_id, target, detail)

    def events(self, plan_id: str) -> list[dict[str, Any]]:
        self.get(plan_id)
        with self.connection() as db:
            rows = db.execute(
                "SELECT * FROM events WHERE plan_id = ? ORDER BY seq", (plan_id,)
            ).fetchall()
        return [{**dict(r), "detail": json.loads(r["detail"])} for r in rows]

    def report(self, plan_id: str) -> dict | None:
        with self.connection() as db:
            row = db.execute("SELECT body FROM reports WHERE plan_id = ?", (plan_id,)).fetchone()
        return json.loads(row["body"]) if row else None

    def save_report(self, plan_id: str, report: dict) -> dict:
        with self.connection() as db:
            inserted = db.execute(
                "INSERT INTO reports VALUES (?, ?) ON CONFLICT DO NOTHING",
                (plan_id, json.dumps(report)),
            )
            if inserted.rowcount:
                self._event(
                    db,
                    plan_id,
                    "report_collected",
                    {
                        "score": report["score"],
                        "gate_passed": report["gate_passed"],
                    },
                )
        return self.report(plan_id)

    @staticmethod
    def _event(db, plan_id: str, action: str, detail: dict):
        db.execute(
            "INSERT INTO events (plan_id, at, action, detail) VALUES (?, ?, ?, ?)",
            (plan_id, now(), action, json.dumps(detail)),
        )
