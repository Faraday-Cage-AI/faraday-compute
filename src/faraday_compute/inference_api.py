"""Authenticated inference with operator or single-request provider credentials."""

from typing import Annotated, Literal
from uuid import UUID

from fastapi import APIRouter, Header, HTTPException, Query, Request, Response
from pydantic import Field, SecretStr
from starlette.concurrency import run_in_threadpool

from . import answer_checks as checks
from .aws_inference import access_plan as aws_access_plan
from .db import DatabaseError
from .inference import InferenceService
from .inference_aliases import AliasCreate, AliasPromote, AliasRollback, AliasState
from .inference_budget import BudgetBinding, BudgetState, InferenceBudget, ReconcileCharge
from .inference_models import ChatRequest, InferenceEndpoint, InferenceSetup
from .inference_monitor import Monitor, inspect_endpoint
from .inference_packed import PromptBatch
from .inference_queue import InferenceQueue
from .inference_recovery import UnknownOutcomeReview
from .inference_setups import SetupCreate, SetupReview, SetupUpdate
from .inference_stream import InferenceStreamResponse
from .order_activation import ActivateCheckpoint, activation
from .trace_context import TraceContext

RUN_KEY_HEADERS = {"openai": "X-Faraday-OpenAI-Key", "anthropic": "X-Faraday-Anthropic-Key"}


def read_personal_key(provider: str, values: list[str]) -> SecretStr:
    if (
        len(values) != 1
        or provider not in RUN_KEY_HEADERS
        or not 1 <= len(values[0]) <= 1024
        or (values[0].startswith("sk-ant-") and provider != "anthropic")
        or (values[0].startswith("sk-proj-") and provider != "openai")
        or any(not 33 <= ord(c) <= 126 or c == "," for c in values[0])
    ):
        raise HTTPException(422, "Provide one matching provider and key.")
    return SecretStr(values[0])


