"""Use a real stdio process, with synthetic HTTP inference or recorded control-plane responses."""

import asyncio
import json
import runpy
from decimal import Decimal
from types import SimpleNamespace
from uuid import uuid4

import httpx
import pytest
from test_inference import config
from test_inference import wire as wire
from test_trace_environments import inbox as inbox
from test_workspace_mcp import approval, operator, refused, stdio, tool

from faraday_compute.compute_policy import CLOUD_REQUIRED, cloud_only
from faraday_compute.inference import InferenceService
from faraday_compute.mcp.operator import Operator
from faraday_compute.mcp.server import LOCAL_TOOLS, TOOLS, call


def test_discovery_and_loopback_inference(settings, wire):
    service = InferenceService(settings)
    service.register(config(wire))
    service.close()

    async def exercise():
        async with stdio(api, settings) as client:
            cap = await tool(client, "capabilities")
            available = set(TOOLS) - (LOCAL_TOOLS if cloud_only() else set())
            assert available == {t.name for t in (await client.list_tools()).tools}
            assert available == {"capabilities"} | {
                n for flow in cap["workflows"].values() for n in flow
            }
            assert "start_inference" in cap["requires_approval"]
            assert not (await tool(client, "list_models"))["items"]
            budgets = (await tool(client, "list_budgets"))["items"]
            assert budgets[0]["name"] == "fixture-budget" and "approval_ref" not in str(budgets)
            req = {"model": "test-model", "prompts": ["reply to synthetic-canary"], "max_tokens": 8}
            for bad in (
                {"model": "../other"},
                {"prompts": ["a", "b"]},
                {"prompts": ["a", "b"], "delivery": "auto"},
                {"max_tokens": 65},
                {"prompts": ["datta@example.org"]},
                {"api_key": "canary"},
            ):
                await refused(client, "quote_inference", **(req | bad))
            plan = await tool(client, "quote_inference", **req)
            assert plan["total_hold_usd"] == "0.010000" and plan["model_requests_made"] == 0
            assert "canary" not in str(plan) and "INFERENCE_TEST_KEY" not in str(plan)
            for extra in ({"approved": False}, {"max_hold_usd": "0.001"}, {"prompts": ["replace"]}):
                await refused(client, "start_inference", **approval(plan, **extra))
            assert not wire["requests"]
            answer = await tool(client, "start_inference", **approval(plan))
            assert len(wire["requests"]) == 1
            assert answer["items"][0]["output"] == "private-answer-canary"
            await refused(client, "start_inference", **approval(plan))
            status = await tool(client, "inference_status", request_id=plan["run_id"])
            assert status["status"] == "completed" and "canary" not in str(status)
            assert status["estimated_token_cost_usd"] == 0.00002
            assert status["budget"]["recorded_charge_usd"] is None
            wire["payload"] = {
                "choices": [
                    {"message": {"content": "Bearer " + settings.token}, "finish_reason": "stop"}
                ],
                "usage": wire["usage"],
            }
            plan = await tool(client, "quote_inference", **req)
            protected = await tool(client, "start_inference", **approval(plan))
            assert protected["items"][0]["output_withheld"]
            assert protected["items"][0]["output"] is None
            assert len(wire["requests"]) == 2

    with operator(settings) as api:
        asyncio.run(exercise())


def test_reviewed_traces_to_verified_environment(settings, inbox):
    _, _, records, spec = inbox

    async def exercise():
        async with stdio(api, settings) as client:
            entries = await tool(client, "list_traces")
            assert "canary" not in str(entries) and "reviewer@" not in str(entries)
            assert {t["id"] for t in entries["items"]} == {r["id"] for r in records}
            preview = await tool(
                client, "preview_trace_environment", **spec.model_dump(mode="json")
            )
            assert preview["ready"] and preview["model_requests"] == 0
            kw = dict(
                **preview["selection"],
                approved_plan=preview["approved_plan"],
                acknowledge_copy=True,
                confirm_workspace="home",
                approved=True,
            )
            for wrong in (
                {"acknowledge_copy": 1},
                {"approved": False},
                {"approved_plan": "0" * 64},
                {"confirm_workspace": "ws-0000000000000000"},
            ):
                await refused(client, "build_trace_environment", **(kw | wrong))
            result = await tool(client, "build_trace_environment", **kw)
            identifier = result["id"]
            assert identifier == preview["environment_id"]
            detail = await tool(client, "environment_status", environment_id=identifier)
            assert detail["source"]["usable"] and "reviews" not in str(detail)
            checks = await tool(client, "verify_environment", environment_id=identifier)
            assert checks["passed"] and checks["checked"] == len(records)
            assert checks["model_requests"] == 0

    with operator(settings) as api:
        asyncio.run(exercise())


