"""One durable lifecycle from approved data to a bounded, evaluated endpoint."""

import fcntl
import json
import os
import re
import secrets
import threading
import time
import urllib.error
import urllib.request

from .compute_policy import CLOUD_REQUIRED
from .evaluator import NoRedirect, evaluate
from .inference_capacity import input_limit
from .inference_models import InferenceEndpoint
from .managed_backend import KubernetesBackend, LocalQualification
from .managed_files import ModelFilesUnavailable, read_file, write_once
from .managed_models import ManagedRunCreate
from .managed_orders import shipment_check
from .managed_serving import (
    SavedServing,
    ScheduledStartBlocked,
    idle_deadline,
    idle_limit,
    require_base_worker,
)
from .managed_store import MAX_CREATE_REJECTIONS, TERMINAL
from .managed_wait import (
    PlacementMismatch,
    ProviderWait,
    QuotaWait,
    ShutdownGuardLost,
    StoppedTraining,
)
from .managed_workflow import harness
from .source_data import encode, sha
from .store import Conflict, now
from .trained_serving import ServingLimits, validate_token
from .training_metrics import collect_metrics

CANDIDATE_FAILURES = {
    "capacity_unavailable": "No available GPUs in the AWS pool. Retry later or change GPU types.",
    "quota_exceeded": "Check the regional AWS endpoint quota before retrying.",
    "model_download_failed": "Model download failed. Check artifact access.",
    "health_check_failed": "Startup health check failed. Check the worker logs.",
    "startup_failed": "AWS could not start the endpoint. Check the deployment logs.",
}


def candidate_limits(run, expires_at):
    """Share the exact generation limits between comparison review and dispatch."""
    request = run["request"]
    return ServingLimits(
        model=f"managed-{run['id']}",
        expires_at=expires_at,
        max_requests=request["serving_requests"] + request["evaluation"]["max_samples"],
        max_input_tokens=input_limit(run),
        max_output_tokens=request["evaluation"]["max_tokens"],
        generation_timeout_seconds=request["evaluation"]["request_timeout_seconds"],
    )


class _StopRequested(Conflict):
    """An explicit stop was already committed when authorization was checked."""


