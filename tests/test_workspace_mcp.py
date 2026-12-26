"""Official SDK over stdio, a temporary HTTP operator and synthetic loopback fixtures only."""

import asyncio
import json
import socket
import sys
import threading
import time
from contextlib import contextmanager
from dataclasses import replace
from decimal import Decimal
from uuid import UUID

import httpx
import pytest
import uvicorn
from mcp import Client, StdioServerParameters
from test_inference import config
from test_inference import wire as wire
from test_managed_runs import create_budget, profile
from test_synthetic_suites import RECIPE

from faraday_compute.api import create_app
from faraday_compute.compute_policy import CLOUD_REQUIRED, cloud_only
from faraday_compute.inference import InferenceService
from faraday_compute.inference_models import InferenceSetup
from faraday_compute.managed_controller import ManagedController
from faraday_compute.mcp.operator import Operator
from faraday_compute.mcp.server import call
from faraday_compute.source_data import SourceStore, sha
from faraday_compute.source_demo import run_data_demo

REVIEW = {
    "name": "stock-check",
    "project": "workspace",
    "approved_by": "reviewer",
    "rights_ref": "Synthetic fixtures",
    "principals": ["operator"],
    "approved_for_training_and_evaluation": True,
    "approve_retained_copy": True,
}


def managed_operator_settings(settings, aws_managed, tmp_path, monkeypatch):
    runs, backend, _, _ = aws_managed
    path = tmp_path / "managed.json"
    path.write_text(runs.profile.model_dump_json())
    settings = replace(settings, managed_profile=path)

    # Serve the real authenticated API with an inert worker and the fake cloud.
    def controller(managed):
        worker = ManagedController(managed, backend)
        worker.accepting = lambda: True
        worker.start = lambda: None
        return worker

    monkeypatch.setattr("faraday_compute.api.ManagedController", controller)
    return settings


@contextmanager
def operator(settings, *, active_app=None):
    # An existing TestClient already owns its comparison worker and lifecycle.
    app = create_app(settings) if active_app is None else active_app
    lifecycle = "auto" if active_app is None else "off"
    server = uvicorn.Server(uvicorn.Config(app, log_level="error", ws="none", lifespan=lifecycle))
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        origin = "http://127.0.0.1:" + str(sock.getsockname()[1])
        thread = threading.Thread(target=server.run, kwargs={"sockets": [sock]}, daemon=True)
        thread.start()
        try:
            for _ in range(500):
                if server.started:
                    break
                time.sleep(0.01)
            assert server.started
            with httpx.Client(
                base_url=origin,
                headers={"Authorization": "Bearer " + settings.token},
                trust_env=False,
            ) as api:
                yield api
        finally:
            server.should_exit = True
            thread.join(10)
            assert not thread.is_alive()


def stdio(api, settings, workspace="home", *, max_hold="0.05"):
    return Client(
        StdioServerParameters(
            command=sys.executable,
            args=["-m", "faraday_compute.mcp"],
            env={
                "FARADAY_URL": str(api.base_url),
                "FARADAY_API_TOKEN": settings.token,
                "FARADAY_WORKSPACE": workspace,
                **({"FARADAY_MCP_MAX_HOLD_USD": max_hold} if max_hold is not None else {}),
                **({"FARADAY_CLOUD_ONLY": "1"} if cloud_only() else {}),
            },
        )
    )


async def tool(client, name, /, **args):
    reply = await client.call_tool(name, args)
    assert not reply.is_error, reply.content[0].text
    assert json.loads(reply.content[0].text) == reply.structured_content
    return reply.structured_content


async def refused(client, name, /, **args):
    reply = await client.call_tool(name, args)
    assert reply.is_error and not reply.structured_content
    assert "canary" not in reply.content[0].text


def approval(plan, **changes):
    return {
        "run_id": plan["run_id"],
        "approved": True,
        "max_hold_usd": plan["total_hold_usd"],
        "approval_digest": plan["approval_digest"],
        **changes,
    }