def make_op(handler):
    def handle(req):
        if req.url.path == "/v1/session":
            return httpx.Response(
                200, json={"method": "operator_token", "role": "operator", "tenant": "fixture"}
            )
        return httpx.Response(200, json=handler(req))

    return Operator(
        "http://127.0.0.1", "c" * 48, "home", "1", transport=httpx.MockTransport(handle)
    )


@pytest.mark.parametrize("existing", ["wait", "reuse", "start"])
def test_serving_prefers_existing_and_rechecks_quote(existing):
    parent = uuid4()
    state = dict(action=existing)
    writes = []

    def handler(req):
        assert req.url.path == f"/v1/managed-runs/{parent}/serve"
        if req.method == "GET":
            assert req.url.params["prefer_warm"] == "true"
            source = dict(run_id=parent.hex, action=state["action"], artifact_sha256="a" * 64)
            if state["action"] != "start":
                return {**source, "serving": {"state": "serving", "session_id": "a" * 32}}
            return {
                **source,
                "quote_sha256": "d" * 64,
                "serving_seconds": 300,
                "serving_requests": 3,
                "idle_seconds": 60,
                "max_serving_usd": "0.3",
                "inference_reserve_per_request_usd": "0.02",
            }
        body = json.loads(req.content)
        writes.append(body)
        return {
            "id": body["id"],
            "phase": "queued",
            "progress": {},
            "request": {"recipe": {"method": "sft"}},
        }

    async def exercise():
        op = make_op(handler)
        opts = {"run_id": str(parent), "serving_seconds": 300, "serving_requests": 3}
        async with op.http:
            if existing == "start":
                for cap in (None, Decimal("0"), Decimal("0.35")):
                    op.max_hold = cap
                    blocked = (await call(op, "quote_serving", opts)).structured_content
                    assert blocked["inspect_only"] and blocked["run_id"] is None
                    assert "approval_digest" not in blocked and not op.pending and not writes
                    if cap:
                        assert blocked["host_limit"]["shortfall_usd"] == "0.010000"
                    else:
                        assert blocked["host_limit"]["status"] == "starts_disabled"
                op.max_hold = Decimal("0.36")
            res = await call(op, "quote_serving", opts)
            assert not res.is_error
            plan = res.structured_content
            if existing != "start":
                assert plan["action"] == existing and plan["run_id"] is None
                assert not op.pending
                return
            assert plan["total_hold_usd"] == "0.360000" and plan["idle_seconds"] == 60
            assert (await call(op, "start_serving", approval(plan, max_hold_usd="0.3"))).is_error
            state["action"] = "reuse"
            assert (await call(op, "start_serving", approval(plan))).is_error
            assert not writes
            state["action"] = "start"
            plan = (await call(op, "quote_serving", opts)).structured_content
            assert not (await call(op, "start_serving", approval(plan))).is_error
            assert (await call(op, "start_serving", approval(plan))).is_error
            assert len(writes) == 1 and writes[0]["id"] == plan["run_id"]
            assert writes[0]["max_serving_usd"] == "0.300000"

    asyncio.run(exercise())


