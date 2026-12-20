"""Run an exact reviewed draft on the local worker or a pinned AWS dispatcher."""

import fcntl
import json
import os
import re
import signal
import subprocess
import sys
from contextlib import contextmanager
from datetime import datetime
from pathlib import Path
from tempfile import NamedTemporaryFile
from threading import Thread
from typing import Annotated, Literal
from uuid import UUID

from fastapi import APIRouter, HTTPException, Query
from fastapi import Request as HTTPRequest

from ..compute_policy import require_local_compute
from ..db import child_environment
from ..learning_models import Digest
from ..source_data import encode
from ..store import Conflict, now
from . import dispatch
from .contracts import CaseReference, Request, ReviewPlan, Run, RunStatus, Start
from .final import FinalTests, TestApproval
from .inputs import plan_digest, profiles, resolve
from .inspector import Selection, inspect_case
from .options import SourceQuery, options, selected_profile
from .predict import CheckpointApproval, CheckpointPredictions, PredictionRequest
from .report import report
from .worker import fail, write


class StartRejected(Conflict):
    """Preflight refused this request before it could create a job."""


@contextmanager
def preflight():
    # Scope this narrowly. A conflict while reconciling an existing job or
    # after recording the intent must never make a paid start retryable.
    try:
        yield
    except Conflict as exc:
        raise StartRejected(str(exc)) from exc


def environment(settings):
    env = {
        key: os.environ[key]
        for key in ("PATH", "LANG", "TMPDIR", "CUDA_VISIBLE_DEVICES", "LD_LIBRARY_PATH")
        if key in os.environ
    }
    env.update(
        FARADAY_IMPROVEMENT_PROFILES=str(
            Path(os.environ["FARADAY_IMPROVEMENT_PROFILES"]).resolve()
        ),
        PYTHONPATH=str(Path(__file__).resolve().parents[2]),
        PYTHONNOUSERSITE="1",
        AWS_EC2_METADATA_DISABLED="true",
        HF_HUB_DISABLE_TELEMETRY="1",
        HF_HUB_OFFLINE="1",
        HF_DATASETS_OFFLINE="1",
        DO_NOT_TRACK="1",
        WANDB_DISABLED="true",
        TRL_DISABLE_TELEMETRY="1",
        TOKENIZERS_PARALLELISM="false",
        OMP_NUM_THREADS="1",
        MKL_NUM_THREADS="1",
    )
    env.update(child_environment(settings))
    return env


def read(directory):
    path = directory / "progress.json"
    if any(p.is_symlink() for p in (directory.parent.parent, directory.parent, directory, path)):
        raise KeyError(directory.name)
    run = Run.model_validate_json(path.read_bytes())
    if run.plan.run_id != directory.name:
        raise Conflict("Invalid improvement record")
    return run


def supervise(process, directory, lock, timeout):
    with lock:
        try:
            code = process.wait(timeout=timeout)
            expired = code == -signal.SIGALRM
        except subprocess.TimeoutExpired:
            process.kill()
            process.wait()
            expired = True
            code = process.returncode
        run = read(directory)
        if code == 0 and run.state == "running":
            try:
                result = Run.model_validate_json((directory / "result.json").read_bytes())
                if result.plan == run.plan and result.state in {"recommended", "kept"}:
                    write(directory, result)
                    return
            except (OSError, ValueError):
                pass
        if run.state == "running":
            fail(directory, run, "timeout" if expired else "worker_error")


