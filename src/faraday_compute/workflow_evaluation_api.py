"""Operator-only frozen criteria. Reading or creating rules never dispatches work."""

from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, HTTPException, Query, Request
from starlette.concurrency import run_in_threadpool

from .api_schema import json_request
from .connectors import strict_json
from .environment_models import CaseLimit
from .workflow_evaluation_models import WorkflowEvaluationSubmission


def workflow_evaluation_router(service):
    router = APIRouter(prefix="/v1/environments", tags=["Workflow evaluation rules"])

    @router.get("/{identifier}/evaluation-policies")
    def options(identifier: str, max_cases: Annotated[CaseLimit, Query()] = 20):
        return service.options(identifier, max_cases)

    @router.get("/evaluation-policies/{identifier}")
    def policy(identifier: UUID):
        return service.get(str(identifier))

    @router.post(
        "/{identifier}/evaluation-policies",
        status_code=201,
        summary="Freeze rules before a final workflow test",
        description="Operator-only. Binds the preview, test data, models, criteria and optional "
        "saved cost assumptions. Makes no model requests. Each test partition admits one "
        "final comparison; stopping does not reset its use. Independence is a reviewed "
        "operator declaration, not proof of external data handling.",
        openapi_extra=json_request(
            WorkflowEvaluationSubmission,
            limit=65536,
            description="Maximum 64 KiB. Use approved_plan from the current test preview.",
            examples={
                "quality": {
                    "summary": "Freeze quality criteria from a test preview",
                    "value": {
                        "name": "final-test",
                        "approved_plan": "0" * 64,
                        "comparison": {"models": ["baseline"], "split": "test"},
                        "criteria": {
                            "min_pass_rate": "0.9",
                            "min_independent_groups": 3,
                            "independence_ref": "Independent test review reference",
                            "independence_reviewed": True,
                        },
                    },
                }
            },
        ),
    )
    async def create(identifier: str, request: Request):
        raw = bytearray()
        async for part in request.stream():
            raw.extend(part)
            if len(raw) > 65536:
                raise HTTPException(413, "Evaluation rules exceed 64 KiB")
        try:
            body = WorkflowEvaluationSubmission.model_validate(strict_json(raw.decode()))
        except (ValueError, TypeError, RecursionError):
            raise HTTPException(
                422, "Check the test preview, numeric criteria and explicit independence review"
            ) from None
        actor = request.state.principal.get("email") or "operator-token"
        return await run_in_threadpool(service.create, identifier, body, actor)

    return router