def test_scoped_serving_preserves_studio_selection_through_approval():
    parent = uuid4()
    pin = "1" * 64
    artifact = "2" * 64
    owner = dict(owner="customer", workspace="home", provider="aws", reference_suffix="1234")
    compute = dict(
        profile_sha256=pin, device="gpu", gpu_count=1, serve_saved=True, workflow_training=False
    )
    quote = dict(
        action="start",
        run_id=parent.hex,
        profile_sha256=pin,
        artifact_sha256=artifact,
        customer_compute=owner,
        quote_sha256="d" * 64,
        serving_seconds=300,
        serving_requests=3,
        idle_seconds=60,
        max_serving_usd="0.3",
        inference_reserve_per_request_usd="0.02",
    )
    writes, reads = [], []
    checks = {"inspect_only", "expected_profile_sha256", "expected_artifact_sha256"}
    rate = {
        "hourly_usd": "1.8",
        "run_overhead_usd": "0",
        "cleanup_seconds": 300,
        "instance_types": ["ml.g5.xlarge"],
        "gpu_rates": {
            "region": "us-east-1",
            "reviewed_on": "2026-12-21",
            "training": {"ml.g5.xlarge": "1.4"},
            "serving": {"ml.g5.xlarge": "1.2"},
        },
    }
    quote.update(hourly_usd="1.8", cleanup_seconds=300, gpu_rates=rate["gpu_rates"])
    option = dict(instance_type="ml.g5.xlarge", hourly_usd="1.2", full_session_usd="0.200000")
    quote["session_pricing"] = dict(overhead_usd="0", options=[option])

    def handler(req):
        if req.url.path == "/v1/managed-runs/catalog":
            assert req.method == "GET"
            return dict(
                available=True,
                execution="aws-sagemaker",
                models=[],
                customer_compute=owner,
                compute=compute,
                compute_rate=rate,
            )
        assert req.url.path == f"/v1/managed-runs/{parent}/serve"
        if req.method == "GET":
            assert req.headers["X-Faraday-Profile-SHA256"] == pin
            assert checks.isdisjoint(req.url.params)
            reads.append(req.url)
            return quote
        body = json.loads(req.content)
        writes.append(body)
        return {
            "id": body["id"],
            "phase": "queued",
            "progress": {},
            "request": {"recipe": {"method": "sft"}},
        }

    async def exercise():
        op = make_op(handler)
        op.max_hold = Decimal("1")
        opts = dict(
            run_id=str(parent),
            serving_seconds=300,
            serving_requests=3,
            expected_profile_sha256=pin,
            expected_artifact_sha256=artifact,
        )
        async with op.http:
            preview = await call(op, "quote_serving", dict(opts, inspect_only=True))
            assert not preview.is_error
            plan = preview.structured_content
            assert plan["inspect_only"] and not plan["reserved"] and plan["run_id"] is None
            assert not op.pending and "approval_digest" not in plan and "quote_sha256" not in plan
            assert plan["customer_compute"] == owner and plan["total_hold_usd"] == "0.360000"
            assert plan["session_pricing"] == quote["session_pricing"]
            for key, bad in (("full_session_usd", "0.01"), ("instance_type", "ml.g6.xlarge")):
                previous = option[key]
                option[key] = bad
                assert (await call(op, "quote_serving", opts)).is_error
                option[key] = previous
            quote["max_serving_usd"] = "0.2"
            assert (await call(op, "quote_serving", opts)).is_error
            quote["max_serving_usd"] = "0.3"
            assert not op.pending and not writes
            for field in ("profile_sha256", "artifact_sha256", "customer_compute"):
                plan = (await call(op, "quote_serving", opts)).structured_content
                prior = quote.pop(field)
                if field != "customer_compute":
                    quote[field] = "3" * 64
                assert (await call(op, "start_serving", approval(plan))).is_error
                assert not writes
                quote[field] = prior
            plan = (await call(op, "quote_serving", opts)).structured_content
            count = len(reads)
            compute["profile_sha256"] = "4" * 64
            assert (await call(op, "start_serving", approval(plan))).is_error
            assert len(reads) == count and not writes
            compute["profile_sha256"] = pin
            plan = (await call(op, "quote_serving", opts)).structured_content
            assert not (await call(op, "start_serving", approval(plan))).is_error
            assert len(writes) == 1 and checks.isdisjoint(writes[0])
            assert writes[0]["id"] == plan["run_id"] and writes[0]["quote_sha256"] == "d" * 64

            quote.pop("quote_sha256")
            state = dict(available=False, session_id="b" * 32, session_phase="queued")
            quote.update(action="wait", serving=state, additional_compute_hold_usd="0")
            assert (await call(op, "quote_serving", opts)).structured_content["action"] == "wait"
            for changed in (
                dict(session_id="bad"),
                dict(available=True),
                dict(evaluation_only="base"),
                dict(session_phase="stopped"),
            ):
                quote["serving"] = state | changed
                assert (await call(op, "quote_serving", opts)).is_error
            quote["action"] = "inspect"
            for reason in ("busy", "paused", "request_limit"):
                quote["serving"] = dict(
                    state, session_phase="serving", state=reason, requests_remaining=0
                )
                response = (await call(op, "quote_serving", opts)).structured_content
                assert response["serving"]["state"] == reason and response["inspect_only"]
                assert response["next_action"] == "review_session"
                assert response["review_session"]["tool"] == "training_status"
                assert response["review_session"]["arguments"] == {"run_id": "b" * 32}
                assert "approval_digest" not in response and not response["run_id"]
            quote["serving"]["available"] = True
            assert (await call(op, "quote_serving", opts)).is_error
            assert len(writes) == 1

    asyncio.run(exercise())