def test_stdio_generated_and_pasted_rows_stay_in_named_workspace(settings):
    async def exercise():
        async with stdio(api, settings, workspace) as client:
            tools = {t.name: t for t in (await client.list_tools()).tools}
            assert tools["workspace"].annotations.read_only_hint
            assert not tools["save_data"].annotations.read_only_hint
            assert tools["start_benchmark"].annotations.destructive_hint
            for action in ("stop_training", "stop_benchmark"):
                assert tools[action].annotations.destructive_hint
                assert not tools[action].annotations.read_only_hint
            for t in tools.values():
                assert t.input_schema["additionalProperties"] is False
                assert "workspace" not in t.input_schema["properties"]
            await refused(client, "workspace", workspace="home")
            await refused(client, "training_status", run_id="../home")
            await refused(client, "preview_synthetic", **RECIPE, count="canary")
            assert not (await tool(client, "training_catalog"))["available"]
            preview = await tool(client, "preview_synthetic", **RECIPE, pairs=True, count=16)
            assert preview["count"] == 16 and preview["model_requests"] == 0
            rest = await tool(
                client,
                "review_data",
                preview_id=preview["preview_id"],
                offset=preview["next_offset"],
            )
            assert [r["row"] for r in rest["rows"]] == list(range(11, 17))
            body = {**REVIEW, "preview_id": preview["preview_id"]}
            for bad in (False, 1, "true"):
                await refused(
                    client, "save_data", **{**body, "approved_for_training_and_evaluation": bad}
                )
            await refused(client, "save_data", **body, rows=[])
            assert not (await tool(client, "workspace"))["items"]
            result = await tool(client, "save_data", **body)
            assert result["workspace_id"] == workspace
            assert result["evaluation"]["controls"]["wrong_rejected"] > 0
            assert "path" not in result["dataset"]
            await refused(client, "save_data", **body)
            ds = result["dataset"]["id"]
            env = result["evaluation"]["environment_id"]
            assert env in api.get(f"/w/{workspace}/v1/environments").text
            assert env not in api.get("/v1/environments").text
            check = await tool(client, "check_dataset", dataset_id=ds)
            retain = {"dataset_id": ds, "expected_dev_sha256": check["dev_sha256"]}
            await refused(client, "retain_evaluation", **retain, approve_retained_copy=False)
            kept = await tool(client, "retain_evaluation", **retain, approve_retained_copy=True)
            assert kept["environment_id"] == env
            csv = "id,question,answer,ignore\n" + "".join(
                f"raw-group-{i},test {i}?,ok {i},hidden-canary\n" for i in range(10)
            )
            paste = dict(format="csv", prompt_column="question", evidence_kind="synthetic")
            await refused(
                client,
                "preview_paste",
                **paste,
                content=csv.replace("test 1?", "Bearer secret-canary"),
            )
            projected = await tool(client, "preview_paste", **paste, content=csv)
            assert "raw-group" not in str(projected) and "canary" not in str(projected)
            assert projected["rows"][0]["group"] == sha(b"faraday-upload-v1\0raw-group-0")
            await tool(client, "save_data", **REVIEW, preview_id=projected["preview_id"])
            assert len((await tool(client, "workspace"))["items"]) == 4
            assert not api.get("/v1/data/workspace").json()["artifacts"]
            assert not api.get(f"/w/{workspace}/v1/inference/requests").json()

    with operator(settings) as api:
        workspace = api.post("/v1/workspaces", json={"name": "MCP Lab"}).json()["id"]
        asyncio.run(exercise())
    for file in settings.data_dir.rglob("*.jsonl"):
        assert b"canary" not in file.read_bytes() and b"raw-group" not in file.read_bytes()


