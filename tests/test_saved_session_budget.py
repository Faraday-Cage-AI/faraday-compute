"""Saved model budget recovery through the public API and MCP, with an inert worker."""

import asyncio
import time
from decimal import Decimal
from uuid import uuid4

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from test_managed_request_fit import limits
from test_managed_sagemaker import aws_managed as aws_managed
from test_managed_sagemaker import stopped_model as stopped_model
from test_workspace_mcp import managed_operator_settings, operator, stdio, tool

from faraday_compute import workspace_budget as monthly
from faraday_compute.managed_api import managed_router
from faraday_compute.managed_models import ServeSavedModel
from faraday_compute.managed_serving import SavedServing
from faraday_compute.store import Conflict


def committed(runs):
    bill = monthly.read(runs.store)
    return Decimal(bill["held_usd"]) + Decimal(bill["recorded_usd"])


def test_review_preserves_schedule_and_checks_all_limits_before_issuing_a_quote(stopped_model):
    runs, cloud, parent = stopped_model
    app = FastAPI()
    app.include_router(managed_router(runs))
    path = f"/v1/managed-runs/{parent}/serve"
    opts = dict(
        serving_seconds=900,
        serving_requests=1001,
        idle_seconds=120,
        ready_at=int(time.time()) + 600,
        l4_only=True,
    )
    params = dict(opts, prefer_warm=True, include_blocked=True)
    serving = SavedServing(runs)
    gpu = Decimal(serving.quote(parent, 900, 1)["max_serving_usd"])
    base = committed(runs) + gpu
    limits(runs, str(base + Decimal(".059999")), project=str(base + Decimal(".04")), storage=".03")
    ledger = monthly.read(runs.store)
    with TestClient(app) as client:
        # The default endpoint is still fail-fast.
        with pytest.raises(Conflict, match="inference budget"):
            client.get(path, params=opts)
        response = client.get(path, params=params)
        assert response.status_code == 200
        blocked = response.json()
        assert blocked["action"] == "blocked" and blocked["reserved"] is False
        assert "quote_sha256" not in blocked
        assert [x["reason"] for x in blocked["launch_blockers"]] == [
            "requests",
            "workspace",
            "project",
        ]
        assert blocked["request_fit"] == dict(
            serving_requests=2,
            inference_hold_usd="0.020000",
            total_hold_usd=str(gpu + Decimal(".02")),
        )
        one_over = client.get(path, params={**params, "serving_requests": 3}).json()
        assert one_over["launch_blockers"][0]["shortfall_usd"] == "0.000001"
        assert one_over["request_fit"] == blocked["request_fit"]
        allowed = client.get(path, params={**params, "serving_requests": 2}).json()
        assert allowed["action"] == "start" and "request_fit" not in allowed
        for key in [
            "artifact_sha256",
            "ready_at",
            "prewarm_at",
            "idle_seconds",
            "l4_only",
            "serving_seconds",
            "max_serving_usd",
            "cleanup_seconds",
            "run_id",
        ]:
            assert allowed[key] == blocked[key]
        assert ledger == monthly.read(runs.store) and not cloud.calls
        body = ServeSavedModel(
            **{**opts, "serving_requests": 2},
            id=uuid4(),
            quote_sha256=allowed["quote_sha256"],
            max_serving_usd=allowed["max_serving_usd"],
        )
        limits(runs, str(base + Decimal(".009999")))
        with pytest.raises(Conflict, match="Monthly workspace"):
            serving.submit(parent, body, "test")
        too_low = client.get(path, params=params).json()
        assert too_low["action"] == "blocked" and "request_fit" not in too_low
        assert "quote_sha256" not in too_low
        assert committed(runs) + gpu == base and not cloud.calls
        limits(runs, str(base + Decimal(".02")))
        key = serving.submit(parent, body, "test")["id"]
        assert serving.submit(parent, body, "test")["id"] == key
        # A quote for a session that already exists has no new capacity requirement.
        wait = client.get(path, params=params).json()
        assert wait["action"] == "wait" and wait["serving"]["session_id"] == key
        assert "quote_sha256" not in wait and "request_fit" not in wait
        assert wait["additional_compute_hold_usd"] == "0" and not cloud.calls


def test_serving_never_suggests_zero_or_trims_the_gpu(stopped_model):
    runs, cloud, parent = stopped_model
    serving = SavedServing(runs)
    runs.profile.max_reserved_usd = Decimal("4")
    plan = serving.quote(parent, 900, 1001, include_blocked=True)
    assert plan["action"] == "blocked" and "quote_sha256" not in plan
    assert [x["reason"] for x in plan["launch_blockers"]] == ["requests", "compute"]
    assert "request_fit" not in plan and not cloud.calls


def test_mcp_inspection_has_no_approval_and_requotes_the_tighter_host_cap(
    aws_managed, stopped_model, settings, tmp_path, monkeypatch
):
    runs, cloud, parent = stopped_model
    settings = managed_operator_settings(settings, aws_managed, tmp_path, monkeypatch)
    gpu = Decimal(SavedServing(runs).quote(parent, 900, 1)["max_serving_usd"])
    limits(runs, str(committed(runs) + gpu + Decimal(".04")))
    before = monthly.read(runs.store)

    async def exercise(api):
        async with stdio(api, settings, max_hold=str(gpu + Decimal(".029999"))) as client:
            args = dict(run_id=parent, serving_seconds=900, idle_seconds=60, l4_only=True)
            for count in [5, 3]:
                info = await tool(client, "quote_serving", serving_requests=count, **args)
                assert info["inspect_only"] and info["run_id"] is None
                assert "approval_digest" not in info and "quote_sha256" not in info
                assert info["host_limit"]["status"] == "exceeds_limit"
                assert info["request_fit"]["serving_requests"] == 2
                if count == 5:
                    assert info["action"] == "blocked"
                    assert info["launch_blocked"]["reason"] == "workspace"
                    assert info["studio_path"] == "/studio/budgets?workspace=home"
                else:
                    assert "studio_path" not in info and info["next_action"] == "review_host_limit"
            fresh = await tool(client, "quote_serving", serving_requests=2, **args)
            assert fresh["approval_digest"] and "request_fit" not in fresh
            assert fresh["total_hold_usd"] == info["request_fit"]["total_hold_usd"]
            assert fresh["l4_only"] and fresh["idle_seconds"] == 60
            assert before == monthly.read(runs.store) and not cloud.calls

    with operator(settings) as api:
        asyncio.run(exercise(api))
