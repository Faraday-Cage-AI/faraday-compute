"""Workspace operator API for staged, reversible model releases."""

from uuid import UUID

from fastapi import APIRouter, HTTPException, Request

from .db import DatabaseError
from .rollout_health import Grade
from .rollouts import Approval, Proposal, Rollouts, Shadow


def release_router(runs):
    api = APIRouter(prefix="/v1/inference/aliases/{name}/rollout", tags=["Inference"])

    def call(request, method, name, *args):
        principal = request.state.principal
        if principal["method"] != "operator_token" and getattr(
            request.state, "workspace_role", None
        ) not in {"admin", "operator"}:
            raise HTTPException(403, "Sign in as a workspace operator to manage releases")
        operator = principal["method"] == "operator_token"
        actor = "operator-token" if operator else principal.get("email")
        member = getattr(request.state, "workspace_member_id", None)
        if not operator and (not member or not actor):
            raise HTTPException(403, "Refresh your company sign-in to manage releases")
        service = Rollouts(runs, None if operator else member)
        handler = getattr(service, method)
        try:
            return handler(name, *args) if method == "read" else handler(name, *args, actor)
        except (DatabaseError, OSError):
            raise HTTPException(
                503, "Check the current release before retrying. No automatic retry was made."
            ) from None

    @api.get("")
    def status(name: str, request: Request, shadow_request_id: UUID | None = None):
        """Read release state and optionally locate one paid shadow check by request ID."""
        return call(request, "read", name, shadow_request_id)

    @api.post("/preview")
    def preview(name: str, request: Request, body: Proposal):
        return call(request, "preview", name, body)

    @api.post("/apply")
    def apply(name: str, request: Request, body: Approval):
        return call(request, "apply", name, body)

    @api.post("/shadow")
    def replay(name: str, request: Request, body: Shadow):
        return call(request, "shadow", name, body)

    @api.post("/reviews")
    def review(name: str, request: Request, body: Grade):
        return call(request, "grade", name, body)

    return api
