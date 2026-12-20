from __future__ import annotations

import json
import sqlite3
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path
from typing import Any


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
    """Single-host durable state. State transitions and audit entries commit together."""

    def __init__(self, directory: Path, *, read_only=False):
        self.path = directory / "state.sqlite3"
        self.read_only = read_only
        if read_only:
            return
        directory.mkdir(parents=True, exist_ok=True, mode=0o700)
        with self.connection() as db:
            db.execute("PRAGMA journal_mode=WAL")
            db.executescript("""
                CREATE TABLE IF NOT EXISTS workspace_budget_versions (
                    revision INTEGER PRIMARY KEY AUTOINCREMENT,
                    changed_at TEXT NOT NULL, actor TEXT NOT NULL,
                    period_start TEXT NOT NULL, reset_day INTEGER NOT NULL,
                    policy TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS download_authorizations (
                    tenant TEXT NOT NULL, kind TEXT NOT NULL, artifact_id TEXT NOT NULL,
                    filename TEXT NOT NULL, actor TEXT NOT NULL, authorized_at TEXT NOT NULL
                );
                CREATE INDEX IF NOT EXISTS download_source
                    ON download_authorizations(tenant, kind, artifact_id);
                CREATE TABLE IF NOT EXISTS withdrawn_uploads (
                    tenant TEXT NOT NULL, snapshot_id TEXT NOT NULL, dataset_id TEXT NOT NULL,
                    actor TEXT NOT NULL, withdrawn_at TEXT NOT NULL,
                    PRIMARY KEY(tenant, snapshot_id)
                );
                CREATE TABLE IF NOT EXISTS plans (
                    id TEXT PRIMARY KEY, status TEXT NOT NULL, body TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS events (
                    seq INTEGER PRIMARY KEY AUTOINCREMENT, plan_id TEXT NOT NULL,
                    at TEXT NOT NULL, action TEXT NOT NULL, detail TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS improvement_final_tests (
                    tenant TEXT NOT NULL, source_id TEXT PRIMARY KEY, test_sha256 TEXT NOT NULL,
                    run_id TEXT NOT NULL UNIQUE, test_id TEXT NOT NULL, actor TEXT NOT NULL,
                    started TEXT NOT NULL, body TEXT NOT NULL, UNIQUE (tenant, test_sha256)
                );
                CREATE TABLE IF NOT EXISTS reports (
                    plan_id TEXT PRIMARY KEY, body TEXT NOT NULL
                );
            """)
        self.path.chmod(0o600)

    @contextmanager
    def connection(self, *, timeout=10):
        if self.read_only:
            # Include committed WAL entries. Immutable mode could miss recent holds.
            db = sqlite3.connect(
                self.path.resolve().as_uri() + "?mode=ro", uri=True, timeout=timeout
            )
        else:
            db = sqlite3.connect(self.path, timeout=timeout)
        db.row_factory = sqlite3.Row
        try:
            with db:
                yield db
        finally:
            db.close()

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
                "INSERT OR IGNORE INTO reports VALUES (?, ?)", (plan_id, json.dumps(report))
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
