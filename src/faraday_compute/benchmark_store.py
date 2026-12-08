"""A local request journal, including unknown outcomes after an interrupted process."""

import json
import uuid

from .benchmark import summarize_requests
from .config import Settings
from .learning import LearningService
from .store import Conflict, now


class BenchmarkService:
    def __init__(self, settings: Settings):
        self.learning = LearningService(settings)  # Enforce the existing tenant owner boundary.
        self.store = self.learning.store
        with self.store.connection() as db:
            db.executescript("""
                CREATE TABLE IF NOT EXISTS load_runs (
                    id TEXT PRIMARY KEY, status TEXT NOT NULL, body TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS load_requests (
                    run_id TEXT NOT NULL, sequence INTEGER NOT NULL,
                    settled INTEGER NOT NULL, body TEXT NOT NULL,
                    PRIMARY KEY(run_id, sequence)
                );
            """)

    def recorder(self, capability_id: str):
        capability = self.learning.capability(capability_id)
        run_id = uuid.uuid4().hex

        def record(event, value):
            with self.store.connection() as db:
                db.execute("BEGIN IMMEDIATE")
                if event == "started":
                    if value["plan"]["capability_digest"] != capability["digest"]:
                        raise Conflict("Load plan belongs to another lesson set")
                    body = {
                        **value,
                        "id": run_id,
                        "capability_id": capability_id,
                        "created_at": now(),
                    }
                    body.pop("requests")
                    db.execute(
                        "INSERT INTO load_runs VALUES (?, 'incomplete', ?)",
                        (run_id, json.dumps(body)),
                    )
                    self.learning._event(
                        db,
                        capability_id,
                        "load_started",
                        {"run_id": run_id, "plan_digest": value["plan"]["plan_digest"]},
                    )
                    return
                existing = db.execute("SELECT * FROM load_runs WHERE id=?", (run_id,)).fetchone()
                if existing is None or existing["status"] != "incomplete":
                    raise Conflict("Load run is missing or already finalized")
                if event == "scheduled":
                    db.execute(
                        "INSERT INTO load_requests VALUES (?, ?, 0, ?)",
                        (run_id, value["sequence"], json.dumps(value)),
                    )
                elif event == "result":
                    changed = db.execute(
                        "UPDATE load_requests SET settled=1, body=? "
                        "WHERE run_id=? AND sequence=? AND settled=0",
                        (json.dumps(value), run_id, value["sequence"]),
                    )
                    if changed.rowcount != 1:
                        raise Conflict("Load request is missing or already settled")
                elif event in ("batch", "finished"):
                    body = json.loads(existing["body"])
                    if event == "batch":
                        body["batches"].append(value)
                    else:
                        body.update({k: v for k, v in value.items() if k != "requests"})
                        body["finished_at"] = now()
                        self.learning._event(
                            db,
                            capability_id,
                            "load_finished",
                            {"run_id": run_id, "status": value["status"]},
                        )
                    db.execute(
                        "UPDATE load_runs SET status=?, body=? WHERE id=?",
                        (body["status"], json.dumps(body), run_id),
                    )
                else:
                    raise ValueError("Unknown load journal event")

        return run_id, record

    def get(self, run_id: str) -> dict:
        with self.store.connection() as db:
            db.execute("BEGIN")
            run = db.execute("SELECT body FROM load_runs WHERE id=?", (run_id,)).fetchone()
            if run is None:
                raise KeyError(run_id)
            rows = db.execute(
                "SELECT body FROM load_requests WHERE run_id=? ORDER BY sequence", (run_id,)
            ).fetchall()
        report = json.loads(run["body"])
        report["requests"] = [json.loads(row["body"]) for row in rows]
        # A hard stop may leave settled requests without a completed batch event.
        # Surface that batch, but do not invent its elapsed time or throughput.
        recorded = {batch["id"] for batch in report["batches"]}
        for batch in report["plan"]["batches"]:
            batch_rows = [r for r in report["requests"] if r["batch_id"] == batch["id"]]
            if batch["id"] not in recorded and batch_rows:
                report["batches"].append(
                    {
                        **batch,
                        "summary": summarize_requests(batch_rows),
                        "elapsed_seconds": None,
                        "completed_per_second": None,
                        "accepted_per_second": None,
                        "complete": False,
                    }
                )
        report["summary"] = summarize_requests(report["requests"])
        for phase in ("measured", "warmup"):
            report[phase] = summarize_requests(
                [r for r in report["requests"] if r["phase"] == phase]
            )
        return report

    def list(self) -> list[dict]:
        with self.store.connection() as db:
            rows = db.execute("""
                SELECT r.body, COUNT(q.sequence) AS scheduled,
                       COALESCE(SUM(q.settled), 0) AS settled FROM load_runs r
                LEFT JOIN load_requests q ON r.id=q.run_id
                GROUP BY r.id ORDER BY r.rowid DESC LIMIT 200
            """).fetchall()
        items = []
        for row in rows:
            report = json.loads(row["body"])
            items.append(
                {
                    **{k: report[k] for k in ("id", "created_at", "status", "transport")},
                    "evidence_kind": report["plan"]["evidence_kind"],
                    "targets": len(report["plan"]["targets"]),
                    "concurrency": report["plan"]["load"]["concurrency"],
                    "planned": report["plan"]["requests_planned"],
                    "scheduled": row["scheduled"],
                    "settled": row["settled"],
                }
            )
        return items
