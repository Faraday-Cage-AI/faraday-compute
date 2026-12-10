"""Operator-only, bounded cost planning; no provider or cloud actions."""

from uuid import UUID

from fastapi import APIRouter, HTTPException, Request
from starlette.concurrency import run_in_threadpool

from .api_schema import json_request
from .connectors import strict_json
from .workflow_cost_models import WorkflowCostSubmission


def workflow_cost_router(service):
    router = APIRouter(prefix="/v1/environments/reports", tags=["Workflow costs"])

    @router.get("/{run_id}/cost-plan")
    def detail(run_id: UUID):
        return service.get(str(run_id))

    @router.get("/{run_id}/cost-plan/history")
    def history(run_id: UUID):
        return service.history(str(run_id))

    @router.post(
        "/{run_id}/cost-plan",
        status_code=201,
        summary="Save a versioned workflow cost plan",
        description="Planning estimates only. No training, inference, routing or budget changes. "
        "Bind the current cost basis and expected revision returned by GET. "
        "Missing costs remain unknown; explicit zeroes require a dated reference.",
        openapi_extra=json_request(
            WorkflowCostSubmission,
            limit=65536,
            description="Maximum 64 KiB JSON request. Use the current GET basis and endpoints.",
            examples={
                "volumes_first": {
                    "summary": "Save volumes before entering costs; replace the GET basis digest",
                    "value": {
                        "basis_digest": "0" * 64,
                        "expected_revision": 0,
                        "spec": {"models": [{"endpoint": "baseline"}]},
                    },
                }
            },
        ),
    )
    async def save(run_id: UUID, request: Request):
        raw = bytearray()
        async for part in request.stream():
            raw.extend(part)
            if len(raw) > 65536:
                raise HTTPException(413, "Cost plan exceeds 64 KiB")
        try:
            body = WorkflowCostSubmission.model_validate(strict_json(raw.decode()))
        except (ValueError, TypeError, RecursionError):
            raise HTTPException(
                422, "Check volumes, cost amounts, dated references and the current revision"
            ) from None
        actor = request.state.principal.get("email") or "operator-token"
        return await run_in_threadpool(service.save, str(run_id), body, actor)

    return router