class Improvements:
    def __init__(self, drafts):
        self.drafts = drafts
        self.settings = drafts.settings
        self.data = self.settings.data_dir.resolve()
        self.root = self.data / self.settings.tenant / "improvements"

    def receipt(self, key):
        if not re.fullmatch("[a-f0-9]{64}", key):
            raise KeyError(key)
        run = read(self.root / key)
        plan = run.plan
        if plan_digest(plan) != key or not self.drafts.owns_revision(
            plan.draft_id, plan.draft_digest
        ):
            raise KeyError(key)
        return run

    def lock(self, *, aws=False):
        if self.root.is_symlink() or self.root.parent.is_symlink():
            raise Conflict("Invalid improvement directory")
        self.root.mkdir(mode=0o700, exist_ok=True, parents=True)
        # The local subprocess keeps its lock for the whole training run.
        # Cloud requests only serialize the short submission and status writes.
        path = self.root / (".aws.lock" if aws else ".lock")
        if path.is_symlink():
            raise Conflict("Invalid improvement lock")
        lock = path.open("a+b")
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            lock.close()
            if aws:
                raise Conflict("An AWS improvement update is in progress") from None
            raise Conflict("A local improvement run is already active") from None
        return lock

    def status(self, key):
        directory = self.root / key
        run = self.receipt(key)
        if run.state == "running":
            try:
                lock = self.lock(aws=run.plan.aws is not None)
            except Conflict:
                return run
            with lock:
                if run.plan.aws:
                    return dispatch.refresh(directory, self.receipt(key), self.settings.tenant)
                # A worker and its supervisor both retain the lock. If neither
                # holds it, a persisted 'running' row is an interrupted run.
                run = self.receipt(key)
                if run.state == "running":
                    fail(directory, run, "worker_error")
        return run

    def inputs(self, request, synthetic_only):
        inputs = resolve(self.drafts, request)
        plan = inputs.plan
        if synthetic_only and plan.evidence_kind != "synthetic":
            raise Conflict("This workspace only runs synthetic examples")
        return inputs

    def describe(self, run, synthetic_only, *, explain, coverage):
        # Never re-dispatch, re-read training data on every poll, or derive evidence
        # from a newer draft. Old runs must remain readable after the source expires.
        lost = {("search", item.position) for row in run.history for item in row.losses or []}
        if run.confirmation:
            lost.update(("confirmation", x.position) for x in run.confirmation.losses or [])
        if (
            (coverage or explain)
            and (run.plan.order_balance or lost)
            and run.state in {"kept", "recommended"}
        ):
            request = Request.model_validate(run.plan.model_dump(include=set(Request.model_fields)))
            try:
                inputs = self.inputs(request, synthetic_only)
                if inputs.plan == run.plan:
                    refs = [
                        CaseReference(
                            stage=stage,
                            position=position,
                            case_id=getattr(inputs, stage)[position - 1]["id"],
                        )
                        for stage, position in sorted(lost)
                    ]
                    run = RunStatus(
                        **run.model_dump(),
                        order_coverage=inputs.order_coverage,
                        case_refs=refs or None,
                    )
            except (KeyError, IndexError, OSError, ValueError):
                # History stays readable. Never display unverified case IDs.
                pass
        return report(run) if explain else run

    def plan(self, request, synthetic_only, *, coverage=False):
        inputs = self.inputs(request, synthetic_only)
        if inputs.plan.aws:
            dispatch.preview(inputs)
        if coverage and inputs.order_coverage:
            return ReviewPlan(**inputs.plan.model_dump(), order_coverage=inputs.order_coverage)
        return inputs.plan

    def start(self, body, synthetic_only, actor, *, persist_intent=None):
        with preflight():
            inputs = self.inputs(body.request, synthetic_only)
            plan = inputs.plan
            if not plan.aws:
                require_local_compute()
            if body.approved_run_id != plan.run_id or body.approved_hold_cents != (
                plan.aws.hold_cents if plan.aws else None
            ):
                raise Conflict("Review the updated improvement plan")
        directory = self.root / plan.run_id
        if directory.exists():
            return self.status(plan.run_id)
        with preflight():
            lock = self.lock(aws=plan.aws is not None)
        try:
            if directory.exists():
                return self.receipt(plan.run_id)
            with preflight():
                if self.plan(body.request, synthetic_only) != plan:
                    raise Conflict("The improvement plan changed")
            directory.mkdir(mode=0o700)
            run = Run(plan=plan)
            approval = {"at": now(), "actor": actor}
            if plan.aws:
                approval["route_sha256"] = dispatch.bind(directory, inputs)
                run.phase = "checking"
            write(directory, run)
            (directory / "approval.json").write_bytes(encode(approval))
            with NamedTemporaryFile(dir=self.root, delete=False) as pointer:
                pointer.write(plan.run_id.encode())
            os.replace(pointer.name, self.root / f"{plan.draft_id}.latest")
            if plan.aws:
                # An ephemeral operator must persist approval and the recovery route
                # before the irreversible Invoke. Local operators already did so above.
                if persist_intent is not None:
                    persist_intent()
                return dispatch.submit(directory, run, self.settings.tenant)
            exe = os.environ.get("FARADAY_IMPROVEMENT_PYTHON", sys.executable)
            process = subprocess.Popen(
                [
                    exe,
                    "-P",
                    "-m",
                    "faraday_compute.improvement.worker",
                    str(self.data),
                    self.settings.tenant,
                    plan.run_id,
                ],
                env=environment(self.settings),
                cwd=directory,
                start_new_session=True,
                pass_fds=(lock.fileno(),),
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
            Thread(
                target=supervise, args=(process, directory, lock, plan.timeout_seconds), daemon=True
            ).start()
            lock = None  # ownership transferred to the supervisor
            return run
        except OSError:
            if (directory / "progress.json").exists():
                fail(directory, self.receipt(plan.run_id), "worker_error")
            raise Conflict(
                "Check local worker storage and the configured training Python"
            ) from None
        finally:
            if lock:
                lock.close()

    def history(self, draft):
        """Index only this exact revision. Reading the list never contacts a worker."""
        records = []
        if self.root.exists() and not self.root.is_symlink() and not self.root.parent.is_symlink():
            for directory in self.root.iterdir():
                if len(directory.name) != 64 or directory.is_symlink() or not directory.is_dir():
                    continue
                try:
                    run = read(directory)
                    plan = run.plan
                    if (
                        (directory / "approval.json").is_symlink()
                        or plan_digest(plan) != directory.name
                        or str(plan.draft_id) != str(draft["id"])
                        or plan.draft_digest != draft["digest"]
                        or plan.source_id != draft["source"]["id"]
                    ):
                        continue
                    at = datetime.fromisoformat(
                        json.loads((directory / "approval.json").read_bytes())["at"]
                    )
                except (OSError, KeyError, TypeError, ValueError):
                    continue
                records.append(
                    dict(
                        run_id=plan.run_id,
                        at=at.isoformat(),
                        state=run.state,
                        trials=plan.trials,
                        min_accuracy_pct=plan.min_accuracy_pct,
                    )
                )
        records.sort(key=lambda r: r["at"], reverse=True)
        return {"runs": records[:30], "has_older_runs": len(records) > 30}

    def latest(self, draft):
        path = self.root / f"{draft['id']}.latest"
        if self.root.parent.is_symlink() or self.root.is_symlink() or path.is_symlink():
            return None
        try:
            with path.open("rb") as stream:
                key = stream.read(65).decode("ascii")
            if not re.fullmatch("[a-f0-9]{64}", key):
                return None
            # catalog() already read this tenant's current draft. Never refresh AWS here.
            plan = read(self.root / key).plan
            if (
                str(plan.draft_id) == str(draft["id"])
                and plan.draft_digest == draft["digest"]
                and plan.source_id == draft["source"]["id"]
                and plan_digest(plan) == key
            ):
                return key
        except (OSError, KeyError, ValueError):
            pass
        return None

    def catalog(self, synthetic_only, draft_id=None, *, history=False):
        choices = profiles(self.settings.tenant)
        if not choices:
            return {"items": [], "truncated": False}
        result = (
            self.drafts.list(include_source=True)
            if draft_id is None
            else {"items": [self.drafts.get(draft_id)], "truncated": False}
        )
        items = []
        for draft in result["items"]:
            profile = selected_profile(choices, draft, synthetic_only)
            if not profile:
                continue
            spec, source = draft["spec"], draft["source"]
            route = profile.aws
            details = self.history(draft) if history and draft_id is not None else {}
            if details:
                # The latest pointer can still belong to the previous draft revision.
                latest = details["runs"][0]["run_id"] if details["runs"] else None
            else:
                latest = self.latest(draft)
            items.append(
                dict(
                    draft_id=draft["id"],
                    draft_digest=draft["digest"],
                    name=spec["name"],
                    method=spec["method"],
                    source_id=source["id"],
                    evidence_kind=source["evidence_kind"],
                    base_model_sha256=profile.base_model_sha256,
                    step_limit=profile.step_limit,
                    trial_limit=profile.trial_limit,
                    latest_run_id=latest,
                    **details,
                    **({"aws_preset": route.preset.model_dump(mode="json")} if route else {}),
                )
            )
        return {"items": items, "truncated": result["truncated"]}


def improvement_router(drafts):
    service = Improvements(drafts)
    router = APIRouter(prefix="/v1/improvements", tags=["Improvement"])

    @router.get("")
    def catalog(request: HTTPRequest, draft_id: UUID | None = None, history: bool = False):
        return service.catalog(request.app.state.synthetic_only, draft_id, history=history)

    @router.get("/draft-options")
    def draft_options(query: Annotated[SourceQuery, Query()], request: HTTPRequest):
        return options(drafts, query, request.app.state.synthetic_only)

    @router.post("/preview")
    def preview(body: Request, request: HTTPRequest, coverage: bool = False):
        return service.plan(body, request.app.state.synthetic_only, coverage=coverage)

    @router.post("", status_code=202)
    def start(body: Start, request: HTTPRequest, explain: bool = False, coverage: bool = False):
        try:
            run = service.start(
                body,
                request.app.state.synthetic_only,
                request.state.principal.get("email") or "operator-token",
                persist_intent=getattr(request.app.state, "persist_aws_intent", None),
            )
        except StartRejected as exc:
            raise HTTPException(
                409, str(exc), headers={"X-Faraday-Request-Accepted": "false"}
            ) from exc
        return service.describe(
            run, request.app.state.synthetic_only, explain=explain, coverage=coverage
        )

    @router.get("/{run_id}")
    def status(run_id: Digest, request: HTTPRequest, explain: bool = False, coverage: bool = False):
        run = service.status(run_id)
        return service.describe(
            run, request.app.state.synthetic_only, explain=explain, coverage=coverage
        )

    @router.get("/{run_id}/case")
    def case(
        run_id: Digest,
        request: HTTPRequest,
        stage: Literal["search", "confirmation"],
        trial: Annotated[int, Query(ge=1, le=12)],
        position: Annotated[int, Query(ge=1)],
        case_id: Annotated[str, Query(pattern=r"^(case-[a-f0-9]{40}|[a-f0-9]{64})$")],
    ):
        selected = Selection(
            run_id=run_id, trial=trial, stage=stage, position=position, case_id=case_id
        )
        # Read the saved receipt only. An inspection never polls a worker.
        return inspect_case(
            service, service.receipt(run_id), selected, request.app.state.synthetic_only
        )

    finals = FinalTests(service)

    @router.get("/{run_id}/final-test")
    def final_status(run_id: Digest):
        return finals.history(run_id)

    @router.post("/{run_id}/final-test/preview")
    def preview_final(run_id: Digest, request: HTTPRequest):
        return finals.preview(run_id, request.app.state.synthetic_only)

    @router.post("/{run_id}/final-test", status_code=202)
    def start_final(run_id: Digest, body: TestApproval, request: HTTPRequest):
        return finals.start(
            run_id,
            body,
            request.app.state.synthetic_only,
            request.state.principal.get("email") or "operator-token",
        )

    predictions = CheckpointPredictions(service)

    @router.post("/{run_id}/predict/preview")
    def preview_prediction(run_id: Digest, body: PredictionRequest, request: HTTPRequest):
        return predictions.preview(
            run_id,
            body,
            request.app.state.synthetic_only,
            request.state.principal.get("email") or "operator-token",
        )

    @router.post("/{run_id}/predict")
    def predict(run_id: Digest, body: CheckpointApproval, request: HTTPRequest):
        return predictions.predict(
            run_id,
            body,
            request.app.state.synthetic_only,
            request.state.principal.get("email") or "operator-token",
        )

    return router
