"""Operator-only training input packages. Browser callers cannot read server paths."""

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import Response

from .db import DatabaseError
from .training_inputs import TrainingInputs


def training_input_router(service):
    router = APIRouter(prefix="/v1/plans", tags=["Training inputs"])
    inputs = TrainingInputs(service)

    def call(method, identifier, *args):
        try:
            return getattr(inputs, method)(identifier, *args)
        except (FileNotFoundError, KeyError):
            raise HTTPException(404, "Training plan or reviewed data is unavailable") from None
        except (DatabaseError, OSError, TypeError):
            raise HTTPException(
                503, "Could not read verified training inputs; check operator storage"
            ) from None

    @router.get("/{plan_id}/training-inputs")
    def describe(plan_id: str):
        return call("describe", plan_id)

    @router.get("/{plan_id}/training-inputs/download")
    def download(plan_id: str, request: Request):
        package = call("package", plan_id, request.state.principal.get("email") or "operator-token")
        return Response(
            package,
            media_type="application/zip",
            headers={
                "Content-Disposition": f'attachment; filename="{plan_id}-inputs.zip"',
                "Cache-Control": "no-store",
            },
        )

    return router
