"""Authenticated trace capture and review. Never enables automatic traffic logging."""

from uuid import UUID, uuid4

from fastapi import APIRouter, HTTPException, Query, Request
from fastapi.responses import Response
from starlette.concurrency import run_in_threadpool

from .api_examples import TRACE_EXAMPLES
from .api_schema import json_request
from .connectors import strict_json
from .db import DatabaseError
from .source_eligibility import SourceEligibility
from .source_impact import trace_impact
from .trace_environments import TraceEnvironments
from .trace_models import (
    TraceCapture,
    TraceEnvironmentBuild,
    TraceExport,
    TraceReview,
    TraceRevocation,
)
from .trace_relationships import related
from .trace_retention import RetentionUnavailable, TraceRetention
from .traces import TraceService


def trace_router(service: TraceService, retention: TraceRetention, environments: TraceEnvironments):
    router = APIRouter(prefix="/v1/traces", tags=["Trace review"])

    def actor(request):
        return request.state.principal.get("email") or "operator-token"

    @router.post("/example", status_code=201)
    def example(request: Request):
        identity = actor(request)
        return service.record(
            TraceCapture.model_validate(
                {
                    "trace_id": str(uuid4()),
                    "project": "synthetic",
                    "workflow": "shipment-review",
                    "evidence_kind": "synthetic",
                    "source_kind": "erp",
                    "source_ref": "faraday:synthetic-trace-example",
                    "model": "recorded-example",
                    "consent": {
                        "fields": ["input", "output", "calls", "outcomes"],
                        "retention_days": 7,
                        "redaction_ref": "Synthetic example; no customer or personal data",
                        "policy": {
                            "tenant": service.tenant,
                            "project": "synthetic",
                            "principals": [identity],
                            "allowed_uses": ["training", "evaluation"],
                            "approved_by": identity,
                            "rights_ref": "Faraday synthetic example",
                        },
                    },
                    "content": {
                        "input": "Is synthetic order SO-1042 ready to ship?",
                        "output": "Yes, the order is ready to ship.",
                        "calls": [
                            {
                                "name": "erp.get_order",
                                "description": "Read a recorded order",
                                "arguments": {"order_id": "SO-1042"},
                                "result": {
                                    "order_id": "SO-1042",
                                    "inventory_ready": True,
                                    "credit_hold": True,
                                },
                            }
                        ],
                    },
                }
            ),
            identity,
        )

    @router.post(
        "",
        status_code=201,
        summary="Capture a workflow trace",
        description="Submit with a scoped application credential matching the approved workload. "
        "Content needs explicit field-level consent; capture does not approve training. "
        "Identical retries must keep the trace ID and payload. Application credentials receive "
        "only id, trace_id, status and digest; operator identities can receive the full record.",
        openapi_extra=json_request(
            TraceCapture,
            examples=TRACE_EXAMPLES,
            limit=65_536,
            credential="application",
            description="Maximum 64 KiB. Metadata is the default. The content fields must be "
            "selected in consent and match the credential's approved policy. Synthetic "
            "examples show the format; they do not authorize customer data.",
        ),
    )
    async def capture(request: Request):
        try:
            body = TraceCapture.model_validate(strict_json((await request.body()).decode()))
        except (ValueError, TypeError, RecursionError):
            raise HTTPException(
                422, "Check trace fields, size and explicit capture consent"
            ) from None
        principal = request.state.principal
        identifier = principal.get("credential_id")
        record = await run_in_threadpool(
            service.record,
            body,
            f"trace-credential:{identifier}" if identifier else actor(request),
            identifier,
        )
        if identifier:
            # An ingestion credential never receives a stored prompt, review or other content.
            return {key: record[key] for key in ("id", "trace_id", "status", "digest")}
        return record

    @router.get("")
    def listing(after: int = Query(default=0, ge=0, le=2**63 - 1)):
        return service.list(after)

    @router.get("/retention")
    def retention_status():
        return retention.status()

    @router.post("/retention/check")
    def retention_check(request: Request):
        try:
            return retention.sweep(actor(request))
        except RetentionUnavailable as exc:
            raise HTTPException(503, str(exc), headers={"Retry-After": "60"}) from None

    @router.post("/exports", status_code=201)
    def export(body: TraceExport, request: Request):
        return service.export(body, actor(request))

    @router.post("/environment-plan")
    def environment_plan(body: TraceExport):
        try:
            return environments.preview(body)
        except (DatabaseError, OSError):
            raise HTTPException(
                503, "Could not preview the environment; check operator storage"
            ) from None

    @router.get("/environments/{identifier}/updates")
    def environment_updates(identifier: str):
        """Find compatible approved feedback and preview a new version. No model calls."""
        try:
            return environments.updates(identifier)
        except FileNotFoundError:
            raise HTTPException(404, "Environment unavailable") from None
        except (DatabaseError, OSError):
            raise HTTPException(503, "Could not check for new reviews") from None

    @router.post("/environments", status_code=201)
    def build_environment(body: TraceEnvironmentBuild, request: Request):
        try:
            return environments.build(body, actor(request))
        except (DatabaseError, OSError):
            raise HTTPException(
                503,
                "Could not confirm the build. Check the previewed environment ID before retrying",
            ) from None

    @router.get("/exports/{identifier}")
    def download(identifier: UUID, request: Request):
        try:
            content = service.download(identifier, actor(request))
        except (DatabaseError, OSError):
            raise HTTPException(
                503, "Could not authorize this export. Check operator storage."
            ) from None
        return Response(
            content,
            media_type="application/zip",
            headers={
                "Content-Disposition": f'attachment; filename="traces-{identifier}.zip"',
                "Cache-Control": "private, no-store",
            },
        )

    @router.get("/{identifier}/impact")
    def impact(identifier: UUID, request: Request):
        eligibility = SourceEligibility(service.settings, service.store)
        try:
            return trace_impact(
                eligibility, identifier, journal=request.app.state.managed_runs.journal
            )
        except (DatabaseError, OSError):
            raise HTTPException(
                503, "Could not inspect affected work; check operator storage"
            ) from None

    @router.get(
        "/{identifier}/related",
        summary="Inspect related request steps",
        description="Operator-only metadata, limited to 100 steps in the same tenant, project "
        "and evidence kind. Links are producer-reported, not proof of causality or permission. "
        "Missing parents, partial results and integrity failures remain explicit.",
    )
    def related_steps(identifier: UUID):
        try:
            return related(service, identifier)
        except DatabaseError:
            raise HTTPException(
                503, "Could not load related work; check operator storage"
            ) from None

    @router.get("/{identifier}")
    def detail(identifier: UUID):
        return service.get(identifier)

    @router.post("/{identifier}/review")
    def review(identifier: UUID, body: TraceReview, request: Request):
        return service.review(identifier, body, actor(request))

    @router.post("/{identifier}/revoke")
    def revoke(identifier: UUID, body: TraceRevocation, request: Request):
        return service.revoke(identifier, body, actor(request))

    return router