def test_serving_aborts_a_previously_approved_start_when_limits_change():
    parent = uuid4()
    block = dict(reason="workspace", available_usd="0.319999", required_usd="0.360000")
    checks = [{**block, "shortfall_usd": "0.040001", "over_limit_usd": "0.000000"}]
    current = dict(action="start", quote_sha256="d" * 64)
    writes = []

    def handler(req):
        if req.method != "GET":
            writes.append(req.url.path)
        assert req.url.params["include_blocked"] == "true"
        return dict(
            run_id=parent.hex,
            artifact_sha256="a" * 64,
            serving_seconds=300,
            serving_requests=3,
            idle_seconds=60,
            max_serving_usd="0.3",
            inference_reserve_per_request_usd="0.02",
            **current,
        )

    async def exercise():
        op = make_op(handler)
        opts = {"run_id": str(parent), "serving_seconds": 300, "serving_requests": 3}
        async with op.http:
            good = (await call(op, "quote_serving", opts)).structured_content
            current.clear()
            current.update(
                action="blocked",
                reserved=False,
                launch_blocked=block,
                launch_blockers=checks,
                inference_hold_usd="0.060000",
                total_hold_usd="0.360000",
                request_fit={"serving_requests": 2},
            )
            assert (await call(op, "start_serving", approval(good))).is_error
            result = (await call(op, "quote_serving", opts)).structured_content
            assert "request_fit" not in result and "approval_digest" not in result
            # The workspace needs at least $0.32 for one request. Do not offer
            # the untrusted server's two or a zero-request serving session.
            current.update(quote_sha256="b" * 64)
            assert (await call(op, "quote_serving", opts)).is_error
            current.update(action="start")
            assert (await call(op, "quote_serving", opts)).is_error
            assert not writes and not op.pending

    asyncio.run(exercise())


def test_cpu_training_and_costs_are_local_and_scoring_is_disjoint(settings):
    async def exercise():
        async with stdio(api, settings) as client:
            opts = {
                "columns": ["stock", "needed"],
                "quantities": ["stock", "needed"],
                "rows": [[10, 10], [21, 20], [30, 30], [19, 20], [9, 10], [29, 30]],
                "labels": [1, 1, 1, 0, 0, 0],
                "approved": True,
                "evidence_kind": "synthetic",
            }
            for bad in (
                {"approved": False},
                {"labels": [1, 1, 1, 1, 0, 0]},
                {"quantities": ["price"]},
                {"evidence_kind": "customer"},
                {"columns": ["stock", "stock"]},
            ):
                await refused(client, "train_table_model", **(opts | bad))
            if cloud_only():
                for name, payload in [
                    ("train_table_model", opts),
                    ("predict_table", {"model_id": str(uuid4()), "rows": [[10, 10]]}),
                ]:
                    blocked = await client.call_tool(name, payload)
                    assert blocked.is_error and not blocked.structured_content
                    assert blocked.content[0].text == CLOUD_REQUIRED
            else:
                fit = await tool(client, "train_table_model", **opts)
                assert fit["training_rows"] == 6 and fit["provider_requests"] == 0
                assert "rows" not in fit and not fit["saved_in_studio"]
                args = {
                    "model_id": fit["model_id"],
                    "rows": [[22, 22], [3, 4], [12, 11]],
                    "expected": [1, 0, 1],
                }
                result = await tool(client, "predict_table", **args)
                assert (
                    result["evaluation"]["correct"] == 3
                    and result["predictions"] == args["expected"]
                )
                for bad in (
                    {"model_id": str(uuid4())},
                    {"rows": [[10, 10], [1, 1], [2, 2]]},
                    {"rows": [[8, 8], [8, 8], [7, 8]]},
                    {"expected": [1]},
                    {"rows": [[1], [2], [3]]},
                ):
                    await refused(client, "predict_table", **(args | bad))
            usage = dict(
                hourly_usd="3.60",
                requests=100,
                correct=80,
                processing_seconds=10,
                billed_startup_seconds=3,
                idle_seconds=5,
                other_usd="0.007",
                reference_usd="0.03",
                reference_correct=80,
            )
            quote = await tool(client, "estimate_serving_cost", **usage)
            assert float(quote["total_usd"]) == 0.025 and float(quote["warm_per_1000_usd"]) == 0.1
            assert float(quote["min_busy_fraction_for_cost_per_correct_parity"]) == 0.5
            unknown = await tool(client, "estimate_serving_cost", **(usage | {"correct": 0}))
            assert unknown["per_correct_usd"] is None
            assert unknown["min_busy_fraction_for_cost_per_correct_parity"] is None
            for bad in ({"correct": 101}, {"reference_correct": None}, {"idle_seconds": -1}):
                await refused(client, "estimate_serving_cost", **(usage | bad))

    with operator(settings) as api:
        asyncio.run(exercise())