class ManagedController:
    def __init__(self, runs, backend=None, interval=1):
        from .managed_sagemaker import SageMakerBackend

        self.runs = runs
        self.journal, self.store = runs.journal, runs.store
        self.backend = backend or (
            LocalQualification(runs)
            if runs.profile and runs.profile.compute.backend == "local-qualification"
            else SageMakerBackend(runs)
            if runs.profile and runs.profile.compute.backend == "aws-sagemaker"
            else KubernetesBackend(runs)
            if runs.profile
            else None
        )
        self.interval = interval
        self._stop, self._wake = threading.Event(), threading.Event()
        self.thread, self.lock = None, None
        self.ready = False
        self.setup_only = False
        self._serving_checks: dict[str, str] = {}
        runs.controller = self

    def start(self):
        if not self.backend or self.thread is not None or self.setup_only:
            return
        if self.runs.placement_blocked() and not self.journal.list(active=True):
            return
        path = self.runs.settings.data_dir / "managed-controller.lock"
        self.lock = os.open(path, os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
        try:
            fcntl.flock(self.lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            if (
                self.runs.profile
                and self.runs.profile.customer_cloud
                and not self.runs.settings.apply_enabled
            ):
                # Keep the same exclusive lock as a live operator, without a
                # dispatcher. Never abandon an existing run on a mode change.
                if self.journal.list(active=True):
                    raise Conflict(
                        "Customer compute has active runs. Restart the approved operator "
                        "with provisioning enabled to recover them before setup."
                    )
                self.setup_only = True
                return
            self.backend.preflight()
            self._stop.clear()
            for run in self.journal.list(active=True):
                if run["phase"] == "serving":
                    self.runs.profile_matches(run)
                    try:
                        self.check_serving_receipt(run)
                    except (Conflict, KeyError, OSError, ValueError):
                        self.stopping(run["id"], "Cannot verify the saved evaluation for serving")
                        continue
                    if not getattr(self.backend, "uses_iam", False):
                        os.environ[self.credential_name(run["id"])] = self.token(run["id"])
            self.ready = True
            self.thread = threading.Thread(target=self._work, daemon=True, name="managed-runs")
            self.thread.start()
        except BaseException:
            os.close(self.lock)
            self.lock = None
            raise

    def close(self):
        self.setup_only = False
        self.ready = False
        self._stop.set()
        self.wake()
        if self.thread:
            self.thread.join(130)
            if self.thread.is_alive():
                raise RuntimeError("Managed controller is still reconciling; retain its lock")
            self.thread = None
        if self.lock is not None:
            os.close(self.lock)
            self.lock = None
        # Workers have independent deadlines and are reconciled on restart. Do not
        # kill or redispatch an optimizer simply because the API process restarts.

    def wake(self):
        self._wake.set()

    def accepting(self):
        return bool(self.ready and self.thread and self.thread.is_alive())

    def require_capabilities(self, request):
        if request.recipe.method in {"sft_env", "grpo_env"}:
            if self.runs.harbor_enabled():
                from .managed_harbor import validate_workflow

                validate_workflow(self.runs.settings, request)
                return
            raise Conflict(
                "Managed native-tool hosting is not qualified yet; use the Harbor workflow path"
            )

    def token_path(self, identifier):
        # Validate IDs without joining an untrusted request path to the secret root.
        self.runs.files.folder(identifier)
        root = self.runs.settings.data_dir / "managed-credentials"
        root.mkdir(mode=0o700, exist_ok=True)
        return root / identifier

    def token(self, identifier, *, create=False):
        path = self.token_path(identifier)
        if create and not path.exists():
            write_once(path, secrets.token_urlsafe(48).encode())
        token = read_file(path, 4096).decode("ascii")
        validate_token(token)
        return token

    def check_serving_receipt(self, run):
        # Cache only a digest for each active endpoint. An upgrade, changed
        # receipt or different policy must recheck the entire pinned split.
        report = run["result"].get("evaluation") or {}
        key = sha(
            encode([run["source"], run["request"], report, self.runs.profile.raw_order_min_score])
        )
        if self._serving_checks.get(run["id"]) == key:
            return
        orders = shipment_check(self.runs, run["source"], run["request"])
        if orders and (not isinstance(report, dict) or not orders.passes(report)):
            raise Conflict("The endpoint needs a passing raw order safety check")
        self._serving_checks[run["id"]] = key

    def check(self, identifier, db=None):
        run = self.journal.get(identifier, db)
        self.runs.profile_matches(run, db)
        if run["phase"] in TERMINAL | {"stopping", "attention"}:
            raise Conflict("Run is no longer authorized for new work")
        if run["stop_requested"]:
            raise _StopRequested("Run has a pending stop")
        self.runs.current_source(run, db)
        if run.get("serving_from", {}).get("evaluation_only") == "base":
            require_base_worker(self.runs.profile.compute.aws, run.get("serving_digest"))
        if run["phase"] == "serving":
            self.check_serving_receipt(run)
        if self._stop.is_set():
            raise Conflict("Controller is shutting down")
        return run

    def save(self, identifier, **changes):
        with self.store.connection() as db:
            db.execute("BEGIN IMMEDIATE")
            return self.journal.save(db, self.journal.get(identifier, db), **changes)

    def finish_cleanup(self, identifier, *, training_usage=None):
        with self.store.connection() as db:
            db.execute("BEGIN IMMEDIATE")
            current = self.journal.get(identifier, db)
            if current["phase"] != "stopping":
                return
            result = current["result"]
            if (
                current["request"].get("capacity_retry_usd")
                and "serving_from" not in current
                and result["final_phase"] == "failed"
                and result.get("provider_status") == "capacity_unavailable"
                and result.get("endpoint_failed") is True
            ):
                SavedServing(self.runs).finish_capacity_failure(db, current)
            else:
                final = {"cleanup_complete": True}
                if training_usage and "training_usage" not in result:
                    final["training_usage"] = {
                        "instance": training_usage.instance,
                        "seconds": training_usage.seconds,
                    }
                    final["training_meter_status"] = training_usage.status
                self.journal.save(db, current, phase=result["final_phase"], result=final)

    def stopping(self, identifier, reason, final="failed", *, if_idle=False, endpoint_failed=False):
        with self.store.connection() as db:
            db.execute("BEGIN IMMEDIATE")
            run = self.journal.get(identifier, db)
            if run["phase"] in TERMINAL:
                return
            if if_idle:
                # Serialize the last check with request admission and settlement.
                deadline = idle_deadline(db, run)
                if deadline is None or time.time() < deadline:
                    return
            endpoint = run["result"].get("endpoint", {}).get("model")
            if endpoint:
                db.execute("UPDATE inference_endpoints SET enabled=0 WHERE name=?", (endpoint,))
            self.journal.save(
                db,
                run,
                phase="stopping",
                result={
                    "reason": reason,
                    "final_phase": final,
                    **({"endpoint_failed": True} if endpoint_failed else {}),
                },
            )

        self._serving_checks.pop(identifier, None)

    def _work(self):
        while not self._stop.is_set():
            try:
                for run in self.journal.list(active=True):
                    if self._stop.is_set():
                        break
                    self.tick(run["id"])
            except Exception:
                # Corrupt/unreadable state cannot be interpreted as completed work.
                self.ready = False
            self._wake.wait(self.interval)
            self._wake.clear()

    def capture_metrics(self, run):
        binding = run["result"].get("training_input", {}).get("binding")
        if not binding:
            return run
        previous = run["result"].get("training_metrics")
        record = collect_metrics(self.runs.files.folder(run["id"]) / "output", binding, previous)
        if record is not None and record != previous:
            return self.save(
                run["id"], result={"training_metrics": record}, actor="training-metrics"
            )
        return run

    def check_scheduled_launch(self, run):
        link = run.get("serving_from", {})
        if "ready_at" not in link:
            return
        try:
            with self.store.connection() as db:
                _, _, budget, _ = self.runs._validate(
                    db, ManagedRunCreate.model_validate(run["request"]), link
                )
                if not budget["can_dispatch"]:
                    raise Conflict("Inference paused")
        except Conflict:
            raise ScheduledStartBlocked("Scheduled session no longer authorized") from None
        if not link["prewarm_at"] <= time.time() < link["ready_at"]:
            raise ScheduledStartBlocked("Missed scheduled start")

    def tick(self, identifier):
        try:
            run = self.journal.get(identifier)
            if run["phase"] in TERMINAL:
                return
            self.runs.profile_matches(run)
            if run["phase"] in {"training", "verifying", "stopping", "attention"}:
                run = self.capture_metrics(run)
            if run["stop_requested"] and run["phase"] != "stopping":
                self.stopping(identifier, "Stopped by request", "stopped")
                run = self.journal.get(identifier)
            elif (
                run["phase"] not in {"stopping", "attention", "serving"}
                and self.runs.placement_blocked()
            ):
                # Drain work admitted under the previous policy before any dispatch or retry.
                self.stopping(identifier, CLOUD_REQUIRED, "stopped")
                run = self.journal.get(identifier)
            if run["phase"] == "attention":
                return
            if run["phase"] == "stopping":
                observed = {}
                if self.cleanup(run, observed=observed):
                    self.capture_metrics(run)
                    self.finish_cleanup(identifier, **observed)
                return
            link = run.get("serving_from", {})
            if "prewarm_at" in link and run["phase"] in {"queued", "staging", "candidate"}:
                if time.time() < link["prewarm_at"]:
                    return
                # An operations plan is not a launch. Continue checking until a
                # Job is observed or has an uncertain outcome (read-only recovery).
                job = self.job_operation(run, "candidate")
                if not job or job["state"] == "rejected":
                    if time.time() >= link["ready_at"]:
                        self.stopping(identifier, "Missed scheduled start", "stopped")
                        return
                    if run["phase"] == "candidate":
                        self.check_scheduled_launch(run)
            try:
                run = self.check(identifier)
            except _StopRequested:
                # Stop can commit between tick's first read and check's fresh read.
                # Preserve genuine source failures even if a stop arrives later.
                self.stopping(identifier, "Stopped by request", "stopped")
                return
            except Conflict:
                if self._stop.is_set():
                    return
                self.stopping(
                    identifier, "Run permissions changed or the source is no longer available"
                )
                return
            phase = run["phase"]
            plan = run.get("workflow")
            if plan and phase != "serving":
                _, current = harness(
                    self.runs.settings, run["request"]["recipe"]["method"], plan["raw_order_check"]
                )
                if current != plan["harness_sha256"]:
                    self.stopping(identifier, "The evaluation code changed. Review a new run.")
                    return
            if phase == "queued":
                self.save(identifier, phase="staging")
                if "serving_from" in run:
                    self.wake()
            elif phase == "staging" and "serving_from" in run:
                try:
                    staged = SavedServing(self.runs).stage(run)
                except (Conflict, KeyError, OSError, ValueError):
                    self.stopping(identifier, "Could not verify the saved model or its source")
                    return
                self.save(identifier, phase="candidate", result=staged)
                self.wake()
            elif phase == "staging":
                staged = self.runs.files.stage(run)
                self.save(
                    identifier,
                    phase="training",
                    result={
                        "training_input": staged,
                        "training_deadline": int(time.time())
                        + run["request"]["training_timeout_seconds"],
                    },
                )
            elif phase == "training":
                if time.time() >= run["result"]["training_deadline"]:
                    self.stopping(identifier, "Training deadline reached")
                    return
                receipt = self.dispatch(run, "training", run["result"]["training_deadline"])
                state = self.backend.observe(identifier, "training", receipt)
                if state.get("provider_status") and state["provider_status"] != run["result"].get(
                    "provider_status"
                ):
                    self.save(identifier, result={"provider_status": state["provider_status"]})
                if state["phase"] == "succeeded":
                    self.save(
                        identifier,
                        phase="verifying",
                        result={
                            k: state[k]
                            for k in ("training_usage", "training_archive")
                            if k in state
                        },
                    )
                elif state["phase"] in {"failed", "absent", "unknown"}:
                    self.stopping(identifier, "Training ended without a successful job receipt")
            elif phase == "verifying":
                folder = self.runs.files.folder(identifier)
                digest = json.loads(read_file(folder / "output/training-artifact.json"))["sha256"]
                artifact = self.runs.files.artifact(run, digest)
                if not self.cleanup(run, roles=("training",)):
                    return
                summary = {
                    "sha256": artifact["sha256"],
                    "model_sha256": artifact["model"]["sha256"],
                    "kind": artifact["kind"],
                    "state": "requires_evaluation",
                }
                if artifact["kind"] == "reward-model":
                    self.save(
                        identifier,
                        phase="artifact_ready",
                        result={
                            "artifact": summary,
                            "training": artifact["training"],
                            "cleanup_complete": True,
                        },
                    )
                else:
                    self.save(
                        identifier,
                        phase="candidate",
                        result={
                            "artifact": summary,
                            "training": artifact["training"],
                            "candidate_url": self.backend.candidate_url(run),
                            "lease_expires_at": int(time.time())
                            + run["request"]["serving_seconds"],
                        },
                    )
            elif phase in {"candidate", "evaluating", "serving"}:
                if time.time() >= run["result"]["lease_expires_at"]:
                    self.stopping(identifier, "Serving lease expired", "stopped")
                    return
                if phase == "candidate":
                    self.prepare_candidate(run)
                    receipt = self.dispatch(run, "candidate", run["result"]["lease_expires_at"])
                    state = self.backend.observe(identifier, "candidate", receipt)
                    if state.get("provider_status") and state["provider_status"] != run[
                        "result"
                    ].get("provider_status"):
                        self.save(identifier, result={"provider_status": state["provider_status"]})
                    if state["phase"] not in {"running", "pending"}:
                        self.stopping(
                            identifier,
                            CANDIDATE_FAILURES.get(
                                state.get("provider_status"), "Candidate worker is unavailable"
                            ),
                            endpoint_failed=state.get("endpoint_failed") is True
                            and state.get("provider_status") == "capacity_unavailable",
                        )
                    elif self.candidate_ready(run):
                        observed = {}
                        if isinstance(self.backend, KubernetesBackend) and state.get(
                            "serving_usage"
                        ):
                            observed["serving_usage"] = {
                                **state["serving_usage"],
                                "ready_at": now(),
                            }
                        self.save(identifier, phase="evaluating", result=observed)
                        self.wake()
                elif phase == "evaluating":
                    self.evaluate_and_publish(run)
                else:
                    if self.serving_exhausted(run):
                        self.stopping(identifier, "Serving request limit reached", "stopped")
                        return
                    if idle_limit(run):
                        with self.store.connection() as db:
                            deadline = idle_deadline(db, run)
                        if deadline is not None and time.time() >= deadline:
                            self.stopping(identifier, "Idle limit reached", "stopped", if_idle=True)
                            return
                    if not getattr(self.backend, "uses_iam", False):
                        os.environ[self.credential_name(identifier)] = self.token(identifier)
                    operation = self.job_operation(run, "candidate")
                    if (
                        not operation
                        or self.backend.observe(identifier, "candidate", operation["receipt"])[
                            "phase"
                        ]
                        != "running"
                    ):
                        self.stopping(identifier, "Serving worker is unavailable")
                    elif getattr(self.backend, "uses_iam", False):
                        self.backend.verify_serving_guard(run)
        except (ScheduledStartBlocked, PlacementMismatch, ModelFilesUnavailable) as exc:
            self.stopping(identifier, str(exc))
        except ShutdownGuardLost:
            self.stopping(identifier, "The automatic shutdown schedule is missing or changed")
        except ProviderWait:
            # Read uncertainty is retried within the original phase deadline.
            # Dispatch retries require an explicit, durable rejection receipt.
            return
        except Exception as error:
            if self._stop.is_set():
                return
            # Provider errors, subprocess output and host paths never become UI copy.
            # Preserve uncertain operation holds and allow an explicit stop/inspection.
            with self.store.connection() as db:
                db.execute("BEGIN IMMEDIATE")
                run = self.journal.get(identifier, db)
                endpoint = run["result"].get("endpoint", {}).get("model")
                if endpoint:
                    db.execute("UPDATE inference_endpoints SET enabled=0 WHERE name=?", (endpoint,))
                if run["stop_requested"] and run["phase"] not in TERMINAL | {
                    "stopping",
                    "attention",
                }:
                    # A stop can commit while a provider read or evaluation is in flight.
                    # Reconcile its recorded operations without publishing or retrying.
                    self.journal.save(
                        db,
                        run,
                        phase="stopping",
                        result={"reason": "Stopped by request", "final_phase": "stopped"},
                    )
                    return
                if run["phase"] not in TERMINAL | {"attention"}:
                    target = "stopping" if run["phase"] == "queued" else "attention"
                    response = getattr(error, "response", {})
                    failure = {"type": type(error).__name__}
                    operation = getattr(error, "operation_name", None)
                    if isinstance(operation, str) and operation in {
                        "ListTags",
                        "DescribeEndpoint",
                        "DescribeEndpointConfig",
                        "DescribeModel",
                        "DeleteEndpoint",
                        "DeleteEndpointConfig",
                        "DeleteModel",
                        "GetSchedule",
                        "DeleteSchedule",
                    }:
                        failure["aws_operation"] = operation
                    for key, value in {
                        "aws_code": response.get("Error", {}).get("Code"),
                        "request_id": response.get("ResponseMetadata", {}).get("RequestId"),
                    }.items():
                        if isinstance(value, str) and re.fullmatch(
                            r"[A-Za-z0-9_.:-]{1,200}", value
                        ):
                            failure[key] = value
                    self.journal.save(
                        db,
                        run,
                        phase=target,
                        result={
                            "final_phase": "failed",
                            "reason": "Run needs operator reconciliation. New work is blocked.",
                            "operator_failure": failure,
                        },
                    )

    @staticmethod
    def operation_name(role, contract):
        return f"{role}/{contract['kind']}"

    def serving_exhausted(self, run):
        # The request ledger is append-only. Once all slots have been consumed
        # and settled, this worker cannot accept another inference request.
        with self.store.connection() as db:
            counts = db.execute(
                "SELECT COUNT(*) AS used, COUNT(*) FILTER (WHERE status='pending') AS pending "
                "FROM inference_requests WHERE endpoint=?",
                (run["result"]["endpoint"]["model"],),
            ).fetchone()
        return counts["used"] >= run["request"]["serving_requests"] and not counts["pending"]

    def dispatch(self, run, role, deadline):
        if role == "training":
            if "serving_from" in run:
                raise Conflict("Serving sessions cannot submit training")
            config = read_file(self.runs.files.folder(run["id"]) / "control/training.json")
            if sha(config) != run["result"]["training_input"]["config_sha256"]:
                raise Conflict("Staged training configuration changed; dispatch is blocked")
        key = f"{role}_operations"
        contracts = run["result"].get(key)
        if contracts is None:
            token = (
                self.token(run["id"])
                if role == "candidate" and not getattr(self.backend, "uses_iam", False)
                else None
            )
            contracts = self.backend.contracts(run, role, deadline, token)
            run = self.save(run["id"], result={key: contracts})
        final_receipt = None
        for contract in contracts:
            name = self.operation_name(role, contract)
            if self.runs.profile.customer_cloud and getattr(self.backend, "uses_iam", False):
                # A failed read before dispatch must never look like a lost GPU create response.
                self.backend.verify_before_intent(run["id"], name, contract["kind"])
            with self.store.connection() as db:
                db.execute("BEGIN IMMEDIATE")
                current = self.check(run["id"], db)
                previous = self.journal.operation(db, run["id"], name)
                if previous and previous.get("retry_at", 0) > time.time():
                    raise ProviderWait()
                allow_create = previous is None or previous["state"] == "rejected"
                start_before = current.get("serving_from", {}).get("start_before")
                if allow_create and start_before and time.time() >= start_before:
                    raise ScheduledStartBlocked(
                        "Capacity retry window closed. Review a new session."
                    )
                operation = self.journal.intent(db, current, name, contract)
            self.check(run["id"])
            try:
                receipt = self.backend.ensure(
                    contract, allow_create=allow_create, uid=(operation["receipt"] or {}).get("uid")
                )
            except (ProviderWait, ScheduledStartBlocked) as exc:
                if allow_create and (isinstance(exc, ScheduledStartBlocked) or exc.retry_create):
                    self._record_rejection(run["id"], name, isinstance(exc, QuotaWait))
                raise
            with self.store.connection() as db:
                db.execute("BEGIN IMMEDIATE")
                self.journal.receipt(db, run["id"], name, receipt)
            if contract["kind"] in {"Job", "Process"}:
                final_receipt = receipt
        if final_receipt is None:
            raise Conflict("Managed execution contract has no worker")
        return final_receipt

    def _record_rejection(self, identifier, name, quota):
        # Commit the decision and its visible state together. Even after a restart,
        # a dispatcher may only retry within the original deadline and budget.
        with self.store.connection() as db:
            db.execute("BEGIN IMMEDIATE")
            attempts = self.journal.rejected(db, identifier, name, quota=quota)
            if not quota:
                return
            current = self.journal.get(identifier, db)
            if current["stop_requested"]:
                return
            if attempts >= MAX_CREATE_REJECTIONS:
                self.journal.save(
                    db,
                    current,
                    phase="stopping",
                    result={
                        "provider_status": "quota_exceeded",
                        "reason": "AWS GPU quota remained full. Try again later.",
                        "final_phase": "failed",
                    },
                )
            elif current["result"].get("provider_status") != "quota_wait":
                self.journal.save(db, current, result={"provider_status": "quota_wait"})

    def job_operation(self, run, role):
        kind = "Process" if isinstance(self.backend, LocalQualification) else "Job"
        with self.store.connection() as db:
            return self.journal.operation(db, run["id"], f"{role}/{kind}")

    def cleanup(self, run, roles=("candidate", "training"), *, observed=None):
        for role in roles:
            # Delete/confirm jobs first, then their private service and credentials.
            for contract in reversed(run["result"].get(f"{role}_operations", [])):
                name = self.operation_name(role, contract)
                with self.store.connection() as db:
                    operation = self.journal.operation(db, run["id"], name)
                if operation is None or (
                    operation["state"] == "rejected"
                    and contract["kind"] == "Job"
                    and "ready_at" in run.get("serving_from", {})
                ):
                    # A durable rejection is positive evidence that no job exists.
                    continue
                receipt = operation["receipt"]
                if receipt is None:
                    receipt = (
                        contract
                        if isinstance(self.backend, LocalQualification)
                        else self.backend.discover(contract, run["id"], role)
                    )
                    # AWS refused this create, no later intent committed, and
                    # discovery just confirmed absence. A lost reply stays guarded.
                    if (
                        operation["state"] == "rejected"
                        and operation.get("quota")
                        and receipt
                        and receipt.get("uncertain")
                    ):
                        continue
                if not receipt:
                    continue
                removed = self.backend.remove(run["id"], role, receipt)
                if not removed:
                    return False
                if (
                    observed is not None
                    and isinstance(removed, StoppedTraining)
                    and role == "training"
                    and operation["state"] == "observed"
                    and operation["receipt"] == receipt
                ):
                    observed["training_usage"] = removed
        return True

    def prepare_candidate(self, run):
        if not getattr(self.backend, "uses_iam", False):
            self.token(run["id"], create=True)
        limits = candidate_limits(run, run["result"]["lease_expires_at"])
        folder = self.runs.files.folder(run["id"])
        # Only the reviewed SageMaker deployment may opt in to batching.
        write_once(
            folder / "control/limits.json",
            encode(
                limits.model_dump(
                    mode="json",
                    exclude={
                        "evaluation_batch_size",
                        "inference_batch_size",
                        "continuous_batching",
                        "continuous_page_admission",
                        "reuse_batch_prefix",
                        "reuse_mixed_prefixes",
                        "serving_attention",
                        "serving_precision",
                        "gpu_count",
                    },
                )
            ),
        )
        write_once(
            folder / "control/candidate.json",
            encode({"artifact_sha256": run["result"]["artifact"]["sha256"]}),
        )

    def candidate_ready(self, run):
        if getattr(self.backend, "uses_iam", False):
            return self.backend.candidate_ready(self.journal.get(run["id"]))
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), NoRedirect())
        request = urllib.request.Request(
            run["result"]["candidate_url"] + "/models",
            headers={"Authorization": f"Bearer {self.token(run['id'])}"},
        )
        try:
            with opener.open(request, timeout=2) as response:
                data = response.read(65537)
        except (urllib.error.URLError, TimeoutError):
            return False
        if len(data) > 65536:
            raise Conflict("Candidate metadata exceeds its limit")
        models = json.loads(data)["data"]
        artifact = run["result"]["artifact"]
        if len(models) != 1 or any(
            models[0].get(key) != value
            for key, value in {
                "id": f"managed-{run['id']}",
                "artifact_sha256": artifact["sha256"],
                "model_sha256": artifact["model_sha256"],
                "state": "candidate",
            }.items()
        ):
            raise Conflict("Candidate identity does not match the verified training artifact")
        return True

    @staticmethod
    def credential_name(identifier):
        return "FARADAY_MANAGED_" + identifier.upper()

    def evaluate_and_publish(self, run):
        if getattr(self.backend, "uses_iam", False):
            self.backend.verify_serving_guard(run)
        identifier = run["id"]
        dataset, digest = self.runs.files.held_out(run)
        if "workflow" in run and run["workflow"]["test_file_sha256"] != digest:
            self.stopping(identifier, "The reviewed test data changed")
            return
        orders = shipment_check(
            self.runs, run["source"], run["request"], held_out=(dataset, digest)
        )
        if orders:
            orders.require_policy()
        name = "evaluation"
        with self.store.connection() as db:
            db.execute("BEGIN IMMEDIATE")
            current = self.check(identifier, db)
            previous = self.journal.operation(db, identifier, name)
            self.journal.intent(
                db,
                current,
                name,
                {
                    "dataset_sha256": digest,
                    "artifact_sha256": run["result"]["artifact"]["sha256"],
                    **run["request"]["evaluation"],
                },
            )
        if previous and previous["receipt"] is None:
            self.stopping(
                identifier, "Evaluation was interrupted; its requests will not be repeated"
            )
            return

        def authorized():
            self.check(identifier)
            if time.time() >= run["result"]["lease_expires_at"]:
                raise Conflict("Candidate lease expired during evaluation")

        if previous:
            report = previous["receipt"]
        elif run["request"]["recipe"]["method"] in {"sft_env", "grpo_env"}:
            from .managed_harbor import evaluate_workflow

            report = evaluate_workflow(
                self.runs,
                run,
                digest,
                self.backend.completion(run),
                authorized,
                batch_size=self.backend.aws.evaluation_width(run)
                if getattr(self.backend, "uses_iam", False)
                else 1,
            )
        else:
            report = evaluate(
                dataset,
                digest,
                run["result"]["candidate_url"],
                f"managed-{identifier}",
                "" if getattr(self.backend, "uses_iam", False) else self.token(identifier),
                **run["request"]["evaluation"],
                before_request=authorized,
                synthetic_diagnostics=run["source"].get("evidence_kind") == "synthetic",
                **({"on_answer": orders.observe} if orders else {}),
                **(
                    {
                        "completion": self.backend.completion(run),
                        "batch_size": self.backend.aws.evaluation_width(run),
                    }
                    if getattr(self.backend, "uses_iam", False)
                    else {}
                ),
            )
            if orders:
                orders.record(report)
        with self.store.connection() as db:
            db.execute("BEGIN IMMEDIATE")
            self.journal.receipt(db, identifier, name, report)
        if orders and not orders.passes(report):
            # A pre-upgrade receipt cannot establish safety. Never replay the model to fill it.
            report = {**report, "gate_passed": False}
        if not report["gate_passed"]:
            self.save(identifier, result={"evaluation": report})
            self.stopping(identifier, "Held-out evaluation did not pass", "evaluation_failed")
            return
        if run["request"]["serving_requests"] == 0:
            # Keep the passing artifact and take the normal verified cleanup path.
            # No endpoint, even briefly, is exposed to inference callers.
            self.save(identifier, result={"evaluation": report})
            self.stopping(identifier, "Evaluation passed. Saved without serving.", "stopped")
            self.wake()
            return
        if getattr(self.backend, "uses_iam", False):
            self.backend.verify_serving_guard(run, force=True)
            endpoint = self.backend.endpoint(run)
        else:
            endpoint = self.http_endpoint(run)
        with self.store.connection() as db:
            db.execute("BEGIN IMMEDIATE")
            current = self.check(identifier, db)
            if time.time() >= current["result"]["lease_expires_at"]:
                raise Conflict("Candidate expired before release")
            self.runs.inference._register(db, endpoint)
            db.execute("INSERT INTO managed_endpoints VALUES(?,?)", (endpoint.name, identifier))
            self.journal.save(
                db,
                current,
                phase="serving",
                result={
                    "evaluation": report,
                    "endpoint": {
                        "model": endpoint.name,
                        "path": "/v1/chat/completions",
                        **(
                            {"max_concurrency": endpoint.limits.max_concurrency}
                            if endpoint.limits.max_concurrency > 1
                            else {}
                        ),
                    },
                },
            )

    def http_endpoint(self, run):
        identifier = run["id"]
        variable = self.credential_name(identifier)
        os.environ[variable] = self.token(identifier)
        return InferenceEndpoint(
            name=f"managed-{identifier}",
            provider="custom",
            model=f"managed-{identifier}",
            base_url=run["result"]["candidate_url"],
            api_key_env=variable,
            model_revision=run["result"]["artifact"]["model_sha256"],
            data_policy_ref=self.runs.profile.approval_ref,
            budget=self.runs.profile.inference_budget,
            limits={
                "max_requests": run["request"]["serving_requests"],
                "max_concurrency": 1,
                "max_output_tokens": run["request"]["evaluation"]["max_tokens"],
                "timeout_seconds": run["request"]["evaluation"]["request_timeout_seconds"],
            },
        )
