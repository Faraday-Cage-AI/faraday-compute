"""Exercise restart and explicit continuation against two local HTTP fixtures."""

import asyncio
import json
from uuid import uuid4

import pytest
from test_full_split import MODELS, orders
from test_inference import wire as wire
from test_workspace_mcp import approval, operator, refused, stdio, tool

from faraday_compute.environment_execution import ComparisonExecution
from faraday_compute.environment_models import EnvironmentBenchmark
from faraday_compute.environment_runs import ComparisonRuns
from faraday_compute.environment_service import EnvironmentService


def interrupted(settings, wire, *, stop=False, uncertain=False):
    service = EnvironmentService(settings)
    env, dataset, expected = orders(service, wire)
    spec = EnvironmentBenchmark(
        models=MODELS, split="test", protocol="direct_answer", max_cases="all", max_requests=74
    )
    ComparisonRuns(service)
    report = service.new_report(service.plan(env, spec))
    with service.store.connection() as db:
        service.evaluations.claim(report["plan"], report["id"], db)
        service._save(report, db)
        db.execute(
            "INSERT INTO environment_runs VALUES (?,?,?,?)",
            (
                report["id"],
                "running",
                "former",
                json.dumps(
                    {
                        "approved_plan": report["plan"]["approval_digest"],
                        "events": [],
                        "stop_requested_at": "stop" if stop else None,
                    }
                ),
            ),
        )
    tasks = service.artifacts.tasks(env, "test")
    execution = ComparisonExecution(service, spec, tasks, service.detail(env), report, None)
    first = execution.batches[0]
    execution.begin_batch(first)
    execution._recorded_case(first, tasks[0])
    if uncertain:
        # Persist the second intent; no response or charge is known after the restart.
        execution.case(first["model"], tasks[1], first).prepare()
    service.inference.close()
    return report, dataset, expected


@pytest.mark.parametrize("uncertain", [True, False])
def test_recover_same_final_test_without_rebilling(settings, wire, uncertain):
    report, dataset, expected = interrupted(settings, wire, uncertain=uncertain)
    run_id = report["id"]
    original = report["plan"]
    env = original["environment_id"]
    route = f"/v1/environments/{env}"
    args = {**original["spec"], "resume_run_id": run_id}

    async def resume(api):
        async with stdio(api, settings, max_hold="1") as client:
            plan = await tool(client, "plan_benchmark", environment_id=env, **args)
            assert (
                plan["test_used"] and not plan["consumes_final_test"] and plan["run_id"] == run_id
            )
            assert plan["resume"]["previous_requests"] == 1 + uncertain
            assert plan["resume"]["unresolved_cases"] == int(uncertain)
            assert plan["total_hold_usd"] == ("0.720000" if uncertain else "0.730000")
            assert plan["maximum_model_requests"] == 73 - uncertain
            assert plan["approval_digest"] != original["approval_digest"]
            await refused(client, "start_benchmark", **approval(plan, approved=False))
            await refused(client, "start_benchmark", **approval(plan, max_hold_usd="0.71"))
            assert len(wire["requests"]) == 1
            accepted = await tool(client, "start_benchmark", **approval(plan))
            assert accepted["id"] == run_id
            assert (
                api.post(
                    route + "/runs",
                    headers={"Idempotency-Key": run_id},
                    json={**args, "approved": True, "approved_plan": plan["approval_digest"]},
                ).status_code
                == 409
            )
            for _ in range(400):
                status = await tool(client, "benchmark_status", run_id=run_id)
                if not status["active"]:
                    break
                await asyncio.sleep(0.1)
            assert status["status"] == "completed" and not status["active"], status

    with operator(settings) as api:
        assert len(wire["requests"]) == 1
        assert api.post(route + "/benchmark-plan", json={**args, "seed": 2}).status_code == 409
        assert (
            api.post(
                route + "/runs",
                headers={"Idempotency-Key": run_id},
                json={**args, "approved": True, "approved_plan": original["approval_digest"]},
            ).status_code
            == 409
        )
        assert (
            api.post(
                route + "/runs",
                headers={"Idempotency-Key": str(uuid4())},
                json={**args, "approved": True, "approved_plan": original["approval_digest"]},
            ).status_code
            == 409
        )
        asyncio.run(resume(api))
        assert api.post(route + "/benchmark-plan", json=args).status_code == 409
        (saved,) = api.get(f"/v1/environments/datasets/{dataset}/benchmarks").json()["items"]
        assert saved["id"] == run_id
        assert saved["rows"][0]["complete"] is (not uncertain)
        assert saved["rows"][0]["pass_rate"] == (None if uncertain else 36 / 37)
        assert saved["rows"][1]["pass_rate"] == 1
        final = api.get("/v1/environments/reports/" + run_id).json()
        assert final["plan"] == original and final["request_ids"][0] == report["request_ids"][0]
        assert any(event["action"] == "resume_approved" for event in final["execution"]["events"])
        assert len(final["request_ids"]) == len(final["cases"]) == 74
        assert final["batches"][0]["elapsed_ms"] is None
        assert final["request_accounting"]["not_reserved"] == int(uncertain)
    assert len(wire["requests"]) == 74 - uncertain
    for index, name in enumerate(MODELS):
        tasks = [r["messages"][0]["content"] for _, r, _ in wire["requests"] if r["model"] == name]
        assert len(tasks) == len(set(tasks)) == 37 - (index == 0 and uncertain)
        assert set(tasks) <= set(expected)


def test_manual_stop_before_restart_cannot_resume(settings, wire):
    report, _, _ = interrupted(settings, wire, stop=True)
    plan = report["plan"]
    with operator(settings) as api:
        response = api.post(
            "/v1/environments/" + plan["environment_id"] + "/benchmark-plan",
            json={**plan["spec"], "resume_run_id": report["id"]},
        )
        assert response.status_code == 409 and len(wire["requests"]) == 1
