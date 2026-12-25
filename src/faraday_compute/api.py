from contextlib import asynccontextmanager, nullcontext
from dataclasses import replace
from threading import Event
from typing import Annotated

import yaml
from fastapi import Depends, FastAPI, HTTPException, Query, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse, Response
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from pydantic import ValidationError
from starlette.concurrency import run_in_threadpool

from . import (
    billing,
    compute_holds,
    managed_billing_batch,
    request_holds,
    workspace_budget,
    workspace_storage,
)
from .access import OperatorAuthentication, budget_admin
from .api_schema import register_json_models
from .body_limit import InferenceBodyLimit
from .budget_emails import BudgetEmails
from .checkpoint_share_api import share_router
from .checkpoint_sharing import CheckpointShares
from .cluster import ClusterProfile, ClusterSetup, check_cluster
from .compute_policy import cloud_only
from .config import Settings
from .cpu_revisions import PreviewRevision, SaveRevision
from .decision_api import decision_router
from .decisions import DecisionService
from .efficiency.api import study_router
from .environment_activity import EnvironmentActivity
from .environment_api import environment_router
from .environment_checks import ComparisonBlocked
from .environment_models import EnvironmentImport
from .environment_runs import ComparisonRuns
from .environment_service import EnvironmentService
from .follow_ups import FollowUpApproval, FollowUpRequest
from .improvement.api import improvement_router
from .inference import InferenceError, InferenceService
from .inference_api import inference_router
from .inference_credential_api import inference_credential_router
from .inference_credentials import InferenceCredentialError
from .kubernetes import ClusterError
from .learning_api import learning_router
from .local_lora.datasets import DatasetLabs, dataset_router
from .local_lora.issues import WORKER_HEADER, LocalWorkerConflict
from .local_lora.runs import LocalRuns, local_router
from .managed_api import managed_router
from .managed_controller import ManagedController
from .managed_files import read_file
from .managed_models import ManagedProfile
from .managed_runs import ManagedRuns
from .model_inventory import model_inventory_router
from .models import Approval, EvaluationSpec, ModelSpec, TrainingSpec
from .open_models import Results as OpenModelResults
from .open_models import Search as OpenModelSearch
from .open_models import search as search_open_models
from .prompt_comparisons import PromptSet, SendPrompt, StartComparison
from .provider_config import provider_catalog
from .providers import ProviderComparison
from .reply_drafts import ReplyDraft
from .reply_trials import ReplyTrialRequest
from .reviewed_uploads import ReviewedUpload
from .rollout_api import release_router
from .service import Service
from .source_api import EvalSuiteUpload, UploadSource, data_router
from .store import Conflict
from .studio_assets import STUDIO_DIRECTORY, StudioFiles, StudioHeaders
from .trace_api import trace_router
from .trace_credential_api import trace_credential_router
from .trace_credentials import TraceCredentialError
from .trace_environments import TraceEnvironments
from .trace_models import TraceCapture, TraceOutcome
from .trace_outcome_api import trace_outcome_router
from .trace_retention import TraceRetention
from .traces import TraceService
from .training_draft_api import training_draft_router
from .training_drafts import TrainingDrafts
from .training_input_api import training_input_router
from .training_records import TrainingRecords, training_record_router
from .validation import ValidationIssues, schema_fields, validation_details
from .workflow_cost_api import workflow_cost_router
from .workflow_cost_models import WorkflowCostSubmission
from .workflow_costs import WorkflowCosts
from .workflow_evaluation_api import workflow_evaluation_router
from .workflow_evaluation_models import WorkflowEvaluationSubmission
from .workspace_api import WorkspaceApps, workspace_router
from .workspaces import HOME, WorkspaceDirectory


