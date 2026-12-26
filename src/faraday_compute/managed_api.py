"""Authenticated managed runs. The destination and compute catalog are host-owned."""

import hashlib
import os
import re
import stat
from pathlib import Path
from threading import Lock
from typing import Annotated, Literal
from uuid import UUID

from fastapi import APIRouter, HTTPException, Query, Request, Response
from fastapi.responses import StreamingResponse
from starlette.background import BackgroundTask

from .budget_sessions import BudgetSessions, budget_sessions
from .checkpoint_plan import MAX_CANDIDATES, CheckpointPlan, MatchedCheckPlan, plan_checks
from .db import DatabaseError
from .inference_budget import InferenceBudget
from .learning_models import Name
from .lora_transfer import AdapterReview, review_adapter
from .managed_meter import MeterRequest, PendingStop, TrainingMeter, verify_training_meter
from .managed_models import (
    ConnectionCheck,
    EvaluateSavedModel,
    ManagedDraftRunCreate,
    ManagedRunCreate,
    ManagedRunOptions,
    ServeSavedModel,
)
from .managed_recovery import (
    CheckedStep,
    StepChoice,
    StepCleanupPreview,
    StepCleanupRequest,
    StepPage,
    list_steps,
    preview_step_cleanup,
    verified_checkpoint,
)
from .managed_serving import SavedServing
from .managed_workflow import check_version
from .model_snapshot import plain_path
from .store import record_download


def profile_header(request: Request, *, required=False):
    pinned = request.headers.getlist("X-Faraday-Profile-SHA256")
    if not pinned and not required:
        return None
    if len(pinned) != 1 or not re.fullmatch(r"[0-9a-f]{64}", pinned[0]):
        raise HTTPException(
            409, "Compute settings changed. Refresh Studio and review the run again."
        )
    return pinned[0]


def workspace_policy(request: Request, tenant: str):
    """The current workspace's upload rules, including directory restrictions."""
    return {
        "tenant": tenant,
        "workspace_role": getattr(request.state, "workspace_role", "admin"),
        "synthetic_only": request.app.state.synthetic_only,
        "eval_suites": request.app.state.managed_runs.profile is None,
    }