def test_stdio_training_admission_binds_the_expanded_request(settings):
    create_budget(settings).close()
    path = settings.data_dir / "profile.json"
    path.write_text(profile(settings).model_dump_json())
    settings = replace(settings, managed_profile=path)
    store = SourceStore(settings.data_dir / settings.tenant / "sources")
    dataset = run_data_demo(settings.data_dir / "demo", store, settings.tenant)

    async def exercise():
        async with stdio(api, settings) as client:
            catalog = await tool(client, "training_catalog")
            if cloud_only():
                # This fixture is local-only. A restricted operator must not quote or admit it.
                assert not catalog["available"] and catalog["reason"] == CLOUD_REQUIRED
                await refused(
                    client,
                    "quote_training",
                    name="tiny-test",
                    dataset=dataset["dataset"]["id"],
                    model="tiny",
                    method="sft",
                )
                assert api.get("/v1/managed-runs").json()["items"] == []
                return
            assert catalog["compute_holds"]["finished"]["run_count"] == 0
            assert catalog["compute_holds"]["active_usd"] == "0.000000"
            assert catalog["instance_choices"] == ["auto"]
            assert catalog["models"][0]["name"] == "tiny"
            opts = dict(
                name="tiny-test",
                dataset=dataset["dataset"]["id"],
                model="tiny",
                method="sft",
                max_steps=1,
                serving_requests=5,
            )
            await refused(client, "quote_training", **opts, instance_type="ml.g6.xlarge")
            quote = await tool(client, "quote_training", **opts, instance_type="auto")
            assert "instance_type" not in quote["request"]
            assert quote["compute"] == catalog["compute"]
            assert quote["compute"]["device"] == "cpu" and quote["compute"]["gpu_count"] == 0
            mismatch = api.post(
                "/v1/managed-runs",
                json=quote["request"],
                headers={"X-Faraday-Profile-SHA256": "0" * 64},
            )
            assert mismatch.status_code == 409
            assert not quote["reserved"] and quote["total_hold_usd"] == "0.050000"
            for bad in (
                {"approved": False},
                {"max_hold_usd": "0.049999"},
                {"approval_digest": "b" * 64},
            ):
                await refused(client, "start_training", **approval(quote, **bad))
            assert not api.get("/v1/managed-runs").json()["items"]
            run = await tool(client, "start_training", **approval(quote))
            assert run["id"] == UUID(quote["run_id"]).hex
            await refused(client, "start_training", **approval(quote))
            tracked = await tool(client, "training_status", run_id=run["id"])
            assert tracked["model"] == "tiny"
            assert (await tool(client, "list_runs", kind="training"))["items"][0]["id"] == run["id"]
            records = api.get("/v1/managed-runs").json()["items"]
            assert len(records) == 1
            assert records[0]["request"] == {**quote["request"], "feedback_ref": None}
            cancel = dict(run_id=run["id"], approved=True, confirm_workspace="home")
            await refused(client, "stop_training", **{**cancel, "approved": False})
            await refused(client, "stop_training", **{**cancel, "confirm_workspace": "other"})
            stopped = await tool(client, "stop_training", **cancel)
            assert stopped["id"] == run["id"]
            assert stopped["stop_requested"] or stopped["phase"] == "failed"

    # No weights exist in this isolated CPU qualification profile. Staging cannot dispatch.
    with operator(settings) as api:
        asyncio.run(exercise())


def test_dataset_checkpoint_history_keeps_scope_and_skips_partial_pairs():
    from faraday_compute.mcp import benchmarks
    from faraday_compute.mcp.operator import Problem

    dataset = "a" * 64
    history = benchmarks.History(kind="benchmark", dataset_id=dataset, include_checkpoints=True)
    model = {
        "id": "a" * 32,
        "kind": "causal-lm",
        "access": {"allowed": True},
        "source": {"kind": "datasets", "id": dataset},
        "training": {},
        "serving": {},
        "evaluation": {"passed": 3, "total": 2, "gate_passed": True, "secret": "discard"},
    }
    page = dict(
        filters={"dataset_id": dataset, "kind": "causal-lm"},
        items=[model, {**model, "id": "b" * 32}],
        errors=[],
        next_cursor=18,
    )

    class Operator:
        target = "west"

        async def request(self, path):
            if path.startswith("trained-models?"):
                assert "dataset_id=" + dataset in path and "limit=4" in path
                return page
            assert path.startswith(f"environments/datasets/{dataset}/benchmarks?")
            return dict(
                dataset_id=dataset,
                items=[{}],
                next_offset=None,
                model_requests_made=0,
                checkpoint_comparison={"tool": "unexpected"},
                training_scores={"bad": True},
            )

    def fetch():
        return asyncio.run(benchmarks.list_runs(Operator(), history))

    result = fetch()
    assert "checkpoint_comparison" not in result
    assert result["training_scores"]["items"][0]["original_evaluation"] is None
    assert "discard" not in str(result)
    assert result["checkpoint_lookup"]["arguments"] == dict(
        kind="causal-lm",
        dataset_id=dataset,
        compute_target="west",
        before=18,
    )
    page.update(next_cursor=None, errors=[{}])
    assert "checkpoint_comparison" not in fetch()
    page["errors"] = []
    assert fetch()["checkpoint_comparison"]["arguments"]["compute_target"] == "west"
    for field in [
        {"access": {"allowed": False}},
        {"kind": "reward-model"},
        {"id": "a" * 32},
        {"serving_from": {"id": "a" * 32}},
        {"source": {"kind": "datasets", "id": "f" * 64}},
    ]:
        page["items"][1] = {**model, "id": "b" * 32, **field}
        with pytest.raises(Problem):
            fetch()