def test_batch_requires_revalidated_approval_and_one_receipt_per_item():
    model = "managed-" + uuid4().hex
    writes = []
    entry = {
        "enabled": True,
        "requests_remaining": 4,
        "pending": 0,
        "digest": "a" * 64,
        "config": {
            "name": model,
            "model": model,
            "aws": {"service": "sagemaker"},
            "base_url": "https://example.org/v1",
            "limits": {"max_concurrency": 4, "max_output_tokens": 20, "max_input_chars": 128},
        },
        "budget": {
            "can_dispatch": True,
            "pending": 0,
            "available_usd": "0.3",
            "digest": "b" * 64,
            "config": {"max_concurrency": 3, "reserve_per_request_usd": "0.1", "name": "demo"},
        },
    }

    def handler(req):
        if req.method == "GET":
            assert req.url.path == f"/v1/inference/endpoints/{model}"
            return entry
        assert req.url.path == "/v1/inference/batches"
        body = json.loads(req.content)
        writes.append(body)
        return {
            "items": [
                {
                    "id": x["id"],
                    "faraday": {
                        "id": x["id"],
                        "endpoint": model,
                        "endpoint_digest": entry["digest"],
                        "status": "completed",
                    },
                    "choices": [{"message": {"role": "assistant", "content": "ship"}}],
                }
                for x in body["items"]
            ]
        }

    async def exercise():
        op = make_op(handler)
        req = dict(model=model, prompts=["one", "two"], max_tokens=6)
        async with op.http:
            plan = (await call(op, "quote_inference", req)).structured_content
            assert plan["total_hold_usd"] == "0.200000" and not writes
            entry["budget"]["digest"] = "d" * 64
            assert (await call(op, "start_inference", approval(plan))).is_error and not writes
            entry["pending"] = 1
            assert (await call(op, "quote_inference", req)).is_error
            entry["pending"] = 0
            plan = (await call(op, "quote_inference", req)).structured_content
            result = (await call(op, "start_inference", approval(plan))).structured_content
            assert [x["output"] for x in result["items"]] == ["ship", "ship"]
            assert [x["id"] for x in writes[0]["items"]] == plan["request_ids"]
            assert (await call(op, "start_inference", approval(plan))).is_error
            assert len(writes) == 1

    asyncio.run(exercise())


