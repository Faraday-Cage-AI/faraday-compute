"""Exercise suggested calls over the same MCP transport used by clients."""

import asyncio
from uuid import uuid4

import pytest
from test_inference import config
from test_inference import wire as wire
from test_managed_sagemaker import aws_managed as aws_managed
from test_workspace_mcp import managed_operator_settings, operator, refused, stdio, tool

from faraday_compute.inference import InferenceService
from faraday_compute.mcp import guide, server
from faraday_compute.source_data import SourceStore
from faraday_compute.source_demo import run_data_demo


async def follow(client, plan):
    assert plan["model_requests"] == 0 and plan["reserved"] is False
    assert plan["studio_path"].startswith("/studio/")
    assert plan["studio_path"].endswith(f"?workspace={plan['workspace_id']}")
    replies = {}
    for step in plan["calls"]:
        name, params = step["tool"], step["arguments"]
        assert name in server.READS
        assert params["compute_target"] == plan["compute_target"]
        replies[name] = await tool(client, name, **params)
    return replies


def test_budget_handoff_links_only_to_the_connected_workspace(settings):
    async def exercise():
        async with stdio(api, settings, workspace) as client:
            plan = await tool(client, "next_step", goal="budgets", expected_workspace=workspace)
            link = f"/studio/budgets?workspace={workspace}"
            assert plan["studio_path"] == link
            assert [step["tool"] for step in plan["calls"]] == ["list_budgets"]
            report = (await follow(client, plan))["list_budgets"]
            assert report["studio_path"] == link
            assert report["workspace"]["revision"] == 0
            assert "limit_usd" not in report["workspace"]
            assert report["workspace"]["usage"] == {}
            await refused(client, "next_step", goal="budgets", expected_workspace="home")
            await refused(client, "next_step", goal="budgets", run_id=str(uuid4()))
            await refused(client, "next_step", goal="budgets", dataset_id="a" * 64)

    with operator(settings) as api:
        workspace = api.post("/v1/workspaces", json={"name": "Budget Lab"}).json()["id"]
        path = f"/w/{workspace}/v1/workspace-budget?history=true"
        before = api.get(path).json()
        asyncio.run(exercise())
        assert before == api.get(path).json()


def test_studio_links_follow_the_operator_through_the_workflow(settings):
    async def exercise(workspace):
        async with stdio(api, settings, workspace) as client:
            for goal, page in (
                ("sample", "data"),
                ("runs", "training"),
                ("performance", "inference" if workspace == "home" else "evals"),
                ("infer", "inference"),
                ("monitor", "inference"),
            ):
                plan = await tool(client, "next_step", goal=goal, expected_workspace=workspace)
                assert plan["studio_path"] == f"/studio/{page}?workspace={workspace}"
                if goal == "sample":
                    args = plan["calls"][0]["arguments"]
                    assert (args["left"], args["right"]) == ("Score", "Minimum")
                    assert (args["yes"], args["no"]) == ("pass", "review")
                    assert args["count"] == 60
                assert plan["reserved"] is False and plan["model_requests"] == 0

    with operator(settings) as api:
        named = api.post("/v1/workspaces", json={"name": "Compute Lab"}).json()["id"]
        for workspace in ("home", named):
            asyncio.run(exercise(workspace))


def test_inference_budget_guidance_keeps_other_limits_separate(monkeypatch):
    item = {
        "enabled": True,
        "funded_requests": 0,
        "requests_remaining": 1,
        "budget": {"enabled": True},
    }

    async def endpoints(*_):
        return {"next_offset": None, "items": [item]}

    monkeypatch.setattr(guide.benchmarks, "list_endpoints", endpoints)
    item["funding_limit"] = "unavailable"
    assert asyncio.run(guide.predict(None))[2:] == ("budgets", [("list_endpoints", {})])
    item["funding_limit"] = "shared"
    assert asyncio.run(guide.predict(None))[2:] == ("inference", [("list_budgets", {})])
    item.update(requests_remaining=0, funding_limit="endpoint")
    assert asyncio.run(guide.predict(None))[2:] == ("inference", [("list_endpoints", {})])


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