def test_stdio_bounded_comparison_reports_only_saved_aggregates(settings, wire):
    inference = InferenceService(settings)
    models = ["candidate", "reference"]
    for model in models:
        inference.register(config(wire, name=model, model=model, limits={"max_requests": 10}))
    # Exercise real preset discovery and preview only. Dispatch stays on the loopback fixture.
    inference.register(
        InferenceSetup(
            name="frontier",
            provider="openai",
            model="synthetic-reference",
            model_revision="fixture",
            data_policy_ref="Synthetic preview only",
            budget="fixture-budget",
            api_key_env="INFERENCE_TEST_KEY",
        ).endpoint()
    )
    inference.set_enabled("frontier", False)
    inference.close()

    async def exercise():
        async with stdio(api, settings) as client:
            endpoints = await tool(client, "list_endpoints")
            assert {e["name"] for e in endpoints["items"]} == {*models, "frontier"}
            assert "INFERENCE_TEST_KEY" not in str(endpoints)
            data = await tool(client, "preview_synthetic", **RECIPE, count=10)
            saved = await tool(client, "save_data", **REVIEW, preview_id=data["preview_id"])
            env = saved["evaluation"]["environment_id"]
            scope = dict(kind="benchmark", dataset_id=saved["dataset"]["id"])
            history = await tool(client, "list_runs", **scope)
            assert not history["items"] and history["model_requests_made"] == 0
            lookup = history["checkpoint_lookup"]
            assert lookup == {
                "tool": "list_models",
                "arguments": dict(
                    dataset_id=scope["dataset_id"], kind="causal-lm", compute_target="default"
                ),
            }
            assert not (await tool(client, lookup["tool"], **lookup["arguments"]))["items"]
            assert "checkpoint_lookup" not in await tool(client, "list_runs", **scope, offset=1)
            assert "training_scores" not in history
            included = await tool(client, "list_runs", **scope, include_checkpoints=True)
            assert included["training_scores"] == dict(
                items=[], integrity_errors=0, next_cursor=None
            )
            assert "checkpoint_comparison" not in included
            for extra in (dict(kind="training"), dict(kind="benchmark"), dict(**scope, offset=1)):
                await refused(client, "list_runs", **extra, include_checkpoints=True)
            args = dict(environment_id=env, models=models, max_cases=1, max_requests=2)
            await refused(client, "plan_benchmark", **args, personal_providers=["openai"])
            await refused(client, "plan_benchmark", **{**args, "max_requests": 1})
            frontier = await tool(
                client, "plan_benchmark", **{**args, "models": ["candidate", "frontier"]}
            )
            assert frontier["model_contracts"]["frontier"]["provider"] == "openai"
            assert frontier["blockers"] and not frontier["run_id"]
            blind = await tool(client, "plan_benchmark", **args, blind_review=True)
            assert blind["spec"]["blind_review"] and not blind["run_id"]
            assert blind["issues"][0]["code"] == "reply_capture_required"
            await refused(client, "plan_benchmark", **args, split="test", blind_review=True)
            final = await tool(client, "plan_benchmark", **args, split="test")
            assert final["consumes_final_test"] and not final["test_used"]
            blocked = await tool(client, "plan_benchmark", **args, protocol="native_tools")
            assert blocked["blockers"] and not blocked["run_id"]
            large = await tool(
                client, "plan_benchmark", **{**args, "repetitions": 3, "max_requests": 6}
            )
            await refused(client, "start_benchmark", **approval(large))
            plan = await tool(client, "plan_benchmark", **args)
            assert plan["maximum_model_requests"] == 2
            assert plan["total_hold_usd"] == "0.020000"
            assert "task_ids" not in str(plan)
            await refused(client, "start_benchmark", **approval(plan, approved=False))
            await refused(client, "start_benchmark", **approval(plan, max_hold_usd="0.01"))
            await refused(client, "start_benchmark", **approval(plan), models=["candidate"])
            await refused(client, "start_training", **approval(plan))
            assert not wire["requests"]
            run = await tool(client, "start_benchmark", **approval(plan))
            assert run["id"] == plan["run_id"]
            await refused(client, "start_benchmark", **approval(plan))
            for _ in range(100):
                report = await tool(client, "benchmark_status", run_id=run["id"])
                # The last case is saved before the worker commits its terminal state.
                # Costs and grades are final only after both commits.
                if not report["active"]:
                    break
                await asyncio.sleep(0.05)
            assert not report["active"] and report["status"] == "completed"
            assert len(wire["requests"]) == 2
            assert all(r["complete"] for r in report["comparison_metrics"]["rows"])
            assert all(
                r["model_cost"]["missing_charges"] for r in report["comparison_metrics"]["rows"]
            )
            assert "canary" not in str(report) and "task_id" not in str(report)
            recent = await tool(client, "list_runs", kind="benchmark")
            assert recent["items"][0]["id"] == run["id"]
            page = await tool(
                client, "list_runs", kind="benchmark", dataset_id=saved["dataset"]["id"]
            )
            assert page["items"][0]["id"] == run["id"] and page["model_requests_made"] == 0
            assert page["items"][0]["comparison_group"]
            assert "checkpoint_lookup" not in page
            assert {r["model"] for r in page["items"][0]["rows"]} == set(models)
            assert "canary" not in str(page) and "task_id" not in str(page)
            assert len(wire["requests"]) == 2
            paired = await tool(client, "compare_results", run_id=run["id"], baseline="reference")
            assert paired["state"] == "analysed" and paired["models"] == models
            economics = await tool(
                client, "task_economics", run_id=run["id"], baseline="reference", deadline_ms=10000
            )
            assert economics["run_id"] == run["id"] and economics["model_requests_made"] == 0
            costs = await tool(client, "cost_plan", run_id=run["id"])
            assert costs["basis"]["run_id"] == run["id"]
            assert "canary" not in str(costs) and "canary" not in str(economics)
            assert not report["active"]
            assert report["responses_received"] == report["request_accounting"]["completed"] == 2
            assert report["request_accounting"]["pending"] == 0
            # Stop on a terminal report is idempotent and cannot reissue a comparison.
            stopped = await tool(
                client, "stop_benchmark", run_id=run["id"], approved=True, confirm_workspace="home"
            )
            assert not stopped["active"] and stopped["status"] == "completed"
            assert len(wire["requests"]) == 2
            assert api.get(f"/v1/environments/reports/{run['id']}").json()["status"] == "completed"

    with operator(settings) as api:
        asyncio.run(exercise())