@pytest.mark.parametrize("failure", [None, "budget", "changed", "wrong-receipt", "busy"])
def test_auto_batches_quote_every_dispatch_and_restore_order(failure):
    model = "managed-" + uuid4().hex
    prompts = ["order " * 10, "b", "f" * 61, "dd", "e" * 62]
    writes = []
    endpoint = {
        "enabled": True,
        "requests_remaining": 5,
        "pending": 0,
        "digest": "a" * 64,
        "config": {
            "name": model,
            "model": model,
            "aws": {"service": "sagemaker"},
            "base_url": "https://example.org/v1",
            "limits": {"max_concurrency": 4, "max_output_tokens": 20, "max_input_chars": 128},
        },
        "budget": {
            "can_dispatch": True,
            "pending": 0,
            "available_usd": "0.50",
            "digest": "b" * 64,
            "config": {"max_concurrency": 2, "reserve_per_request_usd": "0.1", "name": "demo"},
        },
    }

    def reply(key, text):
        return {
            "id": key,
            "faraday": {
                "id": key,
                "endpoint": model,
                "endpoint_digest": endpoint["digest"],
                "status": "completed",
            },
            "choices": [{"message": {"role": "assistant", "content": text[0]}}],
        }

    def handler(req):
        if req.method == "GET":
            assert req.url.path == f"/v1/inference/endpoints/{model}"
            return endpoint
        payload = json.loads(req.content)
        if req.url.path == "/v1/chat/completions":
            assert "items" not in payload
            rows = [
                {"id": req.headers["Idempotency-Key"], "prompt": payload["messages"][0]["content"]}
            ]
        else:
            assert req.url.path == "/v1/inference/batches"
            rows = payload["items"]
            assert len(rows) == 2
        writes.append(rows)
        endpoint["requests_remaining"] -= len(rows)
        endpoint["budget"]["available_usd"] = f"0.{endpoint['requests_remaining']}"
        results = [reply(row["id"], row["prompt"]) for row in rows]
        if failure == "budget":
            endpoint["budget"]["available_usd"] = "0.29"
        elif failure == "busy":
            endpoint["pending"] = 1
        elif failure == "changed":
            endpoint["budget"]["digest"] = "e" * 64
        elif failure == "wrong-receipt":
            results.reverse()
        return {"items": results} if len(rows) > 1 else results[0]

    async def exercise():
        op = make_op(handler)
        req = dict(model=model, prompts=prompts, max_tokens=4)
        async with op.http:
            assert (await call(op, "quote_inference", req)).is_error
            quote = await call(op, "quote_inference", dict(req, delivery="auto"))
            assert not quote.is_error and not writes
            plan = quote.structured_content
            assert plan["total_hold_usd"] == "0.500000"
            assert plan["dispatches"] == [[1, 3], [0, 2], [4]]
            assert plan["delivery"] == "auto" and prompts[0] not in str(plan)
            assert (await call(op, "start_inference", approval(plan, max_hold_usd="0.4"))).is_error
            assert not writes
            result = await call(op, "start_inference", approval(plan))
            assert (await call(op, "start_inference", approval(plan))).is_error
            if failure:
                assert result.is_error and len(writes) == 1
                return
            assert not result.is_error and [len(batch) for batch in writes] == [2, 2, 1]
            items = result.structured_content["items"]
            assert [x["receipt"]["id"] for x in items] == plan["request_ids"]
            assert [x["output"] for x in items] == [p[0] for p in prompts]

    asyncio.run(exercise())


def test_metrics_expose_validated_history_without_storage_binding():
    run = str(uuid4())
    point = {"step": 1, "values": {"loss": 0.5}, "elapsed_seconds": 1}
    snapshot = {
        "binding": None,
        "method": "sft",
        "max_steps": 2,
        "logging_steps": 1,
        "sequence": 1,
        "started_at": "2026-01-01T00:00:00Z",
        "observed_at": "2026-01-01T00:00:01Z",
        "elapsed_seconds": 1,
        "steps": 1,
        "optimizer_finished": False,
        "omitted_values": 0,
        "points": [point],
    }

    def handler(req):
        assert req.url.path == f"/v1/managed-runs/{run}/metrics"
        return {"run_id": run, "state": "reported", "snapshot": snapshot}

    async def exercise():
        op = make_op(handler)
        async with op.http:
            report = await call(op, "training_metrics", {"run_id": run})
            data = report.structured_content["snapshot"]
            assert data["points"] == [point] and "binding" not in data
            point["values"]["raw_prompt"] = 1
            assert (await call(op, "training_metrics", {"run_id": run})).is_error

    asyncio.run(exercise())


