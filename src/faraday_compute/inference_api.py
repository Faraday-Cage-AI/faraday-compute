"""Authenticated operator inference. Registration and credentials stay on the host."""

from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Header, Response
from fastapi.responses import JSONResponse

from .inference import InferenceService
from .inference_models import ChatRequest, InferenceSetup


class InferenceBodyLimit:
    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if (
            scope["type"] != "http"
            or scope.get("method") != "POST"
            or scope.get("path") not in ("/v1/chat/completions", "/v1/inference/configuration")
        ):
            return await self.app(scope, receive, send)
        body = bytearray()
        while True:
            message = await receive()
            if message["type"] == "http.disconnect":
                return
            body.extend(message.get("body", b""))
            if len(body) > 2_097_152:
                response = JSONResponse(
                    status_code=413,
                    content={"detail": "Shorten the request; the maximum body size is 2 MiB."},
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


def inference_router(service: InferenceService) -> APIRouter:
    router = APIRouter(prefix="/v1", tags=["Inference"])

    @router.post("/inference/configuration")
    def configuration(body: InferenceSetup):
        return body.endpoint().model_dump(mode="json")

    @router.get("/inference/endpoints")
    def endpoints():
        return service.endpoints()

    @router.get("/inference/requests")
    def requests():
        return service.requests()

    @router.get("/inference/requests/{request_id}")
    def request(request_id: UUID):
        return service.request(str(request_id))

    @router.get("/models")
    def models():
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
            ],
        }

    @router.post("/chat/completions")
    def complete(
        body: ChatRequest,
        response: Response,
        idempotency_key: Annotated[UUID | None, Header()] = None,
    ):
        result = service.complete(body, str(idempotency_key) if idempotency_key else None)
        response.headers["X-Faraday-Request-ID"] = result["id"]
        return result

    return router
