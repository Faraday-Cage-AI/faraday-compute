"""Authenticated imports and explicit, bounded benchmark execution."""

from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Header, HTTPException, Query, Request
from fastapi.responses import JSONResponse
from starlette.concurrency import run_in_threadpool

from .access import budget_admin
from .api_examples import ENVIRONMENT_EXAMPLES
from .api_schema import json_request
from .company_example import CompanyExample, company_example, preview
from .connectors import strict_json
from .dataset_changes import changes, compare_saved
from .dataset_environment import from_dataset
from .dataset_history import history
from .environment_checks import ComparisonAdmission
from .environment_demo import example
from .environment_models import (
    DatasetEnvironment,
    EnvironmentBenchmark,
    EnvironmentImport,
    EnvironmentReview,
    EnvironmentRun,
    EnvironmentSpec,
    EnvironmentSubmission,
)
from .environment_regrade import Grader, SaveRegrade, regrade, regrade_capture
from .environment_reply_review import ReplyReview, review_replies
from .environment_runs import ComparisonRuns
from .environment_service import EnvironmentService
from .inference_api import RUN_KEY_HEADERS, read_personal_key
from .learning_models import Digest, Name
from .workflow_comparisons import WorkflowComparisons

PERSONAL_KEY_PARAMETERS = [
    {
        "name": name,
        "in": "header",
        "required": False,
        "schema": {"type": "string", "format": "password", "writeOnly": True},
        "description": f"Required for personal {provider} runs only.",
    }
    for provider, name in RUN_KEY_HEADERS.items()
]


def comparison_keys(request, providers=()):
    headers = request.headers
    supplied = {provider for provider, name in RUN_KEY_HEADERS.items() if name in headers}
    if (
        supplied != set(providers)
        or "X-Faraday-Provider-Key" in headers
        or "X-Faraday-Provider" in headers
    ):
        raise HTTPException(422, "Supply the selected provider keys only when submitting a run.")
    return {
        provider: read_personal_key(provider, headers.getlist(RUN_KEY_HEADERS[provider]))
        for provider in supplied
    }


def review_actor(request: Request):
    principal = request.state.principal
    if getattr(request.state, "workspace_role", "admin") != "viewer":
        if principal["method"] == "operator_token":
            return "operator-token"
        if principal["method"] == "cloudflare_access" and principal.get("email"):
            return principal["email"]
    raise HTTPException(403, "Sign in as a workspace operator to review replies.")


