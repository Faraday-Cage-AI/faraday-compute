from uuid import UUID

from fastapi import APIRouter, HTTPException, Request

from .inference_credentials import InferenceCredentialSpec, MemberGrantSpec


def inference_credential_router(service):
    router = APIRouter(prefix="/v1/inference/credentials", tags=["Application inference"])

    def actor(request):
        return request.state.principal.get("email") or "operator-token"

    @router.get("/self")
    def own_access(request: Request):
        principal = request.state.principal
        if principal["method"] != "inference_credential":
            raise HTTPException(403, "Use the application's scoped inference credential")
        return service.own_access(principal["credential_id"])

    @router.get("")
    def listing():
        return service.list()

    @router.post("", status_code=201)
    def issue(body: InferenceCredentialSpec, request: Request):
        return service.issue(body, actor(request))

    @router.post("/members", status_code=201)
    def grant_member(body: MemberGrantSpec, request: Request):
        return service.issue_member(body, actor(request))

    @router.get("/{identifier}")
    def get(identifier: UUID):
        return service.get(identifier)

    @router.post("/{identifier}/revoke")
    def revoke(identifier: UUID, request: Request):
        return service.revoke(identifier, actor(request))

    return router