@pytest.mark.parametrize("references", [[], ["reference"]])
def test_inventory_example_runs_inference_with_or_without_reference(references, monkeypatch):
    train = runpy.run_path("examples/mcp_inventory.py")["train"]
    calls = []
    phases = iter(["serving", "stopped"])
    run_id = str(uuid4())

    async def request(name, args, **_):
        calls.append(name)
        data = {"workspace_id": "home", "run_id": run_id}
        if name.startswith("quote_") or name == "plan_benchmark":
            data.update(total_hold_usd="0.010000", approval_digest="a" * 64)
        if name == "plan_benchmark":
            assert args["models"] == ["candidate", *references]
        if name.startswith("start_"):
            assert args["approved"] and args["max_hold_usd"] == "0.010000"
            data["id"] = run_id
        if name == "training_status":
            data.update(phase=next(phases), endpoint={"model": "candidate"})
        if name == "benchmark_status":
            data["active"] = False
        if name == "task_economics":
            assert references and args["baseline"] == references[0]
        return SimpleNamespace(is_error=False, structured_content=data)

    replies = iter(["0.010000"] * 3 + ["STOP"])
    monkeypatch.setattr("builtins.input", lambda prompt: next(replies))
    saved = {"dataset": {"id": "a" * 64}, "evaluation": {"environment_id": "b" * 64}}
    options = SimpleNamespace(instance="auto", reference=references)
    asyncio.run(train(SimpleNamespace(call_tool=request), saved, "example", options))
    assert calls.count("task_economics") == bool(references)
    assert calls[-3:] == ["start_inference", "stop_training", "training_status"]


@pytest.mark.parametrize("failure", [False, True])
def test_sequential_inference_respects_capacity_receipts_and_stops(settings, wire, failure):
    service = InferenceService(settings)
    service.register(
        config(wire, limits={"max_requests": 3, "max_concurrency": 1, "max_output_tokens": 64})
    )
    service.close()
    prompts = ["ticket one", "ticket two", "ticket three"]

    def respond(body):
        if failure:
            wire["status"] = 503
        return {
            "choices": [{"message": {"content": "ok"}, "finish_reason": "stop"}],
            "usage": wire["usage"],
        }

    wire["responder"] = respond

    async def exercise():
        async with stdio(api, settings) as client:
            ready = await tool(client, "endpoint_readiness", model="test-model")
            assert ready["check"] == "configuration_only" and ready["ready_for_smoke_test"]
            req = {"model": "test-model", "max_tokens": 8, "prompts": prompts}
            await refused(client, "quote_inference", **req)
            plan = await tool(client, "quote_inference", **req, delivery="sequential")
            assert plan["delivery"] == "sequential" and plan["total_hold_usd"] == "0.030000"
            await refused(client, "start_inference", **approval(plan, max_hold_usd="0.02"))
            assert not wire["requests"]
            if failure:
                await refused(client, "start_inference", **approval(plan))
                assert len(wire["requests"]) == 2
            else:
                answer = await tool(client, "start_inference", **approval(plan))
                assert [item["receipt"]["id"] for item in answer["items"]] == plan["request_ids"]
                assert answer["delivery"] == "sequential"
                state = await tool(client, "endpoint_readiness", model="test-model")
                assert not state["ready_for_smoke_test"]
            await refused(client, "start_inference", **approval(plan))
            assert [row[1]["messages"][0]["content"] for row in wire["requests"]] == (
                prompts[:2] if failure else prompts
            )

    with operator(settings) as api:
        asyncio.run(exercise())


def test_zero_ceiling_allows_only_zero_cost_private_previews():
    from faraday_compute.mcp.operator import Problem, Start

    async def exercise():
        op = Operator("http://127.0.0.1", "c" * 48, "home", "0.00", private_studio=True)
        async with op.http:
            for cost in ("0.01", "0.00"):
                run_id = uuid4()
                plan = dict(approval_digest="d" * 64, run_id=str(run_id), total_hold_usd=cost)
                op.remember("local_lora", plan, run_id)
                args = Start.model_validate(approval(plan))
                if cost == "0.00":
                    assert op.approve("local_lora", args) == plan
                    assert run_id not in op.pending
                else:
                    with pytest.raises(Problem, match="limit"):
                        op.approve("local_lora", args)

    asyncio.run(exercise())
