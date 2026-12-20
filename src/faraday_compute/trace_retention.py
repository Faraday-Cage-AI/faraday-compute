"""Operator-lifetime trace cleanup. Stored policy decides expiry, never the worker."""

import logging
import time
from datetime import UTC, datetime, timedelta
from threading import Event, Lock, Thread

from .db import DatabaseError
from .store import Conflict, now

logger = logging.getLogger(__name__)
BATCH_SIZE = 100
INTERVAL_SECONDS = 60


class RetentionUnavailable(RuntimeError):
    pass


class TraceRetention:
    def __init__(self, service, *, interval_seconds=INTERVAL_SECONDS, backlog_seconds=0.25):
        if interval_seconds <= 0 or backlog_seconds <= 0:
            raise ValueError("Cleanup intervals must be positive")
        self.service = service
        self.interval_seconds = interval_seconds
        self.backlog_seconds = backlog_seconds
        self._stop = Event()
        self._guard = Lock()
        self._sweep_lock = Lock()
        self._thread = None
        self._busy = False
        self._started_at = None
        self._last_attempt_at = None
        self._attempt_started = None
        self._last_error = None
        self._last_finished = None
        self._next_run_at = None
        self._failed_runs = 0

    def start(self):
        with self._guard:
            if self._thread and self._thread.is_alive():
                return
            self._stop.clear()
            self._started_at = now()
            self._last_finished = None
            self._attempt_started = None
            self._last_error = None
            self._next_run_at = None
            self._thread = Thread(target=self._run, name="faraday-trace-retention", daemon=True)
            self._thread.start()

    def close(self):
        self._stop.set()
        thread = self._thread
        if thread:
            thread.join(timeout=5)
            if thread.is_alive():
                logger.warning("Trace cleanup has not stopped within the shutdown wait")
        return not thread or not thread.is_alive()

    def sweep(self, actor="retention-worker"):
        if not self._sweep_lock.acquire(blocking=False):
            raise Conflict("Trace cleanup is already running; refresh its status shortly")
        with self._guard:
            self._busy = True
            self._last_attempt_at = now()
            self._attempt_started = time.monotonic()
        try:
            result = self.service.purge(limit=BATCH_SIZE, actor=actor)
        except Exception as exc:
            code = (
                "storage_unavailable"
                if isinstance(exc, (DatabaseError, OSError))
                else "cleanup_failed"
            )
            with self._guard:
                self._last_error = code
                self._failed_runs += 1
            # Exception strings can contain filesystem paths or captured source content.
            logger.warning("Trace retention check failed (%s); a retry will be scheduled", code)
            raise RetentionUnavailable(
                "Trace cleanup could not finish; check operator storage and logs"
            ) from None
        else:
            with self._guard:
                self._last_error = None
            return result
        finally:
            with self._guard:
                self._busy = False
                self._last_finished = time.monotonic()
            self._sweep_lock.release()

    def _run(self):
        while not self._stop.is_set():
            delay = self.interval_seconds
            try:
                result = self.sweep()
                if result["remaining"]:
                    delay = self.backlog_seconds
            except (RetentionUnavailable, Conflict):
                pass
            with self._guard:
                self._next_run_at = (datetime.now(UTC) + timedelta(seconds=delay)).isoformat()
            if self._stop.wait(delay):
                break

    def status(self):
        try:
            evidence = self.service.retention_status()
            storage_available = True
        except (DatabaseError, OSError):
            evidence = {"inbox": None, "last_cleanup": None}
            storage_available = False
        with self._guard:
            running = bool(self._thread and self._thread.is_alive() and not self._stop.is_set())
            last_progress = self._last_finished or self._attempt_started
            overdue = last_progress is not None and (
                time.monotonic() - last_progress > self.interval_seconds * 2 + 5
            )
            state = "waiting"
            if not running:
                state = "stopped"
            elif not storage_available or self._last_error or overdue:
                state = "attention"
            elif self._busy:
                state = "checking"
            elif self._last_finished is None:
                state = "starting"
            elif evidence["inbox"]["due"]:
                state = "catching_up"
            return {
                "state": state,
                "running": running,
                "storage_available": storage_available,
                "interval_seconds": self.interval_seconds,
                "batch_size": BATCH_SIZE,
                "started_at": self._started_at,
                "last_attempt_at": self._last_attempt_at,
                "next_run_at": self._next_run_at if running else None,
                "last_error": self._last_error,
                "failed_runs": self._failed_runs,
                **evidence,
            }
