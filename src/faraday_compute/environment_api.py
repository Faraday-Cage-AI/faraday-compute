"""Authenticated imports and explicit, bounded benchmark execution."""

from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Header, HTTPException, Request
from starlette.concurrency import run_in_threadpool

from .connectors import strict_json
from .environment_demo import example
from .environment_models import (
    EnvironmentBenchmark,
    EnvironmentImport,
    EnvironmentRun,
    EnvironmentSpec,
)
from .environment_service import EnvironmentService


def environment_router(service: EnvironmentService):
    router = APIRouter(prefix="/v1/environments", tags=["Workflow environments"])

    @router.get("")
    def listing():
        return service.list()

    @router.get("/reports")
    def reports():
        return service.reports()

    @router.get("/reports/{run_id}")
    def report(run_id: UUID):
        return service.report(str(run_id))

    @router.post("/imports", status_code=201)
    async def import_environment(request: Request):
        raw = bytearray()
        async for part in request.stream():
            raw.extend(part)
            if len(raw) > 2_097_152:
                raise HTTPException(413, "Import request exceeds 2 MiB")
        try:
            body = EnvironmentImport.model_validate(strict_json(raw.decode()))
        except (ValueError, TypeError, RecursionError):
            raise HTTPException(
                422, "Check the environment fields and explicit data-use permissions"
            ) from None
        spec = EnvironmentSpec.model_validate(
            body.model_dump(exclude={"content", "trace_export_id"})
        )
        actor = request.state.principal.get("email") or "operator-token"
        return await run_in_threadpool(
            service.create, spec, body.content, body.trace_export_id, actor
        )

    @router.post("/example", status_code=201)
    def create_example():
        spec, content = example(service.tenant)
        return service.create(spec, content)

    @router.get("/example-file")
    def example_file():
        _, content = example(service.tenant)
        return {"content": content, "evidence_kind": "synthetic"}

    @router.get("/{identifier}")
    def detail(identifier: str):
        return service.detail(identifier)

    @router.post("/{identifier}/verify")
    def verify(identifier: str):
        return service.verify(identifier)

    @router.post("/{identifier}/benchmark-plan")
    def plan(identifier: str, body: EnvironmentBenchmark):
        return service.plan(identifier, body)

    @router.post("/{identifier}/benchmarks", status_code=201)
    def run(
        identifier: str,
        body: EnvironmentRun,
        idempotency_key: Annotated[UUID | None, Header()] = None,
    ):
        spec = EnvironmentBenchmark.model_validate(body.model_dump(exclude={"approved"}))
        return service.run(identifier, spec, str(idempotency_key) if idempotency_key else None)

    return router
