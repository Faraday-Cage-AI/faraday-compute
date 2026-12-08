import io
import tempfile
import zipfile
from pathlib import Path

from fastapi import APIRouter
from fastapi.responses import Response

from .benchmark_store import BenchmarkService
from .learning import LearningService
from .learning_models import (
    Activation,
    CapabilitySpec,
    ContextRequest,
    Correction,
    Deactivation,
    Review,
)
from .portable_runtime import matching_lessons


def learning_router(service: LearningService) -> APIRouter:
    router = APIRouter(prefix="/v1/learning", tags=["Company learning"])
    load_runs = BenchmarkService(service.settings)

    @router.get("/load-tests")
    def list_load_tests():
        return load_runs.list()

    @router.get("/load-tests/{run_id}")
    def get_load_test(run_id: str):
        return load_runs.get(run_id)

    @router.post("/corrections", status_code=201)
    def record(body: Correction):
        return service.record(body)

    @router.get("/corrections")
    def corrections():
        return service.corrections()

    @router.get("/corrections/{correction_id}")
    def correction(correction_id: str):
        return service.correction(correction_id)

    @router.post("/corrections/{correction_id}/review")
    def review(correction_id: str, body: Review):
        return service.review(correction_id, body)

    @router.post("/capabilities", status_code=201)
    def build(body: CapabilitySpec):
        return service.build(body)

    @router.get("/capabilities")
    def capabilities():
        return service.capabilities()

    @router.get("/capabilities/{capability_id}")
    def capability(capability_id: str):
        return service.capability(capability_id)

    @router.get("/capabilities/{capability_id}/bundle")
    def bundle(capability_id: str):
        value = service.capability(capability_id)
        return {key: value[key] for key in ("digest", "content")}

    @router.get("/capabilities/{capability_id}/export")
    def export(capability_id: str):
        # Client controls neither server paths nor archive member names.
        capability = service.capability(capability_id)
        archive = io.BytesIO()
        with tempfile.TemporaryDirectory(prefix="faraday-export-") as temporary:
            destination = Path(temporary) / "bundle"
            service.export(capability_id, destination)
            with zipfile.ZipFile(archive, "w", zipfile.ZIP_DEFLATED) as zipped:
                for path in sorted(destination.iterdir()):
                    zipped.write(path, arcname=path.name)
        return Response(
            archive.getvalue(),
            media_type="application/zip",
            headers={
                "Content-Disposition": f'attachment; filename="{capability["id"]}.zip"',
                "Cache-Control": "no-store",
            },
        )

    @router.post("/capabilities/{capability_id}/preview")
    def preview(capability_id: str, body: ContextRequest):
        value = service.capability(capability_id)
        if body.name != value["content"]["name"]:
            raise ValueError("Capability name does not match")
        return {
            "status": value["status"],
            "digest": value["digest"],
            "lessons": matching_lessons(value, body.workflow, body.scope),
        }

    @router.post("/capabilities/{capability_id}/activate")
    def activate(capability_id: str, body: Activation):
        return service.activate(capability_id, body)

    @router.post("/context")
    def context(body: ContextRequest):
        return service.context(body.name, body.workflow, body.scope)

    @router.post("/capabilities/{capability_id}/deactivate")
    def deactivate(capability_id: str, body: Deactivation):
        return service.deactivate(capability_id, body)

    @router.get("/reports")
    def reports():
        return service.reports()

    @router.get("/reports/{report_id}")
    def report(report_id: str):
        return service.report(report_id)

    @router.get("/events/{resource_id}")
    def events(resource_id: str):
        return service.events(resource_id)

    return router
