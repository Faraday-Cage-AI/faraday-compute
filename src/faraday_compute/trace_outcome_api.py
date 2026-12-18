"""Write-only business evidence; operator detail supplies the separately protected history."""

from fastapi import APIRouter, HTTPException, Request
from starlette.concurrency import run_in_threadpool

from .api_examples import OUTCOME_EXAMPLES
from .api_schema import json_request
from .connectors import strict_json
from .db import DatabaseError
from .trace_models import TraceOutcome


def trace_outcome_router(service):
    router = APIRouter(prefix="/v1/trace-outcomes", tags=["Trace outcomes"])

    @router.post(
        "",
        status_code=201,
        summary="Attach a later business outcome",
        description="The original trace must already exist and permit outcomes. A matching "
        "application credential may submit evidence but cannot read or review it. Keep the "
        "same ID, time and payload for retries. New evidence never automatically rewrites "
        "a reviewed training answer. A correction uses a new outcome ID and supersedes.",
        responses={
            404: {"description": "The original trace has not been recorded."},
            503: {"description": "Storage unavailable; retry the identical outcome."},
        },
        openapi_extra=json_request(
            TraceOutcome,
            examples=OUTCOME_EXAMPLES,
            limit=16_384,
            credential="application",
            description="Maximum 16 KiB, including an optional note. Use the capture's trace_id, "
            "not its returned record id. Observation time must include a timezone. "
            "Original consent and expiry still apply; at most sixteen outcomes per trace.",
        ),
    )
    async def record(request: Request):
        try:
            body = TraceOutcome.model_validate(strict_json((await request.body()).decode()))
        except (ValueError, TypeError, RecursionError):
            raise HTTPException(422, "Check outcome fields, IDs and observation time") from None
        principal = request.state.principal
        credential_id = principal.get("credential_id")
        actor = (
            f"trace-credential:{credential_id}"
            if credential_id
            else principal.get("email") or "operator-token"
        )
        try:
            return await run_in_threadpool(service.record, body, actor, credential_id)
        except (DatabaseError, OSError):
            raise HTTPException(
                503,
                "Outcome storage is unavailable; retry with the same outcome ID",
                headers={"Retry-After": "60"},
            ) from None

    return router
