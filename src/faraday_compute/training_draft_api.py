"""Operator-only learning drafts. Saving or planning never submits a workload."""

from uuid import UUID

from fastapi import APIRouter, HTTPException, Request

from .db import DatabaseError
from .improvement.inputs import profiles
from .improvement.options import selected_profile
from .store import Conflict
from .training_draft_models import TrainingDraftCreate, TrainingDraftPlan, TrainingDraftUpdate


def training_draft_router(service):
    router = APIRouter(prefix="/v1/training-drafts", tags=["Learning drafts"])

    def actor(request):
        return request.state.principal.get("email") or "operator-token"

    def call(fn, *args):
        try:
            return fn(*args)
        except FileNotFoundError:
            raise HTTPException(404, "The selected data version is unavailable") from None
        except (DatabaseError, OSError):
            raise HTTPException(
                503, "Could not confirm the operation. Reopen the saved draft before retrying"
            ) from None

    @router.get("")
    def listing(request: Request):
        # Use the same verified revision as Auto improve. Only send the target
        # in the list, never the profile or the source's approval snapshot.
        result = call(lambda: service.list(include_source=True))
        try:
            choices = profiles(service.settings.tenant)
        except Conflict:
            # Drafts must remain editable even when worker config needs repair.
            choices = []
        for draft in result["items"]:
            profile = selected_profile(choices, draft, request.app.state.synthetic_only)
            draft.pop("source")
            if profile:
                draft["improvement_target"] = "aws" if profile.aws else "local"
        return result

    @router.post("", status_code=201)
    def create(body: TrainingDraftCreate, request: Request):
        return call(service.create, body, actor(request))

    @router.get("/{identifier}")
    def detail(identifier: UUID):
        return call(service.get, identifier)

    @router.patch("/{identifier}")
    def update(identifier: UUID, body: TrainingDraftUpdate, request: Request):
        return call(service.update, identifier, body, actor(request))

    @router.get("/{identifier}/events")
    def events(identifier: UUID):
        return call(service.events, identifier)

    @router.post("/{identifier}/plan", status_code=201)
    def plan(identifier: UUID, body: TrainingDraftPlan, request: Request):
        return call(service.plan, identifier, body, actor(request))

    return router
