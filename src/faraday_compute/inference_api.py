"""Authenticated operator inference. Registration and credentials stay on the host."""

import sqlite3
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Header, HTTPException, Query, Request, Response
from fastapi.responses import JSONResponse
from starlette.concurrency import run_in_threadpool

from .aws_inference import access_plan as aws_access_plan
from .inference import InferenceService
from .inference_aliases import AliasCreate, AliasPromote, AliasRollback, AliasState
from .inference_budget import BudgetBinding, BudgetState, InferenceBudget, ReconcileCharge
from .inference_models import ChatRequest, InferenceEndpoint, InferenceSetup
from .inference_queue import InferenceQueue
from .inference_recovery import UnknownOutcomeReview
from .inference_setups import SetupCreate, SetupReview, SetupUpdate
from .inference_stream import InferenceStreamResponse
from .trace_context import TraceContext


class InferenceBodyLimit:
    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if (
            scope["type"] != "http"
            or scope.get("method") not in {"POST", "PATCH"}
            or not (
                scope.get("path") in {"/v1/chat/completions", "/invocations"}
                or scope.get("path", "").startswith("/v1/inference/")
                or scope.get("path", "").startswith("/v1/environments/")
                or scope.get("path", "").startswith("/v1/traces")
                or scope.get("path", "").startswith("/v1/trace-credentials")
                or scope.get("path") == "/v1/trace-outcomes"
                or scope.get("path", "").startswith("/v1/training-drafts")
            )
        ):
            return await self.app(scope, receive, send)
        body = bytearray()
        limit = (
            65_536
            if scope.get("path", "").startswith(
                (
                    "/v1/trace",
                    "/v1/training-drafts",
                    "/v1/inference/credentials",
                    "/v1/inference/setups",
                    "/v1/inference/aliases",
                )
            )
            else 2_097_152
        )
        if scope.get("path") == "/v1/trace-outcomes":
            limit = 16_384
        while True:
            message = await receive()
            if message["type"] == "http.disconnect":
                return
            body.extend(message.get("body", b""))
            if len(body) > limit:
                response = JSONResponse(
                    status_code=413,
                    content={"detail": f"Shorten the request; maximum body size is {limit} bytes."},
                    headers={"Cache-Control": "no-store"},
                )
                return await response(scope, receive, send)
            if not message.get("more_body", False):
                break
        delivered = False

        async def limited_receive():
            nonlocal delivered
            if delivered:
                return await receive()
            delivered = True
            return {"type": "http.request", "body": bytes(body), "more_body": False}

        return await self.app(scope, limited_receive, send)