def test_train_after_preparation_can_quote_without_starting(
    settings, aws_managed, tmp_path, monkeypatch
):
    _, _, cloud, request = aws_managed
    settings = managed_operator_settings(settings, aws_managed, tmp_path, monkeypatch)

    async def exercise():
        async with stdio(api, settings) as client:
            plan = await tool(client, "next_step", goal="train")
            assert plan["calls"][0]["arguments"]["dataset_id"] == request.source.id
            results = await follow(client, plan)
            assert list(results) == ["check_dataset", "quote_training"]
            assert results["quote_training"]["reserved"] is False
            assert results["quote_training"]["inspect_only"] is True
            assert "approval_digest" not in results["quote_training"]
            assert not (await tool(client, "list_runs", kind="training"))["items"]

    with operator(settings) as api:
        asyncio.run(exercise())
    assert not cloud.calls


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


def test_inference_skips_failed_exports_and_windows_shorter_than_startup(monkeypatch):
    async def catalog(op, args):
        return dict(
            available=True,
            compute=dict(profile_sha256="b" * 64, serve_saved=True),
            serving_preview_seconds=300,
            time_limits=dict(serving_seconds=900),
        )

    record = dict(
        phase="failed",
        kind="causal-lm",
        access={"allowed": True},
        artifact_sha256="c" * 64,
        evaluation={"gate_passed": True},
        original_startup_ms=301000,
        serving={},
    )

    async def model(op, args):
        return record

    monkeypatch.setattr(guide.training, "training_catalog", catalog)
    monkeypatch.setattr(guide.serving, "model_status", model)
    args = guide.Guide(goal="infer", run_id=uuid4())
    with pytest.raises(guide.Problem, match="stopped or serving"):
        asyncio.run(guide.saved_inference(None, args))
    record["phase"] = "stopped"
    checked, (_, _, _, calls) = asyncio.run(guide.saved_inference(None, args))
    assert "suggested_seconds" not in checked
    assert calls[0][1]["serving_seconds"] == 900 and calls[0][1]["inspect_only"]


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


def test_private_checkpoint_suggests_only_a_pinned_quote_or_its_own_status(monkeypatch):
    catalog = dict(
        available=True,
        execution="aws-sagemaker",
        compute=dict(profile_sha256="b" * 64, serve_saved=True),
        time_limits=dict(serving_seconds=1000),
        evaluation_only={"checkpoint": True},
    )
    first = dict(
        test_sha256="d" * 64, metric="exact_match", min_score=0.9, held_out=14, max_samples=14
    )
    record = dict(
        phase="failed",
        method="sft",
        kind="causal-lm",
        access={"allowed": True},
        source=dict(kind="datasets", evidence_kind="synthetic"),
        artifact_sha256="c" * 64,
        evaluation={},
        serving={},
        first_evaluation=first,
    )

    async def profile(op, args):
        return catalog

    async def model(op, args):
        return record

    monkeypatch.setattr(guide.training, "training_catalog", profile)
    monkeypatch.setattr(guide.serving, "model_status", model)
    args = guide.Guide(goal="infer", run_id=uuid4(), expected_artifact_sha256="c" * 64)

    def suggested():
        return asyncio.run(guide.saved_inference(None, args))[1][-1]

    assert suggested() == [
        (
            "quote_recheck",
            dict(
                run_id=str(args.run_id),
                target="checkpoint",
                serving_seconds=900,
                expected_profile_sha256="b" * 64,
            ),
        )
    ]
    for key, value in (
        ("access", dict(allowed=False)),
        ("serving_from", "other"),
        ("evaluation", {"score": 0}),
        ("source", dict(kind="datasets", evidence_kind="customer")),
        ("artifact_sha256", "e" * 64),
        ("first_evaluation", dict(first, held_out=0)),
        ("first_evaluation", None),
    ):
        with monkeypatch.context() as m:
            m.setitem(record, key, value)
            with pytest.raises(guide.Problem):
                suggested()
    for key, value in (
        ("customer_compute", {}),
        ("execution", "local"),
        ("available", False),
        ("evaluation_only", {}),
    ):
        with monkeypatch.context() as m:
            m.setitem(catalog, key, value)
            with pytest.raises(guide.Problem):
                suggested()
    child = uuid4()
    del record["first_evaluation"]
    record["serving_session"] = child.hex
    record["serving"] = dict(session_id=child.hex, evaluation_only="base")
    with pytest.raises(guide.Problem):
        suggested()
    record["serving"]["evaluation_only"] = "checkpoint"
    check = [("training_status", {"run_id": str(child)})]
    assert suggested() == check
    record["first_evaluation"] = first
    assert suggested() == check
    # During cleanup only the outer link remains. Never quote another job.
    record["serving"] = {"state": "not_serving", "available": False}
    assert suggested() == check
    del record["first_evaluation"]
    assert suggested() == check
    record["evaluation_run_id"] = record.pop("serving_session")
    assert suggested() == check