@pytest.mark.parametrize(
    ("origin", "space"),
    [
        ("http://example.org", "home"),
        ("https://operator.example/path", "home"),
        ("https://name@operator.example", "home"),
        ("http://127.0.0.1:8888?api-key=canary", "home"),
        ("https://operator.example", "ws-1234567890123456/../home"),
        ("https://operator.example", ""),
    ],
)
def test_reject_unsafe_configuration(settings, origin, space):
    with pytest.raises(ValueError):
        Operator(origin, settings.token, space)


@pytest.mark.parametrize("mode", ["wrong-tenant", "redirect", "forbidden", "malformed"])
def test_no_fallback_no_error_echo(settings, mode):
    paths = []
    space = "ws-1234567890123456"

    def handle(request):
        paths.append(request.url.path)
        assert request.headers["Authorization"] == "Bearer " + settings.token
        if mode == "wrong-tenant":
            return httpx.Response(
                200, json={"method": "operator_token", "role": "operator", "tenant": "home"}
            )
        if mode == "redirect":
            return httpx.Response(307, headers={"Location": "https://other.example"})
        if mode == "malformed":
            return httpx.Response(200, content=b"bad canary")
        return httpx.Response(403, json={"detail": "canary"})

    async def exercise():
        op = Operator(
            "https://compute.example", settings.token, space, transport=httpx.MockTransport(handle)
        )
        async with op.http:
            result = await call(op, "training_catalog", {})
            assert (
                result.is_error
                and "canary" not in str(result)
                and settings.token not in str(result)
            )
            assert paths == [f"/w/{space}/v1/session"]

    asyncio.run(exercise())


