"""Compare complete saved scores without replaying a request or exposing task content."""

import asyncio

from test_dataset_history import comparison as comparison
from test_dataset_history import url
from test_inference import wire as wire
from test_managed_sagemaker import aws_managed as aws_managed
from test_workspace_mcp import operator, refused, stdio, tool

from faraday_compute.environment_models import EnvironmentBenchmark


def test_explain_same_score_across_runs(comparison, wire, settings):
    service, env, dataset, other = comparison
    spec = EnvironmentBenchmark(
        models=["small"], protocol="direct_answer", max_cases=4, warmup_cases=1, repetitions=2
    )
    inputs = [t["input"] for t in service.artifacts.tasks(env, "dev")[:4]]
    correct = wire["responder"]
    misses = {0, 1}

    def answer(request):
        result = correct(request)
        if inputs.index(request["messages"][0]["content"]) in misses:
            result["choices"][0]["message"]["content"] = "injected-miss"
        return result

    wire["responder"] = answer
    initial = service.run(env, spec)
    misses = {1, 2}
    new = service.run(env, spec.model_copy(update={"models": ["large"]}))
    short = service.run(env, spec.model_copy(update={"models": ["large"], "max_cases": 2}))
    service.inference.set_enabled("small", False)
    query = dict(
        run_id=initial["id"], baseline="small", candidate_run_id=new["id"], candidate="large"
    )
    path = url(dataset) + "/changes"
    assert len(wire["requests"]) == 23

    async def check_mcp(api, expected):
        async with stdio(api, settings) as client:
            result = await tool(client, "compare_results", dataset_id=dataset, **query)
            assert result == {**expected, "compute_target": "default", "workspace_id": "home"}
            await refused(client, "compare_results", **query)
            await refused(client, "compare_results", dataset_id=other, **query)

    with operator(settings) as api:
        changes = api.get(path, params=query).raise_for_status().json()
        assert changes["counts"] == dict(fixed=2, regressed=2, both_missed=2, both_passed=2)
        assert changes["trials"] == 8 and changes["unique_tasks"] == 4
        assert len(changes["items"]) == 6 and changes["model_requests_made"] == 0
        assert {item["repetition"] for item in changes["items"]} == {1, 2}
        assert not any(
            text in str(changes)
            for text in ("Review order", "expected", "injected-miss", "canary", "base_url")
        )
        assert api.get(url(other) + "/changes", params=query).status_code == 404
        for override in [
            {"candidate_run_id": short["id"]},
            {"candidate": "missing"},
            {"candidate_run_id": initial["id"], "candidate": "small"},
        ]:
            assert api.get(path, params={**query, **override}).status_code == 409
        asyncio.run(check_mcp(api, changes))
    assert len(wire["requests"]) == 23


def test_same_run_and_missing_responses(comparison, wire, settings):
    service, env, dataset, _ = comparison
    spec = EnvironmentBenchmark(models=["small", "large"], protocol="direct_answer", max_cases=2)
    initial = service.run(env, spec)
    wire["status"] = 503
    broken = service.run(env, spec)
    path = url(dataset) + "/changes"
    with operator(settings) as api:
        query = dict(
            run_id=initial["id"],
            baseline="small",
            candidate_run_id=initial["id"],
            candidate="large",
        )
        clean = api.get(path, params=query).raise_for_status().json()
        assert clean["counts"]["both_passed"] == 2 and not clean["items"]
        query["candidate_run_id"] = broken["id"]
        assert api.get(path, params=query).status_code == 409
