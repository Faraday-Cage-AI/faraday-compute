"""Project links are locators. Studio company membership authorizes each request."""

from uuid import UUID

from fastapi import APIRouter, HTTPException, Query, Request

from .checkpoint_sharing import DENIED, AccessDenied, Grant, Plan, Prompt, ReviewError, Start
from .db import DatabaseError
from .workspaces import HOME


def share_router(service, space):
    router = APIRouter(tags=["Private checkpoints"])

    def call(request, method, *args):
        try:
            member = getattr(request.state, "workspace_member_id", None)
            if not member or request.state.principal["method"] not in {
                "cloudflare_access",
                "cognito",
            }:
                raise AccessDenied()
            return method(args[0], *([space] if space != HOME else []), member, *args[1:])
        except AccessDenied:
            raise HTTPException(403, DENIED, headers={"X-Faraday-Permission": "role"}) from None
        except ReviewError as exc:
            raise HTTPException(409, str(exc)) from None
        except (OSError, DatabaseError):
            raise HTTPException(
                503, "Could not verify checkpoint access. Refresh before trying again."
            ) from None
        except (KeyError, ValueError):
            raise HTTPException(409, DENIED) from None

    if space == HOME:
        root = "/v1/managed-runs/{run}/shares"

        @router.get(root)
        def grants(
            run: UUID, request: Request, before: int | None = Query(None, ge=1, le=2**63 - 1)
        ):
            return call(request, service.access, run.hex, before)

        @router.post(root, status_code=201)
        def share(run: UUID, body: Grant, request: Request):
            return call(request, service.grant, run.hex, body)

        @router.get("/v1/checkpoint-grants/{grant}/history")
        def history(
            grant: UUID, request: Request, before: int | None = Query(None, ge=1, le=2**63 - 1)
        ):
            return call(request, service.history, grant.hex, before)

        @router.delete("/v1/checkpoint-grants/{grant}")
        def revoke(grant: UUID, request: Request):
            return call(request, service.revoke, grant.hex)

        return router

    root = "/v1/shared-checkpoints/{grant}"

    @router.get(root)
    def detail(grant: UUID, request: Request):
        return call(request, service.detail, grant.hex)

    @router.post(root + "/preview")
    def preview(grant: UUID, body: Plan, request: Request):
        return call(request, service.quote, grant.hex, body)

    @router.post(root + "/sessions", status_code=202)
    def launch(grant: UUID, body: Start, request: Request):
        return call(request, service.launch, grant.hex, body)

    @router.post(root + "/sessions/{session}/stop")
    def stop(grant: UUID, session: UUID, request: Request):
        return call(request, service.stop, grant.hex, session.hex)

    @router.post(root + "/sessions/{session}/prompt")
    def prompt(grant: UUID, session: UUID, body: Prompt, request: Request):
        return call(request, service.ask, grant.hex, session.hex, body)

    return router