def inference_router(service: InferenceService, draining, traces=None) -> APIRouter:
    router = APIRouter(prefix="/v1", tags=["Inference"])
    queue = InferenceQueue(draining)

    def setup_call(fn, *args, **kwargs):
        try:
            return fn(*args, **kwargs)
        except (DatabaseError, OSError):
            raise HTTPException(
                503, "Could not confirm the save. Reopen the setup before retrying"
            ) from None

    def actor(request):
        return request.state.principal.get("email") or "operator-token"

    def alias_call(fn, *args):
        try:
            return fn(*args)
        except (DatabaseError, OSError):
            raise HTTPException(
                503, "Could not confirm the change. Reopen the model name before retrying"
            ) from None

    @router.post(
        "/models/{name}/activate",
        responses={
            200: {"description": "The requested checkpoint is already ready."},
            202: {"description": "Activation accepted. Poll the activation status."},
            409: {"description": "Check the revision and operator approval."},
            429: {"description": "No request allowance is available for a new session."},
        },
    )
    def activate(name: str, body: ActivateCheckpoint, request: Request, response: Response):
        """Activate an approved model once per workspace lease using its application key."""
        result = activation(service, request.state.principal, name, body)
        response.status_code = 200 if result["state"] == "ready" else 202
        response.headers["Cache-Control"] = "no-store"
        return result

    @router.get("/models/{name}/activation")
    def activation_status(name: str, request: Request, response: Response):
        response.headers["Cache-Control"] = "no-store"
        return activation(service, request.state.principal, name)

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

    @router.get("/inference/checks/example")
    def example_checks() -> checks.AnswerCheckExample:
        """Run deterministic checks against six synthetic stock decisions."""
        return checks.example()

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

    @router.get("/inference/endpoints/{name}/monitor")
    def monitor(
        name: str,
        limit: Annotated[int, Query(ge=1, le=256)] = 100,
        target_ms: Annotated[int, Query(ge=1, le=600000)] = 1000,
    ) -> Monitor:
        """Inspect recent receipts and consented reviews without invoking a model."""
        return inspect_endpoint(service, traces, name, limit, target_ms)

    @router.post("/inference/endpoints/{name}/monitor/preview")
    def preview_checks(
        name: str,
        body: checks.AnswerCheckChange,
        limit: Annotated[int, Query(ge=1, le=256)] = 100,
    ) -> checks.AnswerCheckPreview:
        """Evaluate the proposed rule on the two most recent windows without saving."""
        return inspect_endpoint(service, traces, name, limit, 1000, preview=body)

    @router.post("/inference/endpoints/{name}/monitor/checks")
    def save_checks(
        name: str, body: checks.AnswerCheckSave, request: Request
    ) -> checks.AnswerCheckSettings:
        """Replace the operator rule only after approval of the current revision."""
        return checks.save(service, name, body, actor(request))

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

    @router.post("/inference/batches")
    async def complete_batch(
        body: PromptBatch,
        request: Request,
        x_faraday_queue_seconds: Annotated[
            int,
            Header(ge=0, le=15, description="Maximum wait for the whole batch before admission."),
        ] = 0,
    ):
        """Send one batch to a managed GPU. Each item takes a UUID and prompt or messages."""
        if request.state.principal.get("credential_id"):
            raise HTTPException(403, "Batch submission requires workspace access.")
        forbidden = (
            "Idempotency-Key",
            "X-Faraday-Provider",
            "X-Faraday-Provider-Key",
            "X-Faraday-Alias-Digest",
            "X-Faraday-Batch-Window-Ms",
            *RUN_KEY_HEADERS.values(),
        )
        if any(key in request.headers for key in forbidden):
            raise HTTPException(422, "Use a direct managed model and one ID per prompt.")
        if draining.is_set():
            raise HTTPException(503, "Workspace is restarting. No model call was made.")
        return await queue.complete_batch(
            service,
            request,
            body,
            x_faraday_queue_seconds,
            TraceContext.from_headers(request.headers),
        )

    @router.post(
        "/chat/completions",
        openapi_extra={
            "parameters": [
                {
                    "name": "X-Faraday-Provider",
                    "in": "header",
                    "required": False,
                    "schema": {"type": "string", "enum": ["openai", "anthropic"]},
                    "description": "Direct provider for the optional one-request key.",
                },
                {
                    "name": "X-Faraday-Provider-Key",
                    "in": "header",
                    "required": False,
                    "schema": {"type": "string", "format": "password", "writeOnly": True},
                    "description": (
                        "Only for a matching direct provider with stream=false. "
                        "The provider bills this credential. Never log it."
                    ),
                },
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
                },
            ],
        },
    )
    async def complete(
        body: ChatRequest,
        request: Request,
        response: Response,
        idempotency_key: Annotated[UUID | None, Header()] = None,
        x_faraday_alias_digest: Annotated[str | None, Header(pattern=r"^[a-f0-9]{64}$")] = None,
        x_faraday_batch_window_ms: Annotated[
            Annotated[int, Field(ge=0, le=25)] | Literal["auto"],
            Header(description="Collect compatible requests for 0–25 ms or adapt to arrival gaps."),
        ] = 0,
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
        # Read directly to keep provider credentials out of validation records and chat payloads.
        providers = request.headers.getlist("x-faraday-provider")
        keys = request.headers.getlist("x-faraday-provider-key")
        options = {}
        if any(header in request.headers for header in RUN_KEY_HEADERS.values()):
            raise HTTPException(422, "Use the single-reply provider headers.")
        if providers or keys:
            if len(providers) != 1:
                raise HTTPException(422, "Provide one matching provider and key.")
            secret = read_personal_key(providers[0], keys)
            if body.stream or x_faraday_alias_digest:
                raise HTTPException(
                    422, "Use a direct endpoint with stream=false for your own key."
                )
            options["provider_key"] = (providers[0], secret)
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
            window=x_faraday_batch_window_ms,
            parent=TraceContext.from_headers(request.headers),
            application=application,
            expected_alias_digest=x_faraday_alias_digest,
            **options,
        )
        if application:
            result["faraday"] = service.credentials.receipt(result["faraday"])
        response.headers["X-Faraday-Request-ID"] = result["id"]
        return result

    return router