@pytest.mark.parametrize("pin", ["ml.g6.xlarge", "pool.h100-80GB"])
def test_instance_pin_is_catalog_only_and_rechecked_before_single_submission(settings, pin):
    """Unit contract for operators advertising the optional instance selector."""
    from test_managed_runs import request_for

    dataset = "a" * 64
    advertised = [pin]
    prepared = []
    submitted = []
    changed = False
    error = False
    drop_pin = True
    blocked_plan = {}

    def handle(request):
        if request.url.path == "/v1/session":
            return httpx.Response(
                200, json={"method": "operator_token", "role": "operator", "tenant": "demo"}
            )
        if request.url.path == "/v1/managed-runs/catalog":
            return httpx.Response(
                200,
                json={
                    "available": True,
                    "models": [{"name": "tiny", "sha256": "a" * 64}],
                    "compute_rate": {"instance_types": advertised},
                    **({"execution": "aws-sagemaker"} if pin.startswith("ml.") else {}),
                },
            )
        body = json.loads(request.content)
        if request.url.path == "/v1/managed-runs/prepare":
            run = request_for(dataset, id=body["id"], name=body["name"]).model_dump(mode="json")
            run["instance_type"] = None if drop_pin else body.get("instance_type")
            prepared.append(run)
            return httpx.Response(
                200,
                json={
                    "request": run,
                    "reserved": False,
                    "compute_hold_usd": "2",
                    "inference_hold_usd": "0.50" if changed else "0.25",
                    **blocked_plan,
                },
            )
        assert request.url.path == "/v1/managed-runs"
        submitted.append(body)
        if error == "refusal":
            return httpx.Response(
                503,
                headers={"Retry-After": "5", "X-Faraday-Request-Accepted": "false"},
                text="canary",
            )
        if error:
            raise httpx.ReadTimeout("canary")
        return httpx.Response(
            202, json={"id": body["id"], "request": body, "phase": "queued", "progress": {}}
        )

    async def exercise():
        nonlocal changed, error, drop_pin
        op = Operator(
            "https://operator.example",
            settings.token,
            "home",
            transport=httpx.MockTransport(handle),
        )
        opts = {"name": "job", "dataset": dataset, "method": "sft", "instance_type": pin}
        async with op.http:
            assert (
                await call(op, "quote_training", {**opts, "instance_type": "ml.g5.xlarge"})
            ).is_error
            assert not prepared
            assert (await call(op, "quote_training", opts)).is_error
            if cloud_only() and not pin.startswith("ml."):
                # The opaque pool has no explicit provider. Never reach prepare on this host.
                assert not prepared and not submitted
                assert (await call(op, "training_catalog", {})).structured_content[
                    "reason"
                ] == CLOUD_REQUIRED
                return
            drop_pin = False
            blocked_plan["gpu_rates"] = {"region": "us-east-1", "training": {pin: "0.80"}}
            mismatch = await call(op, "quote_training", opts)
            assert mismatch.is_error and "GPU prices changed" in mismatch.content[0].text
            assert not op.pending and not submitted
            blocked_plan.clear()
            # An older operator that ignores an explicit request count must not
            # turn the original, larger serving plan into an approvable quote.
            op.max_hold = Decimal("3")
            changed_count = await call(op, "quote_training", {**opts, "serving_requests": 2})
            assert changed_count.is_error and not op.pending and not submitted
            op.max_hold = None
            quote = (await call(op, "quote_training", opts)).structured_content
            assert quote["request"]["instance_type"] == pin
            assert quote["host_limit"] == {"status": "starts_disabled", "max_hold_usd": None}
            assert quote["next_action"] == "review_host_limit"
            assert quote["inspect_only"] and "approval_digest" not in quote and not op.pending
            for cap, shortfall in (("0.01", "2.240000"), ("2.249999", "0.000001")):
                op.max_hold = Decimal(cap)
                blocked = (await call(op, "quote_training", opts)).structured_content
                assert blocked["host_limit"]["status"] == "exceeds_limit"
                assert blocked["host_limit"]["shortfall_usd"] == shortfall
                assert "studio_path" not in blocked
                assert blocked["inspect_only"] and not blocked["reserved"]
                assert "approval_digest" not in blocked and not op.pending and not submitted
            op.max_hold = Decimal("2.25")
            for scope in ("project", "workspace"):
                blocked_plan["launch_blocked"] = {
                    "reason": scope,
                    "available_usd": "0.050000",
                    "required_usd": "2.250000",
                }
                plan = await call(op, "quote_training", {**opts, "inspect_only": True})
                assert plan.structured_content["launch_blocked"] == blocked_plan["launch_blocked"]
                assert plan.structured_content["studio_path"] == op.budget_path
                assert "approval_digest" not in plan.structured_content
                assert (await call(op, "quote_training", opts)).is_error
                assert not op.pending and not submitted
            first = blocked_plan["launch_blocked"]
            detail = {**first, "over_limit_usd": "0.000000", "shortfall_usd": "2.200000"}
            for bad in (
                [],
                [detail, detail],
                [{"reason": "active_runs"}],
                [first],
                [{**detail, "shortfall_usd": "0.000000"}],
                [detail, {"reason": "active_runs", "required_usd": "0.000000"}],
            ):
                blocked_plan["launch_blockers"] = bad
                assert (await call(op, "quote_training", {**opts, "inspect_only": True})).is_error
            del blocked_plan["launch_blocked"]
            assert (await call(op, "quote_training", opts)).is_error
            assert not op.pending and not submitted
            blocked_plan.clear()
            quote = (await call(op, "quote_training", opts)).structured_content
            assert quote["host_limit"]["status"] == "within_limit"
            args = approval(quote)
            op.max_hold = 0
            assert (await call(op, "start_training", args)).is_error
            op.max_hold = 3
            assert (await call(op, "start_training", {**args, "instance_type": "auto"})).is_error
            changed = True
            assert (await call(op, "start_training", args)).is_error
            assert not submitted
            quote = (await call(op, "quote_training", opts)).structured_content
            advertised.clear()
            assert (await call(op, "start_training", approval(quote))).is_error
            assert not submitted
            advertised.append(pin)
            quote = (await call(op, "quote_training", opts)).structured_content
            result = await call(op, "start_training", approval(quote))
            assert not result.is_error and submitted == [prepared[-1]]
            assert submitted[0]["instance_type"] == pin
            for error in ("timeout", "refusal"):
                quote = (await call(op, "quote_training", opts)).structured_content
                result = await call(op, "start_training", approval(quote))
                assert result.is_error and "canary" not in str(result)
                message = result.content[0].text
                if error == "timeout":
                    assert "training_status" in message and quote["run_id"] in message
                else:
                    assert "declined" in message and "Wait at least 5 seconds" in message
                    assert "fresh training quote" in message and "training_status" not in message
                assert (await call(op, "start_training", approval(quote))).is_error
            assert len(submitted) == 3

    asyncio.run(exercise())