def inference_router(service: InferenceService, draining) -> APIRouter:
    router = APIRouter(prefix="/v1", tags=["Inference"])
    queue = InferenceQueue(draining)

    def setup_call(fn, *args, **kwargs):
        try:
            return fn(*args, **kwargs)
        except (sqlite3.Error, OSError):
            raise HTTPException(
                503, "Could not confirm the save. Reopen the setup before retrying"
            ) from None

    def actor(request):
        return request.state.principal.get("email") or "operator-token"

    def alias_call(fn, *args):
        try:
            return fn(*args)
        except (sqlite3.Error, OSError):
            raise HTTPException(
                503, "Could not confirm the change. Reopen the model name before retrying"
            ) from None

    @router.get("/inference/aliases")
    def aliases(after: Annotated[str, Query(max_length=100)] = ""):
        return alias_call(service.aliases.list, after)

    @router.post("/inference/aliases", status_code=201)
    def create_alias(body: AliasCreate, request: Request):
        return alias_call(service.aliases.create, body, actor(request))

    @router.get("/inference/aliases/{name}")
    def alias(name: str):
        return alias_call(service.aliases.get, name)

    @router.get("/inference/aliases/{name}/events")
    def alias_events(name: str, after: Annotated[int, Query(ge=0, le=2**63 - 1)] = 0):
        return alias_call(service.aliases.history, name, after)

    @router.post("/inference/aliases/{name}/promote")
    def promote_alias(name: str, body: AliasPromote, request: Request):
        return alias_call(service.aliases.change, name, body, actor(request))

    @router.post("/inference/aliases/{name}/rollback")
    def rollback_alias(name: str, body: AliasRollback, request: Request):
        return alias_call(service.aliases.change, name, body, actor(request))

    @router.post("/inference/aliases/{name}/state")
    def alias_state(name: str, body: AliasState, request: Request):
        return alias_call(service.aliases.change, name, body, actor(request))

    @router.get("/inference/setups")
    def setups():
        return setup_call(service.setups.list)

    @router.post("/inference/setups", status_code=201)
    def save_setup(body: SetupCreate, request: Request):
        return setup_call(service.setups.create, body, actor(request))

    @router.get("/inference/setups/{identifier}")
    def setup(identifier: UUID):
        return setup_call(service.setups.get, identifier)

    @router.patch("/inference/setups/{identifier}")
    def edit_setup(identifier: UUID, body: SetupUpdate, request: Request):
        return setup_call(service.setups.update, identifier, body, actor(request))

    @router.post("/inference/setups/{identifier}/withdraw")
    def withdraw_setup(identifier: UUID, body: SetupReview, request: Request):
        return setup_call(service.setups.update, identifier, body, actor(request), withdraw=True)

    @router.get("/inference/setups/{identifier}/events")
    def setup_events(identifier: UUID):
        return setup_call(service.setups.events, identifier)

    @router.get("/inference/trace-delivery")
    def trace_delivery():
        return service.traces.status()

    @router.post("/inference/budgets", status_code=201)
    def create_budget(body: InferenceBudget):
        return service.budgets.create(body)

    @router.get("/inference/budgets")
    def budgets():
        return service.budgets.list()

    @router.get("/inference/budgets/{name}")
    def budget(name: str):
        return service.budgets.get(name)

    @router.get("/inference/budgets/{name}/events")
    def budget_events(name: str, after: Annotated[int, Query(ge=0, le=2**63 - 1)] = 0):
        return service.budgets.audit(name, after)

    @router.get("/inference/budgets/{name}/holds")
    def held_requests(name: str, after: Annotated[int, Query(ge=0, le=2**63 - 1)] = 0):
        return service.budgets.held_requests(name, after)

    @router.post("/inference/budgets/{name}/state")
    def budget_state(name: str, body: BudgetState):
        return service.budgets.set_state(name, body)

    @router.post("/inference/requests/{request_id}/charge")
    def reconcile_charge(request_id: UUID, body: ReconcileCharge):
        service.budgets.reconcile(str(request_id), body)
        return service.request(str(request_id))

    @router.post("/inference/configuration")
    def configuration(body: InferenceSetup):
        return body.endpoint().model_dump(mode="json")

    @router.post("/inference/access-plan")
    def proposed_access_plan(body: InferenceEndpoint):
        return aws_access_plan(body)

    @router.get("/inference/endpoints")
    def endpoints():
        return service.endpoints()

    @router.get("/inference/endpoints/{name}")
    def endpoint(name: str):
        return service.endpoint(name)

    @router.post("/inference/endpoints/{name}/budget")
    def attach_budget(name: str, body: BudgetBinding):
        return service.bind_budget(name, body.budget)

    @router.post("/inference/endpoints/{name}/readiness")
    def readiness(name: str):
        return service.aws_readiness(name)

    @router.get("/inference/endpoints/{name}/access-plan")
    def access_plan(name: str):
        return service.aws_access_plan(name)

    @router.get("/inference/requests")
    def requests():
        return service.requests()

    @router.get("/inference/requests/{request_id}")
    def request(request_id: UUID, request: Request):
        if request.state.principal["method"] == "inference_credential":
            return service.credentials.own_request(
                request.state.principal["credential_id"], str(request_id)
            )
        return service.request(str(request_id))

    @router.get("/inference/requests/{request_id}/recovery")
    def recovery_preview(request_id: UUID):
        return service.recovery.preview(str(request_id))

    @router.post("/inference/requests/{request_id}/acknowledge-unknown")
    def acknowledge_unknown(request_id: UUID, body: UnknownOutcomeReview, request: Request):
        actor = request.state.principal.get("email") or "operator-token"
        return service.acknowledge_unknown(str(request_id), body, actor)

    @router.get("/models")
    def models(request: Request):
        aliases = service.aliases.list()["items"]
        if request.state.principal["method"] == "inference_credential":
            access = service.credentials.own_access(request.state.principal["credential_id"])
            grants = {item["endpoint"]: item for item in access["models"]}
            return {
                "object": "list",
                "data": [
                    {"id": model["endpoint"], "object": "model", "owned_by": "application"}
                    for model in access["models"]
                ]
                + [
                    {"id": alias["name"], "object": "model", "owned_by": "application"}
                    for alias in aliases
                    if alias["enabled"]
                    and not alias["blocker"]
                    and (grant := grants.get(alias["endpoint"]))
                    and grant["digest"] == alias["endpoint_digest"]
                    and grant["budget_digest"] == alias["budget_digest"]
                ],
            }
        return {
            "object": "list",
            "data": [
                {
                    "id": endpoint["config"]["name"],
                    "object": "model",
                    "owned_by": "operator",
                    "faraday": endpoint,
                }
                for endpoint in service.endpoints()
                if endpoint["enabled"]
            ]
            + [
                {"id": alias["name"], "object": "model", "owned_by": "operator", "faraday": alias}
                for alias in aliases
                if alias["enabled"] and not alias["blocker"]
            ],
        }

    @router.post(
        "/chat/completions",
        openapi_extra={
            "parameters": [
                {
                    "name": "traceparent",
                    "in": "header",
                    "required": False,
                    "schema": {"type": "string"},
                    "description": (
                        "Optional request context for an endpoint with an approved trace "
                        "policy. Invalid context is ignored. It does not enable capture, grant "
                        "access, change budget checks or forward context to the model provider."
                    ),
                }
            ],
        },
    )
    async def complete(
        body: ChatRequest,
        request: Request,
        response: Response,
        idempotency_key: Annotated[UUID | None, Header()] = None,
        x_faraday_alias_digest: Annotated[str | None, Header(pattern=r"^[a-f0-9]{64}$")] = None,
        x_faraday_queue_seconds: Annotated[
            int,
            Header(
                ge=0,
                le=15,
                description="Maximum wait for a free slot before non-streaming inference.",
            ),
        ] = 0,
    ):
        application = (
            request.state.principal.get("credential_id")
            if request.state.principal["method"] == "inference_credential"
            else None
        )
        if body.stream:
            if x_faraday_queue_seconds:
                raise HTTPException(422, "Waiting for a slot requires stream=false.")
            return InferenceStreamResponse(
                await run_in_threadpool(
                    service.streams.start,
                    body,
                    str(idempotency_key) if idempotency_key else None,
                    parent=TraceContext.from_headers(request.headers),
                    application=application,
                    expected_alias_digest=x_faraday_alias_digest,
                )
            )
        result = await queue.complete(
            service,
            request,
            body,
            str(idempotency_key) if idempotency_key else None,
            x_faraday_queue_seconds,
            parent=TraceContext.from_headers(request.headers),
            application=application,
            expected_alias_digest=x_faraday_alias_digest,
        )
        if application:
            result["faraday"] = service.credentials.receipt(result["faraday"])
        response.headers["X-Faraday-Request-ID"] = result["id"]
        return result

    return router