def environment_router(service: EnvironmentService, comparisons: ComparisonRuns, activity):
    router = APIRouter(prefix="/v1/environments", tags=["Workflow environments"])

    @router.get("")
    def listing():
        return service.list()

    @router.get("/reports")
    def reports():
        return service.reports()

    @router.get("/datasets/{dataset_id}/benchmarks")
    def dataset_benchmarks(
        dataset_id: Digest,
        offset: Annotated[int, Query(ge=0, le=2**31 - 1)] = 0,
        limit: Annotated[int, Query(ge=1, le=50)] = 20,
    ):
        """Read this dataset version's saved scores and charges. Makes no model requests."""
        try:
            return history(service, dataset_id, offset, limit)
        except FileNotFoundError:
            raise HTTPException(404, "Dataset unavailable") from None

    @router.get("/datasets/{dataset_id}/benchmarks/changes")
    def dataset_changes(
        dataset_id: Digest,
        run_id: UUID,
        baseline: Name,
        candidate_run_id: UUID,
        candidate: Name,
    ):
        """Compare two saved scores by measured task and repeat. Does not call a model."""
        try:
            return changes(
                service, dataset_id, str(run_id), baseline, str(candidate_run_id), candidate
            )
        except FileNotFoundError:
            raise HTTPException(404, "Dataset unavailable") from None

    @router.get("/datasets/{dataset_id}/benchmarks/baseline")
    def dataset_baseline(
        dataset_id: Digest,
        run_id: UUID,
        baseline: Name,
        candidate_run_id: Annotated[list[UUID], Query(min_length=1, max_length=12)],
        candidate: Annotated[list[Name], Query(min_length=1, max_length=12)],
    ):
        """Compare up to twelve saved scores. Pair candidate run IDs and endpoints in order."""
        if len(candidate_run_id) != len(candidate):
            raise HTTPException(422, "Provide a run ID for each candidate.")
        pairs = [(str(run), name) for run, name in zip(candidate_run_id, candidate, strict=True)]
        try:
            return compare_saved(service, dataset_id, str(run_id), baseline, pairs)
        except FileNotFoundError:
            raise HTTPException(404, "Dataset unavailable") from None

    @router.get("/reports/{run_id}")
    def report(run_id: UUID):
        return service.report(str(run_id))

    @router.get("/reports/{run_id}/regrades")
    def preview_regrade(run_id: UUID, grader: Grader = "text-v1"):
        """Preview changes and see saved grades. No answers or model calls."""
        return regrade(service, str(run_id), grader)

    @router.post("/reports/{run_id}/regrades")
    def save_regrade(run_id: UUID, body: SaveRegrade):
        """Save an approved development scorecard without changing the original grades."""
        return regrade(service, str(run_id), body.grader, save=body)

    @router.post("/reports/{run_id}/reply-review")
    def reply_review(run_id: UUID, body: ReplyReview, request: Request):
        """Review blind pairs or inspect a miss after voting. No additional model calls."""
        return review_replies(service, str(run_id), review_actor(request), body)

    @router.get("/reports/{run_id}/paired-comparison")
    def paired_comparison(run_id: UUID, baseline: Name | None = None):
        """Explore paired differences in saved evidence. No model requests or release decision."""
        return WorkflowComparisons(service).get(str(run_id), baseline)

    @router.get("/reports/{run_id}/task-economics")
    def task_economics(
        run_id: UUID,
        deadline_ms: Annotated[int, Query(ge=1, le=600_000)],
        baseline: Name | None = None,
    ):
        """Compare cost per correct, on-time trial from saved evidence. No model calls."""
        return WorkflowComparisons(service).get(str(run_id), baseline, deadline_ms=deadline_ms)

    @router.get("/worker")
    def worker():
        return comparisons.status()

    @router.post("/from-dataset", status_code=201)
    def dataset_environment(body: DatasetEnvironment):
        """Keep the original group splits. Saves a separate copy without calling any model."""
        try:
            return from_dataset(service, body.dataset)
        except FileNotFoundError:
            raise HTTPException(404, "Dataset unavailable") from None

    @router.post("/reports/{run_id}/stop")
    def stop(run_id: UUID, request: Request):
        actor = request.state.principal.get("email") or "operator-token"
        return comparisons.stop(str(run_id), actor)

    @router.post(
        "/imports",
        status_code=201,
        summary="Import reviewed workflow tasks",
        description="Operator-only import. Use the current workspace tenant and approved "
        "training/evaluation rights. Tool calls replay recorded results; no live system or "
        "model is invoked. Importing creates a separate retained package, not a training job.",
        openapi_extra=json_request(
            EnvironmentImport,
            examples=ENVIRONMENT_EXAMPLES,
            limit=2_097_152,
            description="Maximum 2 MiB request. JSONL content is at most 1,048,576 characters. "
            "Provide reviewed independent business groups for nonempty train/dev/test partitions. "
            "Trace-export imports must carry their original trace_export_id; independently "
            "imported files have no live inbox consent link.",
        ),
    )
    async def import_environment(request: Request):
        raw = bytearray()
        async for part in request.stream():
            raw.extend(part)
            if len(raw) > 2_097_152:
                raise HTTPException(413, "Import request exceeds 2 MiB")
        try:
            body = EnvironmentImport.model_validate(strict_json(raw.decode()))
        except (ValueError, TypeError, RecursionError):
            raise HTTPException(
                422, "Check the environment fields and explicit data-use permissions"
            ) from None
        spec = EnvironmentSpec.model_validate(
            body.model_dump(exclude={"content", "trace_export_id"})
        )
        actor = request.state.principal.get("email") or "operator-token"
        return await run_in_threadpool(
            service.create, spec, body.content, body.trace_export_id, actor
        )

    @router.get("/company-example")
    def company_preview():
        """Show a training example from two synthetic snapshots. Makes no model calls."""
        return preview()

    @router.post("/company-example", status_code=201)
    def create_company_example(body: CompanyExample):
        """Create dated retrieval tasks from generated records with local SQL references."""
        spec, content = company_example(service.tenant, body.project)
        return service.create(spec, content)

    @router.post("/example", status_code=201)
    def create_example():
        spec, content = example(service.tenant)
        return service.create(spec, content)

    @router.get("/example-file")
    def example_file():
        _, content = example(service.tenant)
        return {"content": content, "evidence_kind": "synthetic"}

    @router.get("/{identifier}")
    def detail(identifier: str):
        return service.detail(identifier)

    @router.get("/{identifier}/activity")
    def workflow_activity(identifier: str):
        """Recent comparisons, learning drafts and job plans for this exact data version."""
        return activity.get(identifier)

    @router.post("/{identifier}/verify")
    def verify(identifier: str):
        return service.verify(identifier)

    @router.post("/{identifier}/benchmark-plan")
    def plan(identifier: str, body: EnvironmentReview, request: Request):
        comparison_keys(request)
        spec = EnvironmentBenchmark.model_validate(
            body.model_dump(exclude={"resume_run_id", "retry_timeouts"})
        )
        details = budget_admin(request)
        plan = (
            comparisons.resume_plan(
                identifier,
                spec,
                str(body.resume_run_id),
                retry=body.retry_timeouts,
                include_budget_details=details,
            )
            if body.resume_run_id
            else service.plan(identifier, spec, include_budget_details=details)
        )
        return {**plan, "worker": comparisons.status(), "regrade_capture": regrade_capture(plan)}

    @router.post(
        "/{identifier}/runs",
        status_code=202,
        summary="Submit an approved background comparison",
        openapi_extra={"parameters": PERSONAL_KEY_PARAMETERS},
        description="Requires the preview's approval_digest and a unique Idempotency-Key UUID. "
        "One active worker, up to four active or queued runs. Reloading the page keeps the run "
        "going. A process restart interrupts saved runs without replaying them. "
        "Stop prevents the next request authorization; already-authorized requests may finish.",
    )
    def submit(
        identifier: str,
        body: EnvironmentSubmission,
        request: Request,
        idempotency_key: Annotated[UUID, Header()],
    ):
        spec = EnvironmentBenchmark.model_validate(
            body.model_dump(
                exclude={"approved", "approved_plan", "resume_run_id", "retry_timeouts"}
            )
        )
        actor = request.state.principal.get("email") or "operator-token"
        try:
            return comparisons.submit(
                identifier,
                spec,
                body.approved_plan,
                str(idempotency_key),
                actor,
                provider_keys=comparison_keys(request, spec.personal_providers),
                resume_run_id=body.resume_run_id,
                retry=body.retry_timeouts,
                include_budget_details=budget_admin(request),
            )
        except ComparisonAdmission as error:
            return JSONResponse(
                status_code=409,
                content={
                    "detail": str(error),
                    "comparison_admission": {
                        "state": "existing" if error.existing else "rejected",
                        "run_id": error.run_id,
                        "issues": error.issues,
                    },
                },
            )

    @router.post("/{identifier}/benchmarks", status_code=201)
    def run(
        identifier: str,
        body: EnvironmentRun,
        request: Request,
        idempotency_key: Annotated[UUID | None, Header()] = None,
    ):
        comparison_keys(request)
        if body.personal_providers:
            raise HTTPException(422, "Submit personal keys with the approved plan at /runs.")
        spec = EnvironmentBenchmark.model_validate(body.model_dump(exclude={"approved"}))
        return service.run(identifier, spec, str(idempotency_key) if idempotency_key else None)

    return router
