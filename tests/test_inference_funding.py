"""Funding displayed before a request and enforced inside the dispatch transaction."""

import asyncio
from types import SimpleNamespace

import pytest
from test_inference import config
from test_inference import wire as wire
from test_inference_aliases import target
from test_inference_budget import charge, chat
from test_inference_budget import setup as setup
from test_managed_runs import managed as managed
from test_model_inventory import saved_model
from test_training_artifact import output as output
from test_workspace_budget import change
from test_workspace_mcp import operator, refused, stdio, tool

from faraday_compute import workspace_budget
from faraday_compute.inference import InferenceService
from faraday_compute.inference_aliases import AliasCreate, AliasPromote, AliasRollback, AliasState
from faraday_compute.inference_models import InferenceError
from faraday_compute.mcp.inference import endpoint_readiness
from faraday_compute.model_inventory import ModelInventory
from faraday_compute.open_models import _state
from faraday_compute.store import Conflict


def test_snapshot_counts_only_whole_holds_and_rechecks_on_dispatch(setup):
    service, calls, _ = setup
    original = service.endpoint("one")
    assert original["requests_remaining"] == 100
    assert original["funded_requests"] == 3 and original["funding_limit"] == "shared"
    assert "monthly_available_usd" not in original
    alias = service.aliases.create(AliasCreate(name="orders", **target(service, "one")))
    change(
        service.store,
        "0.22",
        storage_reserve_usd=".02",
        projects=[{"project": "pilot", "limit_usd": ".199999"}],
    )
    assert service.aliases.get("orders")["target"]["funded_requests"] == 1
    assert service.preview(chat("two"))["endpoint"]["funded_requests"] == 1
    service.complete(chat("orders"))
    for endpoint in [
        *service.endpoints(),
        service.endpoint("one"),
        service.aliases.list()["items"][0]["target"],
    ]:
        assert endpoint["funded_requests"] == 0 and endpoint["funding_limit"] == "project"
        assert endpoint["monthly_available_usd"] == "0.099999"
        assert endpoint["budget"]["can_dispatch"] and endpoint["requests_remaining"] >= 99
        assert _state(endpoint) == "budget_blocked"
    assert service.aliases.get("orders")["digest"] == alias["digest"]
    with pytest.raises(InferenceError, match="Monthly project") as exc:
        service.complete(chat("two"))
    assert exc.value.status == 429 and len(calls) == 1
    service.budgets.reconcile(service.requests()[0]["id"], charge(".09"))
    assert service.endpoint("two")["funded_requests"] == 1
    assert "funded_requests" not in service.endpoint("two", usage=False)
    change(service.store, "0.21", expected_revision=1, storage_reserve_usd=".02")
    assert service.endpoint("one")["funding_limit"] == "workspace"
    service.complete(chat("two"))
    assert service.endpoint("one")["funded_requests"] == 0
    assert len(calls) == 2


def test_one_monthly_snapshot_per_page_and_failure_never_advertises_funds(setup, monkeypatch):
    service, calls, _ = setup
    for name in ("one", "two"):
        service.aliases.create(AliasCreate(name="alias-" + name, **target(service, name)))
    change(service.store, "1")
    seen = []

    def broken(db):
        seen.append(True)
        raise Conflict("private error")

    monkeypatch.setattr(workspace_budget, "snapshot", broken)
    endpoints = service.endpoints()
    assert len(seen) == 1 and len(endpoints) == 2
    aliases = service.aliases.list()["items"]
    assert len(seen) == 2 and len(aliases) == 2
    assert all("Cannot verify monthly usage" in a["blocker"] for a in aliases)
    with pytest.raises(Conflict, match="Cannot verify monthly usage"):
        service.aliases.create(AliasCreate(name="other", **target(service, "one")))
    for e in [*endpoints, *(a["target"] for a in aliases), service.endpoint("one")]:
        assert e["funded_requests"] == 0 and e["funding_limit"] == "unavailable"
        assert "private error" not in str(e)
    assert not calls and not service.requests()


