"""Operator-only learning drafts. Saving or planning never submits a workload."""

import sqlite3
from uuid import UUID

from fastapi import APIRouter, HTTPException, Request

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
        except (sqlite3.Error, OSError):
            raise HTTPException(
                503, "Could not confirm the operation. Reopen the saved draft before retrying"
            ) from None

    @router.get("")
    def listing():
        return call(service.list)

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
