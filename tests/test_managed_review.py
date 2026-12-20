"""Exercise admission on the managed AWS test backend without a worker or a rental."""

import asyncio
from copy import deepcopy
from types import SimpleNamespace
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest
from fastapi import FastAPI
from fastapi.responses import JSONResponse
from fastapi.testclient import TestClient
from test_managed_drafts import launch, saved_draft, untouched
from test_managed_sagemaker import aws_managed as aws_managed

from faraday_compute.managed_api import managed_router
from faraday_compute.store import Conflict

RUNS = "/v1/managed-runs"
PIN = "X-Faraday-Profile-SHA256"


@pytest.mark.parametrize("drafted", [False, True])
def test_profile_is_bound_across_review_admission_and_recovery(aws_managed, drafted):
    runs, _, cloud, request = aws_managed
    app = FastAPI()
    principal = {"method": "cloudflare_access"}

    @app.middleware("http")
    async def identify(request, call_next):
        request.state.principal = principal
        return await call_next(request)

    @app.exception_handler(Conflict)
    def conflict(_, exc):
        return JSONResponse(status_code=409, content={"detail": str(exc)})

    app.include_router(managed_router(runs))
    with TestClient(app) as api:
        preview = (
            api.post(RUNS + "/prepare", json=request.model_dump(mode="json"))
            .raise_for_status()
            .json()
        )
        profile = api.get(RUNS + "/catalog").json()["compute"]["profile_sha256"]
        assert preview["profile_sha256"] == profile and preview["reserved"] is False
        if drafted:
            draft = saved_draft(runs, request)
            route = RUNS + "/drafts/" + draft["id"]
            body = launch(
                draft,
                training_timeout_seconds=600,
                serving_seconds=900,
                max_training_usd="2",
                max_serving_usd="2",
            ).model_dump(mode="json")
        else:
            route, body = RUNS, preview["request"]
        for headers in [{}, {PIN: ""}, {PIN: "incorrect"}, [(PIN, profile), (PIN, profile)]]:
            assert api.post(route, json=body, headers=headers).status_code == 409
        # Another revision of the same named model is now registered.
        original = runs.profile
        runs.profile = deepcopy(original)
        runs.profile.models[0].sha256 = "f" * 64
        assert runs.profile_sha256() != profile
        stale_preview = api.post(RUNS + "/prepare", json=preview["request"], headers={PIN: profile})
        assert stale_preview.status_code == 409
        for method in ("cloudflare_access", "operator_token"):
            principal["method"] = method
            resp = api.post(route, json=body, headers={PIN: profile})
            assert resp.status_code == 409
            assert "review" in resp.json()["detail"]
        untouched(runs)
        assert not cloud.calls
        runs.profile = original
        principal["method"] = "cloudflare_access"
        submitted = api.post(route, json=body, headers={PIN: profile}).raise_for_status().json()
        assert submitted["id"] == body["id"].replace("-", "")
        assert api.post(route, json=body, headers={PIN: profile}).json() == submitted
        # An interrupted request can retrieve its original receipt after a rollout
        # or disconnect. It cannot change the pin or the request to spend again.
        runs.profile = deepcopy(original)
        runs.profile.models[0].sha256 = "f" * 64
        other = runs.profile_sha256()
        for changed in (runs.profile, None):
            runs.profile = changed
            assert api.post(route, json=body, headers={PIN: profile}).json() == submitted
            assert api.post(route, json=body, headers={PIN: other}).status_code == 409
            edited = {**body, "max_training_usd": "1.5"}
            assert api.post(route, json=edited, headers={PIN: profile}).status_code == 409
        runs.profile = original
        assert len(runs.list()["items"]) == 1
        path = RUNS + "/" + submitted["id"]
        assert api.get(path).status_code == 200
        assert api.post(path + "/stop").json()["stop_requested"]
        assert not cloud.calls


def test_mcp_checks_prepare_against_catalog_during_rollout(aws_managed):
    from faraday_compute.managed_models import ManagedRunOptions
    from faraday_compute.mcp.operator import Problem
    from faraday_compute.mcp.training import prepare

    runs, _, cloud, request = aws_managed
    options = dict(
        id=str(uuid4()), dataset=request.source.id, name="review", method="sft", max_steps=24
    )
    catalog = runs.catalog()
    quote = runs.prepare(ManagedRunOptions.model_validate(options))
    profile = catalog["compute"]["profile_sha256"]
    op = SimpleNamespace(
        workspace="home",
        target="default",
        tenant="demo",
        request=AsyncMock(
            side_effect=[
                catalog,
                {**quote, "profile_sha256": "f" * 64},
                catalog,
                {**quote, "profile_sha256": profile},
            ]
        ),
    )
    with pytest.raises(Problem, match="Compute settings changed"):
        asyncio.run(prepare(op, options))
    assert asyncio.run(prepare(op, options))["compute"]["profile_sha256"] == profile
    untouched(runs)
    assert not cloud.calls
