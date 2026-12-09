from uuid import UUID

from fastapi import APIRouter, Request

from .trace_credentials import TraceCredentialSpec


def trace_credential_router(service):
    router = APIRouter(prefix="/v1/trace-credentials", tags=["Application access"])

    def actor(request):
        return request.state.principal.get("email") or "operator-token"

    @router.get("")
    def listing():
        return service.list()

    @router.post("", status_code=201)
    def issue(body: TraceCredentialSpec, request: Request):
        return service.issue(body, actor(request))

    @router.get("/{identifier}")
    def get(identifier: UUID):
        return service.get(identifier)

    @router.post("/{identifier}/revoke")
    def revoke(identifier: UUID, request: Request):
        return service.revoke(identifier, actor(request))

    return router
