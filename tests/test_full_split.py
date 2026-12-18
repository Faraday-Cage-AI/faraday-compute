"""A full Studio/API/MCP comparison with two HTTP fixtures and independent synthetic orders."""

import asyncio
from dataclasses import replace
from hashlib import sha256

import pytest
from pydantic import ValidationError
from test_inference import config
from test_inference import wire as wire
from test_reviewed_uploads import upload
from test_workspace_mcp import approval, operator, refused, stdio, tool

from faraday_compute.dataset_environment import from_dataset
from faraday_compute.environment_models import EnvironmentBenchmark
from faraday_compute.environment_service import EnvironmentService
from faraday_compute.harbor_bridge import runtime_available
from faraday_compute.reviewed_uploads import ReviewedUpload, build_reviewed

MODELS = ["small", "large"]


def orders(service, wire):
    for model in MODELS:
        service.inference.register(
            config(wire, name=model, model=model, limits={"max_requests": 120})
        )
    rows = [
        {
            "row": i + 2,
            "group": sha256(f"order-161-{i}".encode()).hexdigest(),
            "prompt": f"Review order {i} with {i % 7} in stock and {i % 5} requested",
            "answer": "release" if i % 7 >= i % 5 else "hold",
        }
        for i in range(180)
    ]
    body = ReviewedUpload.model_validate(
        {**upload(), "evidence_kind": "synthetic", "name": "order-status", "rows": rows}
    )
    _, dataset = build_reviewed(body, service.settings, service.artifacts)
    assert dataset["counts"] == {"train": 108, "dev": 35, "test": 37}
    env = from_dataset(service, dataset["id"])
    held = service.artifacts.tasks(env["id"], "test")
    expected = {task["input"]: task["expected"] for task in held}

    def respond(request):
        text = request["messages"][0]["content"]
        # Deliberately miss the very last task on one endpoint.
        answer = (
            "wrong"
            if text == held[-1]["input"] and request["model"] == MODELS[0]
            else expected[text]
        )
        return {
            "choices": [{"message": {"content": answer}, "finish_reason": "stop"}],
            "usage": wire["usage"],
        }

    wire["responder"] = respond
    return env["id"], dataset["id"], expected


def test_full_order_split_matches_across_endpoints(settings, wire):
    engine = "harbor" if runtime_available() else "recorded"
    settings = replace(settings, workflow_engine=engine)
    service = EnvironmentService(settings)
    env, dataset, expected = orders(service, wire)
    service.inference.close()
    route = f"/v1/environments/{env}"
    spec = dict(
        models=MODELS, split="test", protocol="direct_answer", max_cases="all", max_requests=74
    )

    async def run(api):
        async with stdio(api, settings, max_hold="1.00") as client:
            plan = await tool(client, "plan_benchmark", environment_id=env, **spec)
            assert plan["maximum_model_requests"] == 74 and plan["total_hold_usd"] == "0.740000"
            assert plan["unique_tasks_per_model"] == plan["partition_size"] == 37
            assert not plan["test_used"]
            assert not wire["requests"]
            started = await tool(client, "start_benchmark", **approval(plan))
            await refused(client, "start_benchmark", **approval(plan))
            for _ in range(600):
                report = await tool(client, "benchmark_status", run_id=started["id"])
                if not report["active"]:
                    break
                await asyncio.sleep(0.25)
            assert not report["active"] and report["status"] == "completed", report["execution"]
            assert report["responses_received"] == 74
            page = await tool(client, "list_runs", kind="benchmark", dataset_id=dataset)
            (result,) = page["items"]
            assert result["id"] == started["id"] and result["comparison_group"]
            assert [r["passed"] for r in result["rows"]] == [36, 37]
            for row in result["rows"]:
                assert row["planned_cases"] == 37 and row["tokens"] == 555
                assert row["pass_rate"] == row["passed"] / 37 and row["complete"]
            assert (await tool(client, "plan_benchmark", environment_id=env, **spec))["test_used"]
            return started["id"]

    with operator(settings) as api:
        assert (
            api.post(route + "/benchmark-plan", json={**spec, "max_requests": 73}).status_code
            == 409
        )
        policies = api.get(route + "/evaluation-policies?max_cases=all").json()
        assert len(policies["task_set"]["tasks"]) == 37
        preview = api.post(route + "/benchmark-plan", json=spec).json()
        batches = preview["batches"]
        assert [len(b["task_ids"]) for b in batches] == [20, 20, 17, 17]
        assert batches[0]["task_ids"] == batches[1]["task_ids"]
        assert batches[2]["task_ids"] == batches[3]["task_ids"]
        assert len(set(batches[0]["task_ids"] + batches[2]["task_ids"])) == 37
        run_id = asyncio.run(run(api))
        saved = api.get(f"/v1/environments/reports/{run_id}").json()
        assert saved["plan"]["execution_contract"]["engine"] == engine
        assert all(b["status"] == "completed" for b in saved["batches"])
        if engine == "harbor":
            assert all(c["harbor_verified"] for c in saved["cases"])
    for name in MODELS:
        inputs = [r["messages"][0]["content"] for _, r, _ in wire["requests"] if r["model"] == name]
        assert len(inputs) == len(set(inputs)) == 37 and set(inputs) == set(expected)


@pytest.mark.parametrize("limit", [0, 257, "ALL", "all", 21])
def test_prompt_search_cannot_bypass_its_original_task_limit(limit):
    with pytest.raises(ValidationError):
        EnvironmentBenchmark(
            models=["small"], protocol="direct_answer", prompt_search=True, max_cases=limit
        )