def managed_router(runs, *, local_lora=False, local_dataset_lora=False):
    saved = SavedServing(runs)
    router = APIRouter(prefix="/v1/managed-runs", tags=["Managed training"])

    def actor(request):
        return request.state.principal.get("email") or "operator-token"

    def submitter(request):
        if request.state.principal.get("method") == "operator_token":
            return "operator"
        return getattr(request.state, "workspace_member_id", None)

    def call(fn, *args, **kwargs):
        try:
            return fn(*args, **kwargs)
        except (DatabaseError, OSError):
            raise HTTPException(
                503, "Could not confirm the operation. Check this run before retrying"
            ) from None

    @router.get("/catalog")
    def catalog(request: Request, response: Response, include_workspace_policy: bool = False):
        result = call(runs.catalog)
        if include_workspace_policy:
            # Bind the policy and profile to the same operator restart without
            # re-reading the artifact inventory or fetching unrelated records.
            response.headers["Cache-Control"] = "no-store"
            result["workspace_policy"] = workspace_policy(request, runs.settings.tenant)
        if local_dataset_lora:
            result["local_dataset_lora"] = True
        if local_lora:
            result["local_lora"] = True
        return result

    connection_check = Lock()

    @router.post("/verify-connection")
    def verify_connection(
        request: Request, response: Response, body: ConnectionCheck | None = None
    ):
        """Read the customer account and storage. Does not allocate, reserve or submit work."""
        pin = profile_header(request, required=True)
        if not connection_check.acquire(blocking=False):
            raise HTTPException(409, "A connection check is already running. Try again shortly.")
        try:
            result = runs.verify_customer_connection(
                pin,
                model=body.model if body else None,
                gpu_quotas=body.gpu_quotas if body else False,
                allow_setup=True,
            )
            response.headers["Cache-Control"] = "no-store"
            return result
        finally:
            connection_check.release()

    @router.post("/inference-budget", status_code=201)
    def create_inference_budget(body: InferenceBudget, request: Request):
        """Create only the missing budget in the reviewed customer profile. No GPU or holds."""
        runs.check_profile(profile_header(request, required=True))
        profile = runs.profile
        if (
            not profile
            or not profile.customer_cloud
            or runs.placement_blocked()
            or body.name != profile.inference_budget
            or body.project != profile.project
        ):
            raise HTTPException(
                409, "Check the budget and project in the connected compute profile."
            )
        return call(runs.inference.budgets.create, body)

    @router.post("/prepare")
    def prepare(
        body: ManagedRunOptions | ManagedRunCreate,
        request: Request,
        compare_to: UUID | None = None,
        include_blocked: bool = False,
        include_capacity_retry: bool = False,
    ):
        """Check a compact LoRA recipe or a complete run. No reservation or GPU allocation."""
        return review(
            request,
            body,
            compare_to,
            include_blocked,
            include_capacity_retry=include_capacity_retry,
        )

    def review(request, body, compare_to, include_blocked, **options):
        runs.check_profile(profile_header(request))
        pin = workflow_header(request)
        quote = call(
            runs.prepare, body, compare_to.hex if compare_to else None, include_blocked, **options
        )
        check_version(pin, quote.get("workflow"))
        # A model name alone cannot identify the reviewed weights and placement.
        if runs.profile.customer_cloud:
            quote = {**quote, "customer_compute": runs.profile.customer_cloud.summary()}
        return {**quote, "profile_sha256": runs.profile_sha256()}

    @router.get("")
    def listing():
        return call(runs.list)

    @router.get("/budget-sessions", response_model_exclude_none=True)
    def sessions(budget: Name, response: Response) -> BudgetSessions:
        """Check active runs tied to a request budget, including pending shutdowns."""
        response.headers["Cache-Control"] = "no-store"
        return call(budget_sessions, runs.journal, budget)

    def launch_profile(request: Request):
        # Customer accounts and Studio must always use a reviewed destination.
        browser = request.state.principal.get("method") == "cloudflare_access"
        return profile_header(
            request, required=browser or bool(runs.profile and runs.profile.customer_cloud)
        )

    def workflow_header(request: Request):
        versions = request.headers.getlist("X-Faraday-Workflow-SHA256")
        if versions and (len(versions) != 1 or not re.fullmatch(r"[0-9a-f]{64}", versions[0])):
            raise HTTPException(409, "Check the workflow version and review the run again.")
        return versions[0] if versions else None

    @router.post("", status_code=202)
    def create(body: ManagedRunCreate, request: Request):
        return call(
            runs.submit,
            body,
            actor(request),
            launch_profile(request),
            workflow_header(request),
            submitted_by=submitter(request),
        )

    @router.get("/drafts/{identifier}")
    def draft(identifier: UUID):
        return call(runs.draft, str(identifier))

    @router.post("/drafts/{identifier}/prepare")
    def prepare_draft(
        identifier: UUID,
        body: ManagedDraftRunCreate,
        request: Request,
        compare_to: UUID | None = None,
        include_blocked: bool = False,
    ):
        """Check a saved revision and its allowances without reserving compute."""
        return review(request, body, compare_to, include_blocked, draft_id=str(identifier))

    @router.post("/drafts/{identifier}", status_code=202)
    def submit_draft(identifier: UUID, body: ManagedDraftRunCreate, request: Request):
        return call(
            runs.submit_draft,
            str(identifier),
            body,
            actor(request),
            launch_profile(request),
            reviewed_workflow=workflow_header(request),
            submitted_by=submitter(request),
        )

    @router.get("/{identifier}")
    def detail(identifier: UUID, compare_to: UUID | None = None, include_cases: bool = False):
        """Keep any separate checkpoint result distinct from the original run and its cases."""
        return call(
            runs.get,
            identifier.hex,
            compare_to.hex if compare_to else None,
            include_cases=include_cases,
            include_recovery=True,
        )

    @router.get(
        "/{identifier}/training-steps", response_model=StepPage, response_model_exclude_unset=True
    )
    def training_steps(
        identifier: UUID,
        before: int | None = Query(None, gt=0, le=10000),
        include_storage: bool = False,
    ):
        """Optionally total the entire run's private save receipts, independent of the page."""
        return call(list_steps, runs, identifier.hex, before, include_storage=include_storage)

    @router.post("/{identifier}/training-steps/cleanup-preview", response_model=StepCleanupPreview)
    def preview_saves(identifier: UUID, body: StepCleanupRequest, response: Response):
        """Review private save retention at midnight UTC. This never expires or deletes files."""
        response.headers["Cache-Control"] = "no-store"
        return call(preview_step_cleanup, runs, identifier.hex, body)

    @router.post("/{identifier}/training-steps/verify", response_model=CheckedStep)
    def check_step(identifier: UUID, body: StepChoice):
        """Verify one retained training step. This cannot start or modify a job."""
        checked, _ = call(verified_checkpoint, runs, identifier.hex, body)
        return checked

    @router.post("/{identifier}/stop")
    def stop(identifier: UUID, request: Request):
        return call(runs.stop, identifier.hex, actor(request))

    def check_saved_quote(request, fn, *args, **kwargs):
        pin = profile_header(request)
        runs.check_profile(pin)
        result = call(fn, *args, **kwargs)
        if pin is None:
            return result
        runs.check_profile(pin)
        runs.check_profile(result.get("profile_sha256"))
        return {**result, "profile_sha256": pin}

    @router.get("/{identifier}/serve")
    def quote(
        identifier: UUID,
        request: Request,
        serving_seconds: int = Query(900, ge=1, le=86400),
        serving_requests: int = Query(1, ge=1, le=9999),
        idle_seconds: int = Query(0, ge=0, le=86400),
        prefer_warm: bool = False,
        ready_at: int | None = Query(None, gt=0, le=4102444800),
        l4_only: bool = False,
        include_blocked: bool = False,
    ):
        """Inspect capacity with include_blocked. Blocked sessions have no start token."""
        return check_saved_quote(
            request,
            saved.quote,
            identifier.hex,
            serving_seconds,
            serving_requests,
            idle_seconds,
            prefer_warm,
            ready_at,
            l4_only,
            include_blocked=include_blocked,
        )

    @router.post("/{identifier}/serve", status_code=202)
    def serve(identifier: UUID, body: ServeSavedModel, request: Request):
        return call(saved.submit, identifier.hex, body, actor(request))

    @router.get("/{identifier}/recheck-plan", response_model=CheckpointPlan | MatchedCheckPlan)
    def review_checks(
        identifier: UUID,
        request: Request,
        response: Response,
        candidate: Annotated[list[UUID], Query(min_length=1, max_length=MAX_CANDIDATES)],
        include_execution: bool = False,
        matched: bool = False,
    ):
        """Price the missing full-test checks without reserving funds or authorizing starts."""
        response.headers["Cache-Control"] = "no-store"
        pin = profile_header(request, required=True)
        runs.check_profile(pin)
        result = call(
            plan_checks, saved, [identifier.hex, *(key.hex for key in candidate)], matched=matched
        )
        if result["profile_sha256"] != pin:
            raise HTTPException(409, "Refresh the compute settings and try again.")
        if not matched and not include_execution:
            # Previously released MCP clients reject unknown fields.
            result.pop("settings_sha256")
        return result

    @router.get("/{identifier}/recheck")
    def quote_evaluation(
        identifier: UUID,
        request: Request,
        target: Literal["base", "checkpoint"],
        match_with: UUID | None = None,
        serving_seconds: int = Query(900, ge=1, le=86400),
        include_blocked: bool = False,
    ):
        """Review one held-out evaluation. A blocked review has no start token."""
        return check_saved_quote(
            request,
            saved.quote_evaluation,
            identifier.hex,
            target,
            serving_seconds,
            match_with=match_with.hex if match_with else None,
            include_blocked=include_blocked,
        )

    @router.post("/{identifier}/recheck", status_code=202)
    def recheck(identifier: UUID, body: EvaluateSavedModel, request: Request):
        """Run the exact reviewed evaluation and stop before publication."""
        return call(saved.submit, identifier.hex, body, actor(request))

    @router.get("/{identifier}/events")
    def events(identifier: UUID):
        return call(runs.events, identifier.hex)

    @router.post("/{identifier}/training-meter/verify", response_model=TrainingMeter | PendingStop)
    def training_meter(identifier: UUID, body: MeterRequest, request: Request):
        """Verify billable time and cleanup for a held job. Leaves both holds unchanged."""
        if (
            request.state.principal["method"] != "operator_token"
            and getattr(request.state, "workspace_role", None) != "admin"
        ):
            raise HTTPException(403, "Workspace administrator access required")
        return call(verify_training_meter, runs, identifier.hex, body.revision)

    @router.get("/{identifier}/samples")
    def samples(identifier: UUID, request: Request, include_text: bool = False):
        """Intermediate development results. Only admins may inspect prompts and answers."""
        from .development_samples import results

        if include_text and (
            request.state.principal["method"] != "operator_token"
            and getattr(request.state, "workspace_role", None) != "admin"
        ):
            raise HTTPException(403, "Workspace administrator access required")
        return call(results, runs, identifier.hex, include_text=include_text)

    @router.get("/{identifier}/metrics")
    def metrics(identifier: UUID):
        return call(runs.metrics, identifier.hex)

    @router.get("/{identifier}/artifact")
    def artifact(identifier: UUID):
        return call(runs.artifact, identifier.hex)

    @router.get("/{identifier}/adapter-review", response_model=AdapterReview)
    def adapter_review(identifier: UUID, include_manifest: bool = False):
        """Review LoRA and optionally return the same manifest for independent checks."""
        return call(review_adapter, runs, identifier.hex, include_manifest=include_manifest)

    @router.get("/{identifier}/adapter")
    def adapter(identifier: UUID):
        """Bound manifest for a checked LoRA pair. Does not verify merged weights."""
        return call(runs.export_adapter, identifier.hex)[0]

    @router.get("/{identifier}/adapter/{filename}")
    def adapter_file(identifier: UUID, filename: str, request: Request):
        if filename not in ("adapter_config.json", "adapter_model.safetensors"):
            raise HTTPException(404, "Adapter file not found")
        manifest, folder = call(runs.export_adapter, identifier.hex)
        return download(request, identifier, filename, folder, manifest["adapter"]["files"])

    @router.get("/{identifier}/files/{filename:path}")
    def weights(identifier: UUID, filename: str, request: Request):
        manifest, folder = call(runs.export, identifier.hex)
        allowed = {
            f"{prefix}/{name}": info
            for prefix, key in (("merged", "model"), ("adapter", "adapter"))
            for name, info in manifest[key]["files"].items()
        }
        return download(request, identifier, filename, folder, allowed)

    def download(request, identifier, filename, folder, allowed):
        if filename not in allowed:
            raise HTTPException(404, "Model file not found")
        path = plain_path(folder / filename)
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        stream = os.fdopen(fd, "rb")
        try:
            before = os.fstat(stream.fileno())
            expected = allowed[filename]
            if not stat.S_ISREG(before.st_mode) or before.st_size != expected["bytes"]:
                raise ValueError("Exported model file changed")
            digest = hashlib.file_digest(stream, "sha256").hexdigest()
            after = os.fstat(stream.fileno())
            if digest != expected["sha256"] or before.st_mtime_ns != after.st_mtime_ns:
                raise ValueError("Exported model file changed")
            stream.seek(0)
            with runs.store.connection() as db:
                db.execute("BEGIN IMMEDIATE")
                runs.artifact_access(runs.journal.get(identifier.hex, db), db=db)
                record_download(
                    db, runs.settings.tenant, "models", identifier.hex, filename, actor(request)
                )
        except BaseException:
            stream.close()
            raise

        def chunks():
            try:
                while chunk := stream.read(1024 * 1024):
                    runs.artifact_access(runs.journal.get(identifier.hex))
                    yield chunk
            finally:
                stream.close()

        return StreamingResponse(
            chunks(),
            media_type="application/octet-stream",
            headers={
                "Content-Disposition": f'attachment; filename="{Path(filename).name}"',
                "Content-Length": str(after.st_size),
                "X-Faraday-SHA256": digest,
            },
            background=BackgroundTask(stream.close),
        )

    return router