def create_app(
    settings: Settings | None = None,
    service: Service | None = None,
    *,
    _directory=None,
    _draining=None,
    _placement=None,
    _read_only_canary=False,
) -> FastAPI:
    settings = settings or Settings.from_env()
    enable_private_mcp = _directory is None and settings.private_mcp
    if enable_private_mcp and (
        not settings.local_dataset_lora
        or not settings.local_lora_python
        or settings.managed_profile
        or settings.access_team
        or settings.access_audience
        or settings.access_emails
        or settings.studio_origin
    ):
        raise ValueError("Private MCP requires a standalone local dataset operator.")
    if len(settings.token) < 32:
        raise RuntimeError("Set FARADAY_API_TOKEN to a random token of at least 32 characters")
    managed_profile = (
        ManagedProfile.model_validate_json(read_file(settings.managed_profile))
        if settings.managed_profile
        else None
    )
    if _read_only_canary and (
        _directory is not None
        or _placement is not None
        or service is not None
        or not cloud_only()
        or settings.apply_enabled
        or not managed_profile
        or managed_profile.customer_cloud
        or managed_profile.compute.backend != "aws-sagemaker"
        or not managed_profile.compute.aws.synthetic_only
        or managed_profile.max_active_runs != 1
    ):
        raise ValueError("Canary requires an isolated, plan-only synthetic SageMaker profile")
    placement = None
    managed_settings = settings
    if _placement:
        # A named workspace gets controller authority only. The generic cluster
        # API keeps the child application's read-only, context-free settings.
        original, managed_profile = _placement
        if _directory is None or managed_profile.customer_cloud.workspace != settings.tenant:
            raise ValueError("Customer compute destination changed")
        managed_settings = replace(
            settings,
            managed_profile=original.managed_profile,
            context=original.context,
            apply_enabled=original.apply_enabled,
            network_policy_verified=original.network_policy_verified,
        )
    elif (
        managed_profile
        and managed_profile.customer_cloud
        and managed_profile.customer_cloud.workspace != HOME
    ):
        if _directory is not None or service is not None:
            raise ValueError("Use a dedicated operator for a named customer workspace")
        placement = (settings, managed_profile)
        settings = managed_settings = replace(
            settings,
            managed_profile=None,
            context="",
            apply_enabled=False,
            network_policy_verified=False,
        )
        managed_profile = None
    elif managed_profile and managed_profile.customer_cloud:
        # A Home connection also grants rights to managed runs only.
        if service is not None:
            raise ValueError("Use a dedicated operator for customer compute")
        settings = replace(settings, context="", apply_enabled=False, network_policy_verified=False)
    if managed_profile and managed_profile.tenant != settings.tenant:
        raise ValueError("Managed compute profile must belong to this workspace")
    service = service or Service(settings)
    bearer = HTTPBearer(auto_error=False)
    traces = TraceService(settings)
    retention = TraceRetention(traces)
    inference = InferenceService(settings)
    home = _directory is None
    authentication = OperatorAuthentication(
        settings,
        traces.credentials,
        inference.credentials,
        space=HOME if home else settings.tenant,
    )
    environments = EnvironmentService(settings, inference)
    comparisons = ComparisonRuns(environments)
    customer = managed_profile and managed_profile.customer_cloud
    if customer and managed_profile.compute.backend == "kubernetes":
        # The draft and its renderer must hash the same context. Planning
        # confers no permission to apply arbitrary cluster manifests.
        training_drafts = TrainingDrafts(replace(managed_settings, apply_enabled=False))
    else:
        training_drafts = TrainingDrafts(settings, service)
    directory = _directory or WorkspaceDirectory(settings)
    authentication.directory = directory
    synthetic_only = bool(managed_profile and managed_profile.synthetic_only(managed_settings))
    if home:
        # Legacy installation restrictions still cover child workspaces.
        directory.synthetic_only = synthetic_only and not customer
    managed = ManagedRuns(managed_settings, managed_profile, inference)
    controller = ManagedController(managed)
    local_compute = not cloud_only()
    lab = (
        LocalRuns(settings, controller)
        if home
        and local_compute
        and settings.local_lora_python
        and managed_profile
        and managed_profile.compute.backend == "local-qualification"
        else None
    )
    dataset_labs = (
        DatasetLabs(environments, controller)
        if home
        and local_compute
        and settings.local_lora_python
        and settings.local_dataset_lora
        and (not managed_profile or managed_profile.compute.backend == "local-qualification")
        else None
    )
    draining = _draining or Event()
    children = WorkspaceApps(directory, create_app, draining, placement=placement) if home else None
    emails = BudgetEmails(directory, HOME if home else settings.tenant, inference.store, draining)

    @asynccontextmanager
    async def canary_lifespan(app):
        # This private copy must not replay jobs, recover comparisons, or send email.
        try:
            if await run_in_threadpool(managed.journal.list, active=True):
                raise Conflict("Canary requires a copy without active runs")
            await run_in_threadpool(controller.backend.verify_destination)
            yield
        finally:
            await run_in_threadpool(inference.close)

    @asynccontextmanager
    async def lifespan(app):
        await run_in_threadpool(comparisons.start)
        try:
            await run_in_threadpool(controller.start)
            if dataset_labs:
                await run_in_threadpool(dataset_labs.open)
            if lab:
                await run_in_threadpool(lab.recover)
            retention.start()
            link = nullcontext()
            if enable_private_mcp:
                from .mcp.private import listen

                link = listen(app, settings)
            async with children or nullcontext(), link, emails.run():
                yield
        finally:
            try:
                try:
                    try:
                        if dataset_labs:
                            await run_in_threadpool(dataset_labs.close)
                    finally:
                        if lab:
                            await run_in_threadpool(lab.close)
                finally:
                    await run_in_threadpool(controller.close)
            finally:
                try:
                    await run_in_threadpool(comparisons.close)
                finally:
                    try:
                        await run_in_threadpool(inference.close)
                    finally:
                        await run_in_threadpool(retention.close)

    def authenticate(
        request: Request,
        credentials: Annotated[HTTPAuthorizationCredentials | None, Depends(bearer)],
    ):
        try:
            principal = authentication.authenticate(request, credentials)
        except HTTPException as exc:
            if authentication.keys is not None and not (exc.headers or {}).get(
                "X-Faraday-Permission"
            ):
                exc.headers = {**(exc.headers or {}), "X-Faraday-Authentication": "company"}
            raise
        if not home and request.url.path == "/v1/inference/credentials/members":
            raise HTTPException(403, "Chat-only sign-in is available in the home workspace")
        if (
            draining.is_set()
            and request.method not in {"GET", "HEAD", "OPTIONS"}
            and request.url.path != "/v1/operator/drain"
        ):
            raise HTTPException(
                503,
                "Workspace is restarting. This request was not started. Try again shortly.",
                headers={"Retry-After": "5", "X-Faraday-Request-Accepted": "false"},
            )
        return principal

    api = FastAPI(
        title="Faraday Compute",
        version="0.1.0",
        description="Customer-owned model training, serving and evaluation. Trusted operator API.",
        dependencies=[Depends(authenticate)],
        lifespan=canary_lifespan if _read_only_canary else lifespan,
    )
    api.add_middleware(InferenceBodyLimit)
    api.state.private_mcp = enable_private_mcp
    api.state.managed_runs = managed
    api.state.synthetic_only = directory.synthetic_only or synthetic_only
    api.state.workspace_name = directory.name(HOME if home else settings.tenant)
    if home:
        directory.checkpoint_shares = CheckpointShares(managed)
        api.include_router(workspace_router(directory))
        api.include_router(release_router(managed))
        api.include_router(study_router(settings.tenant))
        api.mount("/w", children)

    api.include_router(billing.billing_router(directory, HOME if home else settings.tenant))
    api.include_router(emails.router())
    api.include_router(share_router(directory.checkpoint_shares, HOME if home else settings.tenant))

    @api.get("/v1/workspace-budget", tags=["Workspaces"])
    def monthly_budget(request: Request, history: bool = False):
        admin = budget_admin(request)
        summary = workspace_budget.read(
            inference.store, history=history and admin, include_projects=admin, managed=managed
        )
        if settings.archive_usd_per_gib_month and budget_admin(request):
            summary["suggested_archive_usd_per_gib_month"] = settings.archive_usd_per_gib_month
        return summary

    @api.get("/v1/workspace-budget/storage", tags=["Workspaces"])
    def measure_storage(
        request: Request, query: Annotated[workspace_storage.Query, Query()]
    ) -> workspace_storage.Measurement:
        """Measure retained data and private saves. Excludes model archives. No budget changes."""
        if not budget_admin(request):
            raise HTTPException(403, "Ask a workspace admin to measure storage.")
        return workspace_storage.measure(settings, query)

    @api.get("/v1/workspace-budget/compute-holds", tags=["Workspaces"])
    def monthly_compute_holds(
        request: Request, filters: Annotated[compute_holds.Query, Query()]
    ) -> compute_holds.Page:
        if not budget_admin(request):
            raise HTTPException(403, "Ask a workspace admin to review compute holds.")
        return compute_holds.read(managed.journal, filters)

    @api.get("/v1/workspace-budget/aws-billing", tags=["Workspaces"])
    def aws_billing_eligibility(
        request: Request, filters: Annotated[managed_billing_batch.Query, Query()]
    ) -> managed_billing_batch.Page:
        if not budget_admin(request):
            raise HTTPException(403, "Ask a workspace admin to review compute holds.")
        return managed_billing_batch.review_page(managed.journal, filters)

    @api.get("/v1/workspace-budget/request-holds", tags=["Workspaces"])
    def monthly_request_holds(
        request: Request, filters: Annotated[request_holds.Query, Query()]
    ) -> request_holds.Page:
        if not budget_admin(request):
            raise HTTPException(403, "Ask a workspace admin to review request holds.")
        return request_holds.read(inference.store, filters)

    @api.get("/v1/workspace-budget/notice", tags=["Workspaces"])
    def monthly_budget_notice(request: Request):
        if not budget_admin(request):
            raise HTTPException(403, "Budget notices are for workspace admins.")
        return {"alert": workspace_budget.notice(inference.store).get("budget_alert")}

    @api.get("/v1/workspace-budget/preview", tags=["Workspaces"])
    def preview_monthly_budget(
        request: Request,
        reset_day: Annotated[int, Query(ge=1, le=31)],
        include_projects: bool = False,
    ):
        if not budget_admin(request):
            raise HTTPException(403, "Ask a workspace admin to preview budget changes.")
        return workspace_budget.preview(
            inference.store, reset_day, include_projects=include_projects
        )

    @api.post("/v1/workspace-budget", tags=["Workspaces"])
    def change_monthly_budget(request: Request, body: workspace_budget.Change):
        if not budget_admin(request):
            raise HTTPException(403, "Ask a workspace admin to change the monthly budget.")
        principal = request.state.principal

        def authorize(db):
            if principal["method"] != "operator_token":
                directory.require_active_admin(
                    db,
                    HOME if home else settings.tenant,
                    principal["email"],
                    getattr(request.state, "workspace_member_id", None),
                )

        summary = workspace_budget.save(
            inference.store,
            body,
            principal["email"] or "operator-token",
            managed=managed,
            authorize=authorize,
        )
        if settings.archive_usd_per_gib_month:
            summary["suggested_archive_usd_per_gib_month"] = settings.archive_usd_per_gib_month
        return summary

    @api.get("/v1/session")
    def session(request: Request):
        return {"role": "operator", **request.state.principal, "tenant": settings.tenant}

    studio = StudioFiles(STUDIO_DIRECTORY)

    api.add_middleware(StudioHeaders, studio=studio)

    if _read_only_canary:
        # Do not expose workspace mounts, controller actions, docs or Studio writes.
        reads = {
            "/v1/managed-runs/catalog",
            "/v1/environments/worker",
            "/v1/inference/requests",
            "/v1/session",
        }

        @api.middleware("http")
        async def canary_reads(request: Request, call_next):
            if request.method != "GET" or request.scope["path"] not in reads:
                return Response(status_code=404)
            result = await call_next(request)
            result.headers["X-Faraday-Canary"] = "read-only"
            return result

    @api.exception_handler(Conflict)
    def conflict(_, exc):
        headers = {WORKER_HEADER: exc.reason} if isinstance(exc, LocalWorkerConflict) else {}
        return JSONResponse(status_code=409, content={"detail": str(exc)}, headers=headers)

    @api.exception_handler(ComparisonBlocked)
    def comparison_blocked(_, exc):
        return JSONResponse(
            status_code=409,
            content={"detail": str(exc), "comparison_issues": exc.issues},
        )

    @api.exception_handler(TraceCredentialError)
    @api.exception_handler(InferenceCredentialError)
    def credential_error(_, exc):
        delay = exc.retry_after if isinstance(exc, TraceCredentialError) else 60
        return JSONResponse(
            status_code=exc.status,
            content={"detail": str(exc)},
            headers={"Retry-After": str(delay)} if exc.status == 429 else {},
        )

    @api.exception_handler(FileNotFoundError)
    @api.exception_handler(KeyError)
    def missing(_, exc):
        return JSONResponse(status_code=404, content={"detail": "Resource not found"})

    @api.exception_handler(ValueError)
    def invalid(_, exc):
        return JSONResponse(status_code=422, content={"detail": str(exc)})

    @api.exception_handler(RequestValidationError)
    @api.exception_handler(ValidationError)
    @api.exception_handler(ValidationIssues)
    def invalid_fields(_, exc):
        errors = exc.issues if isinstance(exc, ValidationIssues) else exc.errors()
        return JSONResponse(
            status_code=422,
            content={"detail": validation_details(errors, schema_fields(api.openapi()))},
        )

    @api.exception_handler(ClusterError)
    def cluster_error(_, exc):
        return JSONResponse(status_code=503, content={"detail": str(exc)})

    @api.exception_handler(InferenceError)
    def inference_error(_, exc):
        return JSONResponse(
            status_code=exc.status,
            content={
                "detail": str(exc),
                "request_id": exc.request_id,
                **(
                    {"code": exc.code}
                    if exc.code in {"monthly_budget", "order_input", "order_review"}
                    else {}
                ),
            },
            headers={"X-Faraday-Request-ID": exc.request_id} if exc.request_id else {},
        )

    @api.get("/healthz")
    def health():
        if draining.is_set():
            return JSONResponse(status_code=503, content={"status": "draining"})
        return {"status": "ok", "mode": "apply-enabled" if settings.apply_enabled else "plan-only"}

    @api.get("/livez")
    def live():
        # Draining is intentional, not a reason for liveness to kill an answer.
        return {"status": "ok"}

    @api.post("/v1/operator/drain")
    def drain():
        if not home:
            raise HTTPException(403, "Only the installation can drain this server.")
        # Process-local and one-way. Restarting clears it; durable run/budget state
        # is untouched. In-flight requests already admitted above can finish.
        draining.set()
        return {"status": "draining"}

    @api.post("/v1/plans", status_code=201)
    def create(spec: ModelSpec | EvaluationSpec | TrainingSpec):
        return service.create(spec)

    @api.post("/v1/inference/open-models/search", tags=["Inference"])
    def open_models(body: OpenModelSearch) -> OpenModelResults:
        """Search this workspace. No model downloads, endpoint probes or spending."""
        return search_open_models(body, inference.endpoints(), managed.catalog())

    @api.get("/v1/providers")
    def providers():
        return provider_catalog()

    @api.post("/v1/providers/configuration")
    def provider_configuration(body: ProviderComparison):
        return body.configuration().model_dump(mode="json")

    @api.get("/v1/plans")
    def plans():
        return service.list()

    @api.get("/v1/plans/{plan_id}")
    def get(plan_id: str):
        plan = service.get(plan_id)
        return {**plan, "source_eligibility": service.eligibility.inspect_plan(plan)}

    @api.get("/v1/plans/{plan_id}/manifests")
    def manifests(plan_id: str, foundation_only: bool = False):
        plan = service.get(plan_id)
        if not foundation_only:
            service.eligibility.require_plan(plan)
        resources = plan["manifests"]
        if foundation_only:
            resources = [
                item for item in resources if item["kind"] not in ("Job", "Deployment", "Service")
            ]
        return Response(
            yaml.safe_dump_all(resources, sort_keys=False),
            media_type="application/yaml",
            headers={"Content-Disposition": f'attachment; filename="{plan_id}.yaml"'},
        )

    @api.post("/v1/plans/{plan_id}/approve")
    def approve(plan_id: str, body: Approval):
        return service.approve(plan_id, body.digest)

    @api.post("/v1/plans/{plan_id}/apply")
    def apply(plan_id: str):
        return service.apply(plan_id)

    @api.get("/v1/plans/{plan_id}/status")
    def observe(plan_id: str):
        return service.observe(plan_id)

    @api.get("/v1/plans/{plan_id}/events")
    def events(plan_id: str):
        service.get(plan_id)
        return service.store.events(plan_id)

    @api.delete("/v1/plans/{plan_id}")
    def delete(plan_id: str):
        return service.delete(plan_id)

    @api.get("/v1/plans/{plan_id}/results")
    def results(plan_id: str):
        return service.results(plan_id)

    @api.get("/v1/release-check")
    def release_check(model_id: str, evaluation_id: str, baseline_id: str | None = None):
        return service.release_check(model_id, evaluation_id, baseline_id)

    # Inference has already verified the learning owner for this workspace.
    # Its Store checks out a fresh connection per operation.
    api.include_router(learning_router(inference.learning))
    api.include_router(inference_router(inference, draining, traces))
    api.include_router(
        environment_router(
            environments, comparisons, EnvironmentActivity(environments, training_drafts)
        )
    )
    api.include_router(workflow_cost_router(WorkflowCosts(environments)))
    api.include_router(workflow_evaluation_router(environments.evaluations))
    api.include_router(
        trace_router(traces, retention, TraceEnvironments(traces, environments.artifacts))
    )
    api.include_router(trace_credential_router(traces.credentials))
    api.include_router(inference_credential_router(inference.credentials))
    api.include_router(trace_outcome_router(traces.outcomes))
    api.include_router(training_draft_router(training_drafts))
    api.include_router(improvement_router(training_drafts))
    api.include_router(training_record_router(TrainingRecords(settings)))
    api.include_router(
        managed_router(managed, local_lora=bool(lab), local_dataset_lora=bool(dataset_labs))
    )
    if dataset_labs:
        api.include_router(dataset_router(dataset_labs))
    if lab:
        api.include_router(local_router(lab))
    api.include_router(model_inventory_router(managed))
    api.include_router(training_input_router(service))
    api.include_router(data_router(settings, environments, comparisons))
    api.include_router(decision_router(DecisionService(inference.learning)))
    setup = ClusterSetup(settings)

    @api.get("/v1/cluster/check")
    def cluster_check():
        return check_cluster(settings)

    @api.get("/v1/cluster/profiles")
    def cluster_profiles():
        return setup.list()

    @api.post("/v1/cluster/profiles", status_code=201)
    def save_cluster_profile(body: ClusterProfile):
        return setup.save(body)

    @api.get("/v1/plans/{plan_id}/preparation")
    def preparation(plan_id: str, profile_id: str):
        plan = service.get(plan_id)
        service._verify(plan)
        return setup.prepare(plan, profile_id)

    # Static UI is public, like /docs. Every operational API route still authenticates.
    api.mount("/studio", studio, name="studio")
    register_json_models(
        api,
        [
            TraceCapture,
            TraceOutcome,
            EnvironmentImport,
            UploadSource,
            ReplyDraft,
            FollowUpRequest,
            FollowUpApproval,
            PromptSet,
            SendPrompt,
            ReplyTrialRequest,
            StartComparison,
            ReviewedUpload,
            EvalSuiteUpload,
            PreviewRevision,
            SaveRevision,
            WorkflowCostSubmission,
            WorkflowEvaluationSubmission,
        ],
    )
    return api
