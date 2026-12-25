"""One governed dispatch path shared by recorded and Harbor comparisons."""

import time
import uuid
from concurrent.futures import ThreadPoolExecutor, as_completed
from decimal import Decimal
from functools import wraps
from threading import RLock

from . import environment_timeouts
from .comparison_protocol import accept_reply
from .environment_accounting import failure_code
from .inference import InferenceError
from .prompt_search import completed_round
from .source_eligibility import SourceBlocked
from .store import now


def synchronized(method):
    """Serialize report transitions, never network requests."""

    @wraps(method)
    def call(self, *args, **kwargs):
        with getattr(self, "execution", self).guard:
            return method(self, *args, **kwargs)

    return call


class ComparisonExecution:
    def __init__(self, service, spec, tasks, manifest, report, authorize, provider_keys=None):
        self.provider_keys = provider_keys or {}
        self.service, self.spec, self.tasks = service, spec, tasks
        self.manifest, self.report, self.authorize = manifest, report, authorize
        self.started = time.monotonic()
        self.cases = {}
        self.stopped = False
        self.target_met = False
        self.verify_externally = False
        self.guard = RLock()
        self.next_dispatch: dict[str, float] = {}
        self.batches = report["plan"]["batches"]
        self.request_limit = report["plan"]["maximum_model_requests"]
        if report.get("original_timeouts"):
            details, self.batches, _ = environment_timeouts.schedule(report)
            if details != report["resume"]:
                raise environment_timeouts.unavailable()
            self.request_limit = details["previous_requests"] + details["remaining_requests"]
        elif report.get("resume"):
            from .environment_resume import remaining

            _, self.batches, _ = remaining(report)

    @synchronized
    def case(self, model, task, batch=None):
        key = (model, task["id"], batch["id"] if batch else None)
        if key in self.cases:
            raise ValueError("This comparison case has already started")
        case = ComparisonCase(self, model, task, batch)
        self.cases[key] = case
        return case

    @synchronized
    def abort(self, reason):
        if self.stopped:
            return
        self.stopped = True
        self.report["stop_reason"] = reason

    @synchronized
    def begin_batch(self, batch):
        if self.report.get("resume"):
            for prior in self.report["batches"]:
                if prior["id"] == batch["id"]:
                    # We cannot reconstruct the duration before the process died.
                    prior.update(resumed=True, status="running", elapsed_ms=None)
                    self.service._save(self.report)
                    return prior, time.monotonic()
        row = {**batch, "status": "running", "started_at": now()}
        self.report.setdefault("batches", []).append(row)
        self.service._save(self.report)
        return row, time.monotonic()

    @synchronized
    def end_batch(self, row, started):
        if self.spec.prompt_search and not self.stopped:
            passed = completed_round(self.report, row)
            if passed is None:
                self.abort("workflow_runtime_failed")
            elif len(passed) == len(row["task_ids"]):
                self.target_met = True
        row.update(
            status="stopped" if self.stopped else "completed",
            finished_at=now(),
            elapsed_ms=None
            if row.get("resumed")
            else round((time.monotonic() - started) * 1000, 3),
        )
        self.service._save(self.report)

    def _recorded_case(self, batch, task):
        with self.guard:
            if self.stopped:
                return
            case = self.case(batch["model"], task, batch)
        try:
            while not case.finished and not self.stopped:
                case.advance()
            if not case.finished:
                case.end("cancelled")
        except BaseException:
            self.abort("runner_error")
            raise

    def run(self):
        tasks = {task["id"]: task for task in self.tasks}
        for batch in self.batches:
            if self.stopped or self.target_met:
                break
            row, started = self.begin_batch(batch)
            try:
                with ThreadPoolExecutor(max_workers=self.spec.concurrency) as pool:
                    futures = [
                        pool.submit(self._recorded_case, batch, tasks[key])
                        for key in batch["task_ids"]
                    ]
                    for future in as_completed(futures):
                        future.result()
            finally:
                self.end_batch(row, started)

    @synchronized
    def finish(self):
        self.report["status"] = "stopped" if self.stopped else "completed"
        self.report["finished_at"] = now()
        self.report["summary"] = self.service.summarize(self.report)
        self.service._save(self.report)
        return self.service.report(self.report["id"])


