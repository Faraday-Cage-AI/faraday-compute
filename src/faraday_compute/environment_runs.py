"""Single-host comparison worker with durable admission and stop boundaries.

One local block filesystem, one worker lock, no automatic recovery dispatch.
The request journal and inference ledger remain the evidence for possible charges.
"""

import fcntl
import json
import logging
import os
import stat
import uuid
from threading import Event, Lock, Thread

from .environment_models import EnvironmentBenchmark
from .store import Conflict, now

logger = logging.getLogger(__name__)
ACTIVE = ("queued", "running", "stopping")
MAX_ACTIVE = 4


def execution(store, identifier, db=None):
    if db is None:
        with store.connection() as connection:
            return execution(store, identifier, connection)
    if not db.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name='environment_runs'"
    ).fetchone():
        return None  # Historical synchronous runs have no managed worker ownership.
    row = db.execute("SELECT state,body FROM environment_runs WHERE id=?", (identifier,)).fetchone()
    return {**json.loads(row["body"]), "state": row["state"]} if row else None


class ComparisonRuns:
    def __init__(self, service):
        self.service = service
        self.store = service.store
        self.owner = uuid.uuid4().hex
        self._guard = Lock()
        self._stop, self._wake = Event(), Event()
        self._thread = None
        self._fd = None
        self._error = None
        with self.store.connection() as db:
            db.execute(
                "CREATE TABLE IF NOT EXISTS environment_runs "
                "(id TEXT PRIMARY KEY, state TEXT NOT NULL, "
                "owner TEXT NOT NULL, body TEXT NOT NULL)"
            )
            db.execute(
                "CREATE INDEX IF NOT EXISTS environment_run_state ON environment_runs(state)"
            )

    @staticmethod
    def _event(body, action, actor):
        body["events"].append({"at": now(), "action": action, "actor": actor})

    def start(self):
        with self._guard:
            if self._thread and self._thread.is_alive():
                return
            fd = os.open(
                self.store.path.parent / ".environment-runs.lock",
                os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW,
                0o600,
            )
            try:
                if not stat.S_ISREG(os.fstat(fd).st_mode):
                    raise ValueError("Comparison worker needs a regular local lock file")
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                self._fd = fd
                # Acquiring the lifetime lock proves the previous worker is gone.
                # Saved work is never replayed on startup, even if it was only queued.
                with self.store.connection() as db:
                    db.execute("BEGIN IMMEDIATE")
                    rows = db.execute(
                        "SELECT id FROM environment_runs "
                        "WHERE state IN ('queued','running','stopping')"
                    ).fetchall()
                    for row in rows:
                        self._terminal(db, row["id"], "interrupted", "operator_restarted")
            except BaseException:
                self._fd = None
                os.close(fd)
                raise
            self._stop.clear()
            self._error = None
            self._thread = Thread(
                target=self._loop, name="faraday-workflow-comparisons", daemon=True
            )
            try:
                self._thread.start()
            except BaseException:
                self._fd = None
                os.close(fd)
                raise

    def status(self):
        with self._guard:
            running = bool(self._thread and self._thread.is_alive() and not self._stop.is_set())
            error = self._error
        with self.store.connection() as db:
            counts = {
                r["state"]: r["count"]
                for r in db.execute(
                    "SELECT state,COUNT(*) AS count FROM environment_runs "
                    "WHERE state IN ('queued','running','stopping') GROUP BY state"
                )
            }
        return {
            "running": running,
            "last_error": error,
            "active": sum(counts.values()),
            "queued": counts.get("queued", 0),
            "max_active": MAX_ACTIVE,
            "concurrency": 1,
            "automatic_restart": False,
        }

    def submit(self, identifier, spec, approved_plan, run_id, actor):
        run_id = str(uuid.UUID(run_id))
        plan = self.service.plan(identifier, spec)
        if plan["approval_digest"] != approved_plan:
            raise Conflict("Comparison choices changed; preview and approve them again")
        if plan["blockers"]:
            raise Conflict("Resolve the comparison preview blockers before submitting")
        report = self.service.new_report(plan, run_id)
        report["status"] = "queued"
        body = {
            "submitted_at": now(),
            "submitted_by": actor,
            "approved_plan": approved_plan,
            "started_at": None,
            "finished_at": None,
            "stop_requested_at": None,
            "stop_requested_by": None,
            "reason": None,
            "events": [],
        }
        self._event(body, "submitted", actor)
        with self._guard:
            if (
                not self._thread
                or not self._thread.is_alive()
                or self._stop.is_set()
                or self._error
            ):
                raise Conflict("The comparison worker is unavailable; no run was submitted")
            with self.store.connection() as db:
                db.execute("BEGIN IMMEDIATE")
                if db.execute(
                    "SELECT 1 FROM environment_benchmarks WHERE id=?", (run_id,)
                ).fetchone():
                    raise Conflict("Comparison ID already used; open its saved report")
                count = db.execute(
                    "SELECT COUNT(*) FROM environment_runs "
                    "WHERE state IN ('queued','running','stopping')"
                ).fetchone()[0]
                if count >= MAX_ACTIVE:
                    raise Conflict(
                        "Four comparisons are already active or queued; wait or stop one"
                    )
                self.service._save(report, db)
                db.execute(
                    "INSERT INTO environment_runs VALUES (?,?,?,?)",
                    (run_id, "queued", self.owner, json.dumps(body)),
                )
        self._wake.set()
        return self.service.report(run_id)

    def stop(self, run_id, actor="local-operator"):
        with self.store.connection() as db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute(
                "SELECT state,body FROM environment_runs WHERE id=?", (run_id,)
            ).fetchone()
            if not row:
                raise Conflict("This report has no managed worker; inspect its original runner")
            body = json.loads(row["body"])
            if row["state"] in ACTIVE and not body["stop_requested_at"]:
                body["stop_requested_at"], body["stop_requested_by"] = now(), actor
                self._event(body, "stop_requested", actor)
                db.execute(
                    "UPDATE environment_runs SET state='stopping',body=? WHERE id=?",
                    (json.dumps(body), run_id),
                )
                if row["state"] == "queued":
                    self._terminal(db, run_id, "cancelled", "stopped_before_start")
        self._wake.set()
        return self.service.report(run_id)

    def authorize(self, db, run_id):
        row = db.execute(
            "SELECT state,owner,body FROM environment_runs WHERE id=?", (run_id,)
        ).fetchone()
        return bool(
            row
            and row["owner"] == self.owner
            and row["state"] == "running"
            and not json.loads(row["body"])["stop_requested_at"]
            and not self._stop.is_set()
        )

    def _claim(self):
        with self.store.connection() as db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute(
                "SELECT id,body FROM environment_runs WHERE state='queued' AND owner=? "
                "ORDER BY rowid LIMIT 1",
                (self.owner,),
            ).fetchone()
            if row is None or self._stop.is_set():
                return None
            body = json.loads(row["body"])
            body["started_at"] = now()
            self._event(body, "started", "comparison-worker")
            db.execute(
                "UPDATE environment_runs SET state='running',body=? WHERE id=?",
                (json.dumps(body), row["id"]),
            )
            raw = db.execute(
                "SELECT body FROM environment_benchmarks WHERE id=?", (row["id"],)
            ).fetchone()
            return json.loads(raw["body"])

    def _terminal(self, db, run_id, state, reason=None):
        row = db.execute("SELECT body FROM environment_runs WHERE id=?", (run_id,)).fetchone()
        body = json.loads(row["body"])
        body["finished_at"], body["reason"] = now(), reason
        self._event(body, state, "comparison-worker")
        db.execute(
            "UPDATE environment_runs SET state=?,body=? WHERE id=?",
            (state, json.dumps(body), run_id),
        )
        raw = db.execute("SELECT body FROM environment_benchmarks WHERE id=?", (run_id,)).fetchone()
        report = json.loads(raw["body"])
        report["status"], report["finished_at"] = state, body["finished_at"]
        for case in report["cases"]:
            if case["status"] in ("pending", "running"):
                case["status"], case["passed"] = state, False
                case["usage_complete"], case["estimated_token_cost_usd"] = False, None
        self.service._save(report, db)

    def _execute(self, report):
        state, reason = "failed", "runner_error"
        try:
            result = self.service.run(
                report["plan"]["environment_id"],
                EnvironmentBenchmark.model_validate(report["plan"]["spec"]),
                prepared=report,
                authorize=self.authorize,
            )
            # The report's execution overlay is still running until this transaction.
            state = (
                "cancelled" if result.get("stop_reason") == "stop_requested" else result["status"]
            )
            reason = result.get("stop_reason")
        except (ValueError, KeyError):
            state, reason = "blocked", "preflight_changed"
        except Exception:
            # Never retain exception text, prompts, tool results or provider bodies.
            logger.warning("Workflow comparison stopped after a runner error")
        with self.store.connection() as db:
            db.execute("BEGIN IMMEDIATE")
            self._terminal(db, report["id"], state, reason)

    def _loop(self):
        try:
            while not self._stop.is_set():
                self._wake.clear()
                report = self._claim()
                if report is None:
                    self._wake.wait(1)
                    continue
                self._execute(report)
        except Exception:
            self._error = "worker_storage_or_state_failure"
            self._stop.set()
            logger.warning("Comparison worker stopped; inspect saved reports before restarting")
        finally:
            fd, self._fd = self._fd, None
            if fd is not None:
                os.close(fd)

    def close(self, timeout=5):
        with self._guard:
            if not self._thread or not self._thread.is_alive():
                return True
            self._stop.set()
            with self.store.connection() as db:
                db.execute("BEGIN IMMEDIATE")
                rows = db.execute(
                    "SELECT id,state,body FROM environment_runs WHERE owner=? "
                    "AND state IN ('queued','running','stopping')",
                    (self.owner,),
                ).fetchall()
                for row in rows:
                    if row["state"] == "queued":
                        self._terminal(db, row["id"], "cancelled", "operator_shutdown")
                    else:
                        body = json.loads(row["body"])
                        if not body["stop_requested_at"]:
                            body["stop_requested_at"] = now()
                            body["stop_requested_by"] = "operator-shutdown"
                            self._event(body, "stop_requested", "operator-shutdown")
                        db.execute(
                            "UPDATE environment_runs SET state='stopping',body=? WHERE id=?",
                            (json.dumps(body), row["id"]),
                        )
        self._wake.set()
        self._thread.join(timeout=timeout)
        # Keep the lock until the thread actually exits. Never start a second worker
        # over an in-flight call; process termination leaves a recoverable journal.
        return not self._thread.is_alive()