def test_model_name_changes_need_one_funded_request_but_pause_always_works(setup):
    service, calls, _ = setup
    routes = service.aliases
    one, two = target(service, "one"), target(service, "two")
    original = routes.create(AliasCreate(name="orders", **one))
    current = routes.change("orders", AliasPromote(expected_digest=original["digest"], **two))
    cap = {"project": current["project"], "limit_usd": "0.099999"}
    change(service.store, "1", projects=[cap])
    blocked = routes.get("orders")
    assert blocked["digest"] == current["digest"]
    assert "Monthly project" in blocked["blocker"]
    assert blocked["target"]["funded_requests"] == 0
    with pytest.raises(Conflict, match="Monthly project"):
        routes.create(AliasCreate(name="other", **one))
    for request in (
        AliasPromote(expected_digest=current["digest"], **one),
        AliasRollback(expected_digest=current["digest"], to_revision=1, reason="Restore"),
    ):
        with pytest.raises(Conflict, match="Monthly project"):
            routes.change("orders", request)
    paused = routes.change(
        "orders", AliasState(expected_digest=current["digest"], enabled=False, reason="Pause")
    )
    resume = AliasState(expected_digest=paused["digest"], enabled=True, reason="Resume")
    with pytest.raises(Conflict, match="Monthly project"):
        routes.change("orders", resume)
    assert len(routes.history("orders")["items"]) == 3
    assert len(routes.list()["items"]) == 1
    change(service.store, "0.12", storage_reserve_usd=".02", expected_revision=1)
    resumed = routes.change("orders", resume)
    assert resumed["blocker"] is None and resumed["target"]["funded_requests"] == 1
    assert not calls and not service.requests()
    assert workspace_budget.read(service.store)["held_usd"] == "0.000000"


def test_real_stdio_rechecks_after_budget_edit(settings, wire):
    service = InferenceService(settings)
    service.register(config(wire, limits={"max_requests": 2}))
    change(service.store, "0.009999")
    service.close()

    async def exercise():
        async with stdio(api, settings) as client:
            plan = await tool(client, "next_step", goal="infer")
            assert [step["tool"] for step in plan["calls"]] == ["list_budgets"]
            assert plan["studio_path"] == "/studio/budgets?workspace=home"
            assert "monthly workspace budget" in plan["title"]
            balances = await tool(client, "list_budgets")
            assert balances["workspace"]["available_usd"] == "0.009999"
            item = (await tool(client, "list_endpoints"))["items"][0]
            assert item["funded_requests"] == 0 and item["requests_remaining"] == 2
            assert item["funding_limit"] == "workspace"
            ready = await tool(client, "endpoint_readiness", model="test-model")
            assert not ready["funded"] and not ready["ready_for_smoke_test"]
            quote = {"model": "test-model", "max_tokens": 8, "prompts": ["hello"]}
            await refused(client, "quote_inference", **quote)
            change(
                service.store,
                "0.03",
                expected_revision=1,
                projects=[{"project": "fixture", "limit_usd": "0.009999"}],
            )
            limited = await tool(client, "next_step", goal="infer")
            assert limited["studio_path"] == plan["studio_path"]
            assert "monthly project budget" in limited["title"]
            assert limited["model_requests"] == 0 and limited["reserved"] is False
            change(service.store, "0.03", expected_revision=2)
            plan = await tool(client, "next_step", goal="infer")
            assert [step["tool"] for step in plan["calls"]] == [
                "endpoint_readiness",
                "quote_inference",
            ]
            ready = await tool(client, "endpoint_readiness", model="test-model")
            assert plan["studio_path"] == "/studio/inference?workspace=home"
            assert ready["ready_for_smoke_test"] and ready["funded_requests"] == 2
            assert ready["funding_limit"] == "endpoint"
            await tool(client, "quote_inference", **quote)

    with operator(settings) as api:
        asyncio.run(exercise())
    assert not wire["requests"] and not service.requests()


def test_aws_success_does_not_override_partial_funding_on_older_operator():
    class Stub:
        async def request(self, path, *args):
            if path.endswith("/readiness"):
                return dict(endpoint="demo", model_requests_made=0, ready_for_smoke_test=True)
            return dict(
                config=dict(
                    name="demo", aws={"service": "sagemaker"}, limits=dict(max_concurrency=1)
                ),
                budget=dict(config=dict(reserve_per_request_usd="0.01"), can_dispatch=True),
                enabled=True,
                requests_remaining=10,
                pending=0,
                monthly_available_usd="0.009999",
            )

    state = asyncio.run(endpoint_readiness(Stub(), SimpleNamespace(model="demo")))
    assert not state["ready_for_smoke_test"] and not state["funded"]


def test_running_model_retains_its_session_when_monthly_budget_runs_out(managed, output):
    runs, _ = managed
    identifier, _, _ = saved_model(managed, output, serving=True, iam=True)
    inventory = ModelInventory(runs)
    before = inventory.get(identifier)["serving"]
    assert before["available"] and before["funded_requests"]
    change(runs.store, "0")
    after = inventory.get(identifier)["serving"]
    assert not after["available"] and after["state"] == "budget_unavailable"
    assert after["session_id"] == before["session_id"]
    assert after["funded_requests"] == 0 and after["funding_limit"] == "workspace"
    assert inventory.list()["items"][0]["serving"]["available"] is False
    assert not runs.inference.requests()