def test_paste_preview_parses_locally_binds_exact_fields_and_expires(settings):
    records = [{"id": i, "prompt": f"test {i}", "answer": i, "wrong": i + 1} for i in range(6)]
    tabular = "\n".join(
        ["id\tprompt\tanswer\twrong", *["\t".join(map(str, row.values())) for row in records]]
    )
    seen = []

    def handle(request):
        seen.append((request.method, request.url.path, request.content))
        if request.url.path == "/v1/session":
            return httpx.Response(
                200, json={"method": "operator_token", "role": "operator", "tenant": "demo"}
            )
        return httpx.Response(409, json={"detail": "raw error canary"})

    async def exercise():
        op = Operator(
            "http://localhost", settings.token, "home", transport=httpx.MockTransport(handle)
        )
        async with op.http:
            common = dict(evidence_kind="synthetic", rejected_column="wrong")
            previews = []
            for kind, content in [
                ("json", json.dumps(records)),
                ("jsonl", "\n".join(map(json.dumps, records))),
                ("tsv", tabular),
            ]:
                response = await call(
                    op, "preview_paste", dict(common, format=kind, content=content)
                )
                assert not response.is_error
                previews.append(response.structured_content)
            assert previews[0]["rows"] == previews[1]["rows"] == previews[2]["rows"]
            assert previews[0]["rows"][0]["rejected"] == "1"
            for invalid in [
                tabular.replace("test 2", "test 3"),
                tabular.replace("id", "answer"),
                tabular.replace("test 1", settings.token),
            ]:
                response = await call(
                    op, "preview_paste", dict(common, format="tsv", content=invalid)
                )
                assert response.is_error and settings.token not in str(response)
            assert set(seen) == {("GET", "/v1/session", b"")}
            body = {
                **REVIEW,
                "approve_retained_copy": False,
                "preview_id": previews[0]["preview_id"],
            }
            response = await call(op, "save_data", body)
            assert response.is_error and "canary" not in str(response)
            assert seen[-1][:2] == ("POST", "/v1/data/reviewed-uploads")
            assert json.loads(seen[-1][2])["rows"] == previews[0]["rows"]
            assert (await call(op, "save_data", body)).is_error
            for _ in range(8):
                op.remember("data", {})
            review = {"preview_id": previews[1]["preview_id"]}
            assert (await call(op, "review_data", review)).is_error
            assert len([s for s in seen if s[0] == "POST"]) == 1

    asyncio.run(exercise())


def test_stopping_requires_exact_workspace_and_boolean_approval_without_retries():
    space = "ws-1234567890abcdef"
    run = str(UUID(int=23))
    posts = []

    def handle(request):
        path = request.url.path
        assert path.startswith(f"/w/{space}/v1/")
        if request.method == "GET":
            return httpx.Response(
                200, json={"method": "operator_token", "role": "operator", "tenant": space}
            )
        posts.append(path)
        if "managed-runs" in path:
            return httpx.Response(
                200,
                json={
                    "id": run,
                    "phase": "stopping",
                    "stop_requested": True,
                    "request": {"recipe": {"method": "sft"}},
                    "progress": {"reason": "Stopped by request", "provider_error": "private"},
                },
            )
        return httpx.Response(
            200,
            json={
                "id": run,
                "status": "incomplete",
                "execution": {"state": "stopping"},
                "plan": {"spec": {"models": ["model"]}},
            },
        )

    async def exercise():
        op = Operator("https://example.com", "z" * 36, space, transport=httpx.MockTransport(handle))
        args = {"run_id": run, "approved": True, "confirm_workspace": space}
        async with op.http:
            for name in ("stop_training", "stop_benchmark"):
                for changed in (
                    {"approved": False},
                    {"approved": "yes"},
                    {"confirm_workspace": "home"},
                    {"run_id": "../other"},
                    {"workspace": "home"},
                ):
                    assert (await call(op, name, {**args, **changed})).is_error
            assert not posts
            trained = (await call(op, "stop_training", args)).structured_content
            assert trained["reason"] == "Stopped by request" and "private" not in str(trained)
            result = (await call(op, "stop_benchmark", args)).structured_content
            assert result["active"] and result["execution"]["state"] == "stopping"
            prefix = f"/w/{space}/v1/"
            assert posts == [
                f"{prefix}managed-runs/{run}/stop",
                f"{prefix}environments/reports/{run}/stop",
            ]

    asyncio.run(exercise())