class ComparisonCase:
    def __init__(self, execution, model, task, batch=None):
        self.execution, self.model, self.task = execution, model, task
        self.session = execution.service.session(task, execution.spec)
        self.prefix = (batch or {}).get("prompt_prefix", "")
        self.started, self.steps, self.finished = time.monotonic(), 0, False
        self.finish_reason = None
        self.row = {
            "model": model,
            "task_id": task["id"],
            "status": "pending",
            "passed": False,
            "requests": 0,
            "usage_complete": True,
            "tokens": 0,
            "estimated_token_cost_usd": "0",
        }
        if batch:
            self.row.update(
                batch_id=batch["id"], phase=batch["phase"], repetition=batch["repetition"]
            )
        execution.report["cases"].append(self.row)
        if execution.verify_externally:
            self.row["harbor_verified"] = False
        execution.service._save(execution.report)

    @synchronized
    def end(self, status, *, stop_reason=None):
        waiting = (
            self.execution.verify_externally and not stop_reason and not self.execution.stopped
        )
        self.row["status"] = "awaiting_verification" if waiting else status
        self.row["passed"] = status == "passed" and not waiting
        self.row["elapsed_ms"] = round((time.monotonic() - self.started) * 1000, 3)
        if self.execution.report.get("original_timeouts"):
            # Keep the first attempt's service time in p50/p95 and deadline checks.
            # The wait for an operator to approve the retry is outside both attempts.
            original = next(
                c
                for c in self.execution.report["original_timeouts"]
                if all(c[k] == self.row[k] for k in ("batch_id", "task_id", "model"))
            )
            self.row["retry_elapsed_ms"] = self.row["elapsed_ms"]
            self.row["elapsed_ms"] = round(self.row["elapsed_ms"] + original["elapsed_ms"], 3)
        self.finished = True
        if stop_reason:
            self.execution.abort(stop_reason)
        self.execution.service._save(self.execution.report)

    @synchronized
    def prepare(self):
        execution = self.execution
        service, report, row = execution.service, execution.report, self.row
        if execution.stopped:
            return None
        if self.finished or self.steps >= len(self.task["calls"]) + 1:
            raise ValueError("This comparison case cannot dispatch another request")
        if time.monotonic() - execution.started > execution.spec.deadline_seconds:
            self.end("run_deadline", stop_reason="run_deadline")
            return None
        if len(report["request_ids"]) >= execution.request_limit:
            self.end("request_allowance", stop_reason="request_allowance")
            return None
        request_id = str(uuid.uuid4())
        self.steps += 1
        try:
            with service.store.connection() as db:
                db.execute("BEGIN IMMEDIATE")
                # Withdrawal/stop blocks the next authorization. A request already
                # authorized at this boundary may finish and retains its accounting.
                if execution.authorize and not execution.authorize(db, report["id"]):
                    # Persist after leaving this transaction to avoid a second writer.
                    cancelled = True
                else:
                    cancelled = False
                    service.eligibility.require(execution.manifest, db)
                    report["request_ids"].append(request_id)
                    attempt = {
                        "id": request_id,
                        "endpoint": self.model,
                        "task_id": self.task["id"],
                        "step": self.steps,
                        "at": now(),
                    }
                    for key in ("batch_id", "phase", "repetition"):
                        if key in row:
                            attempt[key] = row[key]
                    report.setdefault("request_attempts", []).append(attempt)
                    service._save(report, db)
        except SourceBlocked:
            self.end("source_permission_blocked", stop_reason="source_permission_blocked")
            return None
        if cancelled:
            self.end("cancelled", stop_reason="stop_requested")
            return None
        return request_id, attempt

    def _pace(self, rpm):
        """Share one clock per endpoint across cases, batches and Harbor channels."""
        execution = self.execution
        started = time.monotonic()
        deadline = execution.started + execution.spec.deadline_seconds
        while True:
            with execution.guard:
                if execution.stopped:
                    return False
                current = time.monotonic()
                due = execution.next_dispatch.get(self.model, current)
                if max(current, due) >= deadline:
                    self.end("run_deadline", stop_reason="run_deadline")
                    return False
                if due <= current:
                    # No catch-up burst after an idle period. Nothing is journaled
                    # or reserved until prepare rechecks authorization and expiry.
                    execution.next_dispatch[self.model] = current + 60 / rpm
                    self.row["pacing_wait_ms"] = round(
                        self.row.get("pacing_wait_ms", 0) + (current - started) * 1000, 3
                    )
                    return True
            time.sleep(min(due - current, 0.25))

    def advance(self):
        rpm = self.execution.spec.requests_per_minute.get(self.model)
        if rpm and not self._pace(rpm):
            return None
        prepared = self.prepare()
        if prepared is None:
            return None
        request_id, attempt = prepared
        execution = self.execution
        service, row = execution.service, self.row
        try:
            options = {}
            if execution.provider_keys:
                provider = execution.report["plan"]["model_contracts"][self.model]["provider"]
                if provider in execution.provider_keys:
                    options["provider_key"] = (provider, execution.provider_keys[provider])
            result = service.inference.complete(
                service.chat_request(self.model, self.session, execution.spec, self.prefix),
                request_id,
                **options,
            )
        except (InferenceError, ValueError, OSError) as error:
            with execution.guard:
                attempt["failure_code"] = failure_code(getattr(error, "code", None))
                attempt["before_reservation"] = (
                    isinstance(error, InferenceError) and error.before_reservation
                )
                row["usage_complete"], row["estimated_token_cost_usd"] = False, None
                if (
                    attempt["failure_code"] in environment_timeouts.TIMEOUTS
                    and not attempt["before_reservation"]
                    and row.get("phase") == "measured"
                    and environment_timeouts.eligible(execution.report["plan"]["spec"])
                ):
                    # A timed-out request has no model answer. Finish this trial and let
                    # the other, already-approved tasks run. Never dispatch it again here.
                    self.finish_reason = "provider_timeout"
                    self.session.status = environment_timeouts.FAILED
                    self.end(environment_timeouts.FAILED)
                else:
                    self.end(environment_timeouts.FAILED, stop_reason=environment_timeouts.FAILED)
            return None
        return self.accept(result)

    @synchronized
    def accept(self, result):
        execution = self.execution
        service, report, row = execution.service, execution.report, self.row
        row["requests"] += 1
        report["responses_received"] += 1
        if result["usage"] is None:
            row["usage_complete"] = False
        else:
            row["tokens"] += result["usage"]["total_tokens"]
        cost = result["faraday"]["estimated_token_cost_usd"]
        if cost is None or row["estimated_token_cost_usd"] is None:
            row["estimated_token_cost_usd"] = None
        else:
            row["estimated_token_cost_usd"] = str(
                Decimal(row["estimated_token_cost_usd"]) + Decimal(str(cost))
            )
        message = result["choices"][0]["message"]
        self.finish_reason = result["choices"][0].get("finish_reason")
        accept_reply(self.session, execution.spec.protocol, message, self.finish_reason)
        if self.session.status == "running" and self.steps >= len(self.task["calls"]) + 1:
            self.session.status = "step_limit"
        if self.session.status != "running":
            self.end(self.session.status)
        else:
            row["status"] = "running"
            service._save(report)
        return message
