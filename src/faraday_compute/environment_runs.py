"""Single-host comparison worker with durable admission and stop boundaries.

One local block filesystem, one worker lock, no automatic recovery dispatch.
The request journal and inference ledger remain the evidence for possible charges.
"""

import json
import logging
import uuid
from contextlib import ExitStack
from threading import Event, Lock, Thread

from . import environment_resume
from .db import LockBusy
from .environment_checks import ComparisonAdmission, issue, preflight_issues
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
        "SELECT 1 FROM information_schema.tables "
        "WHERE table_schema=current_schema() AND table_name='environment_runs'"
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
        # Per-run secrets never enter the persisted plan, journal or task payload.
        self._pending_keys = {}
        self._stop, self._wake = Event(), Event()
        self._thread = None
        self._lease = None
        self._error = None

    @staticmethod
    def _event(body, action, actor):
        body["events"].append({"at": now(), "action": action, "actor": actor})

    def start(self):
        with self._guard:
            if self._thread and self._thread.is_alive():
                return
            lease = ExitStack()
            try:
                try:
                    lease.enter_context(self.store.lock("environment-runs"))
                except LockBusy:
                    raise BlockingIOError("Another comparison worker is running") from None
                self._lease = lease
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
                self._lease = None
                lease.close()
                raise
            self._stop.clear()
            self._error = None
            self._thread = Thread(
                target=self._loop, name="faraday-workflow-comparisons", daemon=True
            )
            try:
                self._thread.start()
            except BaseException:
                self._lease = None
                lease.close()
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
        active = sum(counts.values())
        return {
            "checked_at": now(),
            "running": running,
            "accepting": running and not error and active < MAX_ACTIVE,
            "available_slots": max(0, MAX_ACTIVE - active),
            "last_error": error,
            "active": sum(counts.values()),
            "queued": counts.get("queued", 0),
            "max_active": MAX_ACTIVE,
            "concurrency": 1,
            "automatic_restart": False,
        }

    def _check_worker(self, db, run_id):
        if not self._thread or not self._thread.is_alive() or self._stop.is_set() or self._error:
            raise ComparisonAdmission(run_id, issues=[issue("worker_unavailable")])
        count = db.execute(
            "SELECT COUNT(*) FROM environment_runs WHERE state IN ('queued','running','stopping')"
        ).fetchone()[0]
        if count >= MAX_ACTIVE:
            raise ComparisonAdmission(run_id, issues=[issue("queue_full")])

    def resume_plan(self, identifier, spec, run_id, *, retry=False, include_budget_details=False):
        with self.store.connection() as db:
            db.execute("BEGIN")
            plan, _, _ = environment_resume.preview(
                self.service,
                db,
                identifier,
                spec,
                run_id,
                retry=retry,
                include_budget_details=include_budget_details,
            )
            return plan

    def _resume(
        self, identifier, spec, approved_plan, run_id, actor, *, retry, include_budget_details
    ):
        with self.store.connection() as db:
            db.execute("BEGIN IMMEDIATE")
            self._check_worker(db, run_id)
            try:
                plan, report, body = environment_resume.preview(
                    self.service,
                    db,
                    identifier,
                    spec,
                    run_id,
                    retry=retry,
                    include_budget_details=include_budget_details,
                )
            except (ValueError, KeyError, FileNotFoundError) as error:
                raise ComparisonAdmission(run_id, issues=preflight_issues(error)) from None
            if plan["approval_digest"] != approved_plan:
                raise ComparisonAdmission(run_id, issues=[issue("choices_changed")])
            if plan["blockers"]:
                raise ComparisonAdmission(run_id, issues=plan["issues"])
            # The original final-test claim, journal, cases and first approval stay in place.
            self._event(body, "retry_approved" if retry else "resume_approved", actor)
            body["events"][-1].update(approval_digest=approved_plan, **plan["resume"])
            body.update(reason=None, finished_at=None, issues=[])
            report.update(status="queued", resume=plan["resume"])
            report.pop("finished_at", None)
            self.service._save(report, db)
            db.execute(
                "UPDATE environment_runs SET state='queued',owner=?,body=? WHERE id=?",
                (self.owner, json.dumps(body), run_id),
            )

    def submit(
        self,
        identifier,
        spec,
        approved_plan,
        run_id,
        actor,
        *,
        provider_keys=None,
        resume_run_id=None,
        retry=False,
        include_budget_details=False,
    ):
        run_id = str(uuid.UUID(run_id))
        with self._guard:
            if set(provider_keys or {}) != set(spec.personal_providers):
                raise ComparisonAdmission(run_id, issues=[issue("personal_provider")])
            if resume_run_id:
                if run_id != str(resume_run_id):
                    raise ComparisonAdmission(run_id, issues=[issue("resume_unavailable")])
                self._resume(
                    identifier,
                    spec,
                    approved_plan,
                    run_id,
                    actor,
                    retry=retry,
                    include_budget_details=include_budget_details,
                )
            else:
                self._admit(
                    identifier,
                    spec,
                    approved_plan,
                    run_id,
                    actor,
                    include_budget_details=include_budget_details,
                )
            if provider_keys:
                self._pending_keys[run_id] = dict(provider_keys)
        self._wake.set()
        return self.service.report(run_id)

    def _admit(self, identifier, spec, approved_plan, run_id, actor, *, include_budget_details):
        with self.store.connection() as db:
            db.execute("BEGIN IMMEDIATE")
            # Check identity before other admission gates. A repeated ID must point
            # to its saved report even when worker or budget state has changed.
            if db.execute("SELECT 1 FROM environment_benchmarks WHERE id=?", (run_id,)).fetchone():
                raise ComparisonAdmission(run_id, existing=True)
            self._check_worker(db, run_id)
            try:
                plan = self.service.plan(
                    identifier, spec, include_budget_details=include_budget_details
                )
            except (ValueError, KeyError, FileNotFoundError) as error:
                raise ComparisonAdmission(run_id, issues=preflight_issues(error)) from None
            if plan["approval_digest"] != approved_plan:
                raise ComparisonAdmission(run_id, issues=[issue("choices_changed")])
            if plan["blockers"]:
                raise ComparisonAdmission(run_id, issues=plan["issues"])
            report = self.service.new_report(plan, run_id)
            try:
                self.service.evaluations.claim(plan, run_id, db)
            except (ValueError, KeyError, FileNotFoundError) as error:
                raise ComparisonAdmission(run_id, issues=preflight_issues(error)) from None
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
                "issues": [],
                "events": [],
            }
            self._event(body, "submitted", actor)
            self.service._save(report, db)
            db.execute(
                "INSERT INTO environment_runs VALUES (?,?,?,?)",
                (run_id, "queued", self.owner, json.dumps(body)),
            )

    def stop(self, run_id, actor="local-operator"):
        with self._guard, self.store.connection() as db:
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
                    self._pending_keys.pop(run_id, None)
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

    def _terminal(self, db, run_id, state, reason=None, issues=None):
        row = db.execute("SELECT body FROM environment_runs WHERE id=?", (run_id,)).fetchone()
        body = json.loads(row["body"])
        body["finished_at"], body["reason"] = now(), reason
        if issues is not None:
            body["issues"] = issues
        self._event(body, state, "comparison-worker")
        db.execute(
            "UPDATE environment_runs SET state=?,body=? WHERE id=?",
            (state, json.dumps(body), run_id),
        )
        raw = db.execute("SELECT body FROM environment_benchmarks WHERE id=?", (run_id,)).fetchone()
        report = json.loads(raw["body"])
        report["status"], report["finished_at"] = state, body["finished_at"]
        for case in report["cases"]:
            if case["status"] in ("pending", "running", "awaiting_verification"):
                case["status"], case["passed"] = state, False
                case["usage_complete"], case["estimated_token_cost_usd"] = False, None
        self.service._save(report, db)

    def _execute(self, report):
        with self._guard:
            keys = self._pending_keys.pop(report["id"], {})
        state, reason, issues = "failed", "runner_error", []
        try:
            result = self.service.run(
                report["plan"]["environment_id"],
                EnvironmentBenchmark.model_validate(report["plan"]["spec"]),
                prepared=report,
                authorize=self.authorize,
                provider_keys=keys,
            )
            # The report's execution overlay is still running until this transaction.
            state = (
                "cancelled" if result.get("stop_reason") == "stop_requested" else result["status"]
            )
            reason = result.get("stop_reason")
            if reason == "source_permission_blocked":
                issues = [issue("source_permission_changed")]
        except (ValueError, KeyError, FileNotFoundError) as error:
            if not report["request_ids"]:
                state, reason = "blocked", "preflight_changed"
                issues = preflight_issues(error)
            else:
                issues = [issue("checks_unavailable")]
        except Exception:
            # Never retain exception text, prompts, tool results or provider bodies.
            logger.warning("Workflow comparison stopped after a runner error")
        finally:
            keys.clear()
        with self.store.connection() as db:
            db.execute("BEGIN IMMEDIATE")
            self._terminal(db, report["id"], state, reason, issues)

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
            with self._guard:
                self._pending_keys.clear()
            lease, self._lease = self._lease, None
            if lease is not None:
                lease.close()

    def close(self, timeout=5):
        with self._guard:
            if not self._thread or not self._thread.is_alive():
                return True
            self._stop.set()
            self._pending_keys.clear()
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
