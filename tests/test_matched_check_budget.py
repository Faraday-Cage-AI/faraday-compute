"""Matched checkpoint estimates use both exports without authorizing a launch."""

import asyncio
from decimal import Decimal

import pytest
from pydantic import ValidationError
from test_base_check import cap
from test_managed_sagemaker import aws_managed as aws_managed
from test_saved_evaluation_profiles import change_pool
from test_saved_evaluation_profiles import recovered_pair as recovered_pair
from test_workspace_mcp import operator, refused, stdio, tool

from faraday_compute import api
from faraday_compute.checkpoint_plan import MatchedCheckPlan


@pytest.fixture
def recovered_http(aws_managed, recovered_pair, settings, monkeypatch):
    runs, _, cloud, _ = aws_managed
    change_pool(runs)
    monkeypatch.setattr(api, "ManagedRuns", lambda *args: runs)
    monkeypatch.setattr(api, "ManagedController", lambda *args: runs.controller)
    monkeypatch.setattr(runs.controller, "start", lambda: None)
    monkeypatch.setattr(runs.controller, "close", lambda: None)
    before = runs.list()
    with operator(settings) as http:
        yield http
    assert not cloud.calls and runs.list() == before


def test_host_cap_survives_shared_input_limit(recovered_http, settings, recovered_pair):
    a, b, *_ = recovered_pair

    async def exercise():
        async with stdio(recovered_http, settings, max_hold="0.1") as client:
            q = await tool(client, "quote_recheck", run_id=a, match_with=b, target="checkpoint")
            assert q["inspect_only"] and "approval_digest" not in q
            assert q["max_input_tokens"] == 512
            assert q["host_limit"]["status"] == "exceeds_limit"
            assert q["host_limit"]["max_hold_usd"] == "0.100000"

    asyncio.run(exercise())


def test_plan_for_recovered_pair(recovered_http, settings, recovered_pair, aws_managed):
    http = recovered_http
    runs, _, _, _ = aws_managed
    a, b, _, peer = recovered_pair
    cap(runs, Decimal("0.2"))
    path = f"/v1/managed-runs/{a}/recheck-plan?candidate={b}&include_execution=true"
    pin = runs.profile_sha256()
    headers = {"X-Faraday-Profile-SHA256": pin}
    assert http.get(path, headers=headers).status_code == 409
    path += "&matched=true"
    assert http.get(path).status_code == 409
    assert http.get(path + f"&candidate={a}", headers=headers).status_code == 409
    response = http.get(path, headers=headers)
    assert response.status_code == 200, response.text
    assert "no-store" in response.headers["Cache-Control"]
    plan = response.json()
    assert plan["profile_sha256"] == pin and plan["max_input_tokens"] == 512
    assert plan["matched_test"]["settings"]["max_tokens"] == 32
    assert plan["matched_test"]["settings"]["max_samples"] == 10
    assert plan["baseline"]["state"] == "ready"
    assert plan["candidate"]["state"] == "graded"
    assert plan["candidate"]["evaluation_run_id"] == peer
    assert plan["remaining_checks"] == 1 and plan["comparison"] is None
    assert plan["serving_requests"] == 0 and plan["reserved"] is False
    assert "quote_sha256" not in response.text and "approval_digest" not in response.text
    price = plan["standard"]
    for mismatch in (
        {"remaining_checks": 2},
        {"reserved": 0},
        {"reserved": True},
        {"serving_requests": 1},
        {"shorter": price},
        {"standard": dict(price, remaining_hold_usd="0.000000")},
    ):
        with pytest.raises(ValidationError):
            MatchedCheckPlan.model_validate(plan | mismatch)
    assert price["seconds"] == 900
    assert price["hold_usd"] == price["remaining_hold_usd"]
    assert Decimal(price["shortfall_usd"]) == Decimal(price["hold_usd"]) - Decimal("0.2")

    async def exercise():
        async with stdio(http, settings, max_hold="0.1") as client:
            params = dict(baseline=a, candidate=b, plan_checks=True)
            err = await client.call_tool("compare_models", params)
            assert err.is_error and "matched=true" in err.content[0].text
            data = await tool(client, "compare_models", matched=True, **params)
            assert data["standard"]["host_limit"]["status"] == "exceeds_limit"
            assert data["standard"]["hold_usd"] == price["hold_usd"]
            assert data["remaining_checks"] == 1
            assert "approval_digest" not in data and "quote_sha256" not in data
            await refused(client, "compare_models", matched=True, latest=True, **params)
            await refused(
                client, "compare_models", matched=True, additional_candidates=[a], **params
            )

    asyncio.run(exercise())