def test_mcp_synthetic_diagnostics_require_consistent_numeric_positions():
    from faraday_compute.mcp.training import evaluation_fields

    rows = {"incorrect": [1, 3], "errors": [4]}
    report = {"passed": 1, "errors": 1, "total": 4, "synthetic_test_rows": rows}
    assert evaluation_fields(report) == report
    for bad in (
        {"incorrect": [True, 3]},
        {"errors": [0]},
        {"errors": [5]},
        {"errors": ["secret"]},
        {"errors": [1]},
        {"incorrect": [3, 3]},
        {"incorrect": [3, 1]},
        {"incorrect": []},
        {"prompt": "secret"},
    ):
        value = evaluation_fields({**report, "synthetic_test_rows": rows | bad})
        assert "synthetic_test_rows" not in value


def test_evaluation_projections_keep_only_verified_counts():
    from faraday_compute.mcp.serving import model_info
    from faraday_compute.mcp.training import status

    report = {
        "errors": 2,
        "latency_ms": {"p50": 1},
        "failure_counts": {"timeout": 1, "invalid_usage": 1},
    }

    def exposed():
        return [
            status({"request": {"recipe": {"method": "sft"}}, "progress": {"evaluation": report}})[
                "evaluation"
            ],
            model_info(
                {"access": {}, "serving": {}, "source": {}, "training": {}, "evaluation": report}
            )["evaluation"],
        ]

    training, model = exposed()
    assert training == report
    assert model == {"errors": 2, "failure_counts": report["failure_counts"]}
    for invalid in ({"private": 2}, {"timeout": 2.0}, {"timeout": 1}, ["private"]):
        report["failure_counts"] = invalid
        assert all("failure_counts" not in projection for projection in exposed())


def test_stdio_can_reach_datasets_beyond_the_mixed_inventory_limit(settings):
    store = SourceStore(settings.data_dir / settings.tenant / "sources")
    ids = {
        store._write("datasets", {"counts": {"train": i}}, {"train.sft.jsonl": b"{}"})["id"]
        for i in range(203)
    }
    for i in range(201):
        store._write("snapshots", {"record_count": i}, {"records.jsonl": b"{}"})

    async def exercise():
        async with stdio(api, settings) as client:
            preview = await tool(client, "preview_synthetic", **RECIPE, pairs=True, count=16)
            saved = await tool(client, "save_data", **REVIEW, preview_id=preview["preview_id"])
            ids.add(saved["dataset"]["id"])
            ids.add(saved["evaluation"]["environment_id"])
            seen = []
            after = 0
            pin = None
            while after is not None:
                result = await tool(client, "workspace", offset=after, limit=50, inventory=pin)
                pin = result["inventory"]
                assert result["operator_truncated"] and result["integrity_errors"] == 0
                seen.extend(row["id"] for row in result["items"])
                after = result["next_offset"]
                assert after is None or after == len(seen) <= len(ids)
            assert len(seen) == len(ids) and set(seen) == ids
            assert seen[-1] == saved["evaluation"]["environment_id"]
            store._write("snapshots", {"record_count": 404}, {"records.jsonl": b"{}"})
            await refused(client, "workspace", offset=50, inventory=pin)

    with operator(settings) as api:
        asyncio.run(exercise())


def test_workspace_pin_detects_retained_environment_without_a_new_dataset(settings):
    async def exercise():
        async with stdio(api, settings) as client:
            page = await tool(client, "workspace", limit=1)
            first = api.get("/v1/data/workspace").raise_for_status().json()
            api.post(
                "/v1/environments/from-dataset",
                json={"dataset": dataset, "approve_retained_copy": True},
            ).raise_for_status()
            assert first["inventory"] == api.get("/v1/data/workspace").json()["inventory"]
            await refused(client, "workspace", offset=1, inventory=page["inventory"])
            fresh = await tool(client, "workspace", limit=1)
            assert fresh["inventory"] != page["inventory"]
            more = await tool(client, "workspace", offset=1, inventory=fresh["inventory"])
            assert len(more["items"]) == 1 and more["items"][0]["dataset_id"] == dataset
            assert more["next_offset"] is None

    with operator(settings) as api:
        dataset = api.post("/v1/data/demo").raise_for_status().json()["dataset"]["id"]
        asyncio.run(exercise())
