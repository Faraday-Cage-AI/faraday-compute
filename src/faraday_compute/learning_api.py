from fastapi import APIRouter

from .learning import LearningService
from .learning_models import (
    Activation,
    CapabilitySpec,
    ContextRequest,
    Correction,
    Deactivation,
    Review,
)


def learning_router(service: LearningService) -> APIRouter:
    router = APIRouter(prefix="/v1/learning", tags=["Company learning"])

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

    @router.post("/capabilities/{capability_id}/activate")
    def activate(capability_id: str, body: Activation):
        return service.activate(capability_id, body)

    @router.post("/context")
    def context(body: ContextRequest):
        return service.context(body.name, body.workflow, body.scope)

    @router.post("/capabilities/{capability_id}/deactivate")
    def deactivate(capability_id: str, body: Deactivation):
        return service.deactivate(capability_id, body)

    @router.get("/reports/{report_id}")
    def report(report_id: str):
        return service.report(report_id)

    @router.get("/events/{resource_id}")
    def events(resource_id: str):
        return service.events(resource_id)

    return router
