"""Authenticated frozen cost assumptions and saved evaluation scorecards."""

from fastapi import APIRouter

from .decision_models import DecisionPolicy, ScorecardRequest
from .decisions import DecisionService


def decision_router(service: DecisionService) -> APIRouter:
    router = APIRouter(prefix="/v1/decisions", tags=["Model decisions"])

    @router.post("/policies", status_code=201)
    def create_policy(body: DecisionPolicy):
        return service.create_policy(body)

    @router.get("/policies")
    def policies():
        return service.list("policies")

    @router.get("/policies/{identifier}")
    def policy(identifier: str):
        return service.get("policies", identifier)

    @router.post("/scorecards", status_code=201)
    def assess(body: ScorecardRequest):
        return service.assess(body.report_id, body.policy_id)

    @router.get("/scorecards")
    def scorecards():
        return service.list("scorecards")

    @router.get("/scorecards/{identifier}")
    def scorecard(identifier: str):
        return service.get("scorecards", identifier)

    return router
