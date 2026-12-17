"""Exercise suggested calls over the same MCP transport used by clients."""

import asyncio
from dataclasses import replace
from uuid import uuid4

from test_inference import config
from test_inference import wire as wire
from test_managed_runs import create_budget, profile
from test_workspace_mcp import operator, refused, stdio, tool

from faraday_compute.inference import InferenceService
from faraday_compute.mcp import guide, server
from faraday_compute.source_data import SourceStore
from faraday_compute.source_demo import run_data_demo


async def follow(client, plan):
    assert plan["model_requests"] == 0 and plan["reserved"] is False
    assert plan["studio_path"].startswith("/studio/")
    replies = {}
    for step in plan["calls"]:
        name, params = step["tool"], step["arguments"]
        assert name in server.READS
        assert params["compute_target"] == plan["compute_target"]
        replies[name] = await tool(client, name, **params)
    return replies


def test_first_step_is_reversible_and_scoped(settings):
    async def exercise():
        async with stdio(api, settings) as client:
            listing = await client.list_tools()
            entry = next(t for t in listing.tools if t.name == "next_step")
            assert entry.annotations.read_only_hint
            await refused(client, "next_step", expected_workspace="ws-0123456789abcdef")
            await refused(client, "next_step", goal="canary")
            run_id = str(uuid4())
            await refused(client, "next_step", goal="train", run_id=run_id)
            await refused(client, "next_step", goal="runs", run_id=run_id, expected_tenant="other")
            pinned = await tool(
                client, "next_step", goal="runs", run_id=run_id, expected_workspace="home"
            )
            (call,) = pinned["calls"]
            assert call["tool"] == "training_status" and call["arguments"]["run_id"] == run_id
            assert pinned["reserved"] is False and pinned["model_requests"] == 0
            empty = await tool(client, "next_step", goal="runs")
            assert empty["title"] == "No training runs yet"
            await refused(client, "next_step", expected_tenant="other-tenant")
            plan = await tool(
                client, "next_step", expected_workspace="home", expected_tenant=settings.tenant
            )
            assert plan["calls"][0]["tool"] == "preview_synthetic"
            result = await follow(client, plan)
            assert result["preview_synthetic"]["count"] == 60
            assert result["preview_synthetic"]["model_requests"] == 0
            assert not (await tool(client, "workspace"))["items"]
            endpoints = await follow(client, await tool(client, "next_step", goal="infer"))
            assert not endpoints["list_endpoints"]["items"]
            assert not (await tool(client, "list_runs", kind="training"))["items"]

    with operator(settings) as api:
        asyncio.run(exercise())


def test_train_after_preparation_can_quote_without_starting(settings):
    create_budget(settings).close()
    path = settings.data_dir / "profile.json"
    path.write_text(profile(settings).model_dump_json())
    settings = replace(settings, managed_profile=path)
    store = SourceStore(settings.data_dir / settings.tenant / "sources")
    dataset = run_data_demo(settings.data_dir / "demo", store, settings.tenant)

    async def exercise():
        async with stdio(api, settings) as client:
            plan = await tool(client, "next_step", goal="train")
            assert plan["calls"][0]["arguments"]["dataset_id"] == dataset["dataset"]["id"]
            results = await follow(client, plan)
            assert list(results) == ["check_dataset", "quote_training"]
            assert results["quote_training"]["reserved"] is False
            assert not (await tool(client, "list_runs", kind="training"))["items"]

    with operator(settings) as api:
        asyncio.run(exercise())


def test_infer_preflights_only_when_one_enabled_endpoint(settings, wire):
    service = InferenceService(settings)
    service.register(config(wire, name="candidate"))

    async def exercise():
        async with stdio(api, settings) as client:
            plan = await tool(client, "next_step", goal="infer")
            results = await follow(client, plan)
            assert list(results) == ["endpoint_readiness", "quote_inference"]
            service.register(config(wire, name="other"))
            choices = await tool(client, "next_step", goal="infer")
            assert [x["tool"] for x in choices["calls"]] == ["list_endpoints"]

    with operator(settings) as api:
        asyncio.run(exercise())


def test_guide_does_not_guess_from_incomplete_results(monkeypatch):
    run = str(uuid4())

    async def runs(op, args):
        return {"items": [{"id": run, "phase": "training"}], "next_offset": None}

    async def workspace(op, args):
        return dict(items=[{"id": "a" * 64, "kind": "datasets"}], operator_truncated=True)

    monkeypatch.setattr(guide.benchmarks, "list_runs", runs)
    monkeypatch.setattr(guide.data, "workspace", workspace)
    assert asyncio.run(guide.plan(None, "auto"))[-1] == [("training_status", {"run_id": run})]
    assert asyncio.run(guide.plan(None, "train"))[-1] == [("workspace", {})]


def test_guide_wont_quote_a_different_projects_evaluation_data(monkeypatch):
    async def workspace(op, args):
        return {
            "items": [{"id": "b" * 64, "kind": "datasets", "project": "eval"}],
            "operator_truncated": False,
            "next_offset": None,
            "integrity_errors": [],
        }

    async def catalog(op, args):
        return {"available": True, "project": "train"}

    monkeypatch.setattr(guide.data, "workspace", workspace)
    monkeypatch.setattr(guide.training, "training_catalog", catalog)
    calls = asyncio.run(guide.plan(None, "train"))[-1]
    assert calls == [("training_catalog", {}), ("workspace", {})]


def test_only_finished_run_keeps_its_result_and_ambiguous_history_requires_a_choice(monkeypatch):
    identifier = str(uuid4())
    history = {"items": [{"id": identifier, "phase": "evaluation_failed"}], "next_offset": None}

    async def runs(op, args):
        return history

    monkeypatch.setattr(guide.benchmarks, "list_runs", runs)
    for goal in ("auto", "runs"):
        assert asyncio.run(guide.plan(None, goal))[-1] == [
            ("training_status", {"run_id": identifier})
        ]
    history["items"].append({"id": str(uuid4()), "phase": "stopped"})
    assert asyncio.run(guide.plan(None, "runs"))[-1] == [("list_runs", {"kind": "training"})]


def test_saved_data_can_be_checked_without_managed_compute(settings):
    store = SourceStore(settings.data_dir / settings.tenant / "sources")
    data = run_data_demo(settings.data_dir / "demo", store, settings.tenant)

    async def exercise():
        async with stdio(api, settings) as client:
            plan = await tool(client, "next_step", goal="train")
            assert plan["calls"][0]["arguments"]["dataset_id"] == data["dataset"]["id"]
            result = await follow(client, plan)
            assert list(result) == ["check_dataset", "training_catalog"]
            assert result["training_catalog"]["available"] is False

    with operator(settings) as api:
        asyncio.run(exercise())
