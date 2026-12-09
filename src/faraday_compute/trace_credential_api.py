from uuid import UUID

from fastapi import APIRouter, HTTPException, Request

from .trace_access_models import TraceAccessStatus
from .trace_credentials import TraceCredentialSpec


def trace_credential_router(service):
    router = APIRouter(prefix="/v1/trace-credentials", tags=["Application access"])

    def actor(request):
        return request.state.principal.get("email") or "operator-token"

    @router.get("/self", response_model=TraceAccessStatus)
    def own_access(request: Request):
        principal = request.state.principal
        if principal["method"] != "trace_credential":
            raise HTTPException(403, "Use the service's scoped application credential")
        return service.access_status(principal["credential_id"])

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
