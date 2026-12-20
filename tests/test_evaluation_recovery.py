"""All requests stay on loopback. Verify score changes through the real API and stdio MCP."""

import asyncio
import json
from dataclasses import replace

import pytest
from test_inference import config
from test_inference import wire as wire
from test_workspace_mcp import approval, operator, refused, stdio, tool

from faraday_compute.environment_demo import example
from faraday_compute.environment_models import EnvironmentBenchmark
from faraday_compute.environment_regrade import grade
from faraday_compute.environment_service import EnvironmentService
from faraday_compute.harbor_bridge import runtime_available
from faraday_compute.source_data import jsonl
from faraday_compute.trace_models import TraceRevocation
from faraday_compute.traces import TraceService


def setup_orders(settings, wire, *, capture=True, paired=False):
    service = EnvironmentService(settings)
    spec, _ = example(service.tenant)
    content = jsonl(
        [
            {
                "id": f"order-{i}",
                "group": f"group-{i}",
                "input": f"Review order {i}",
                "expected": "release" if i % 2 else "hold",
                "approved": True,
                "review_ref": "Synthetic only",
            }
            for i in range(640)
        ]
    ).decode()
    env = service.create(spec, content)["id"]
    policy = {
        "project": spec.policy.project,
        "workflow": spec.name,
        "source_kind": "inference",
        "source_ref": "synthetic:regrade",
        "evidence_kind": "synthetic",
        "consent": {
            "policy": spec.policy,
            "fields": ["output"],
            "retention_days": 7,
            "redaction_ref": "Synthetic fixtures",
        },
    }
    service.inference.register(
        config(wire, name="orders", limits={"max_requests": 200}, trace=policy if capture else None)
    )

    if paired:
        service.inference.register(
            config(
                wire,
                name="second",
                model="second",
                model_revision="second-v1",
                limits={"max_requests": 200},
                trace=policy,
            )
        )

    def respond(body):
        value = int(body["messages"][0]["content"].split()[-1])
        answer = "RELEASE" if value % 2 else "hold"
        if value % 7 == 0:
            answer = "wrong-answer-canary"
        return {
            "choices": [{"message": {"content": answer}, "finish_reason": "stop"}],
            "usage": wire["usage"],
        }

    wire["responder"] = respond
    return service, env


def comparison(service, env, count=5, split="dev"):
    result = service.run(
        env,
        EnvironmentBenchmark(
            models=["orders"],
            protocol="direct_answer",
            split=split,
            max_cases=count,
            max_requests=count,
        ),
    )
    service.inference.close()
    return result


def test_regrade_100_without_dispatch(settings, wire):
    service, env = setup_orders(settings, wire)
    run = comparison(service, env, 100)
    assert len(wire["requests"]) == 100
    path = f"/v1/environments/reports/{run['id']}"

    async def check(api):
        async with stdio(api, settings) as client:
            preview = await tool(client, "preview_regrade", run_id=run["id"], grader="label-v1")
            assert preview["graded"] == 100 and preview["model_requests_made"] == 0
            assert not preview["excluded"] and not preview["history"]
            assert "wrong-answer-canary" not in json.dumps(preview)
            (row,) = preview["rows"]
            assert row["before"] == run["summary"][0]["passed"]
            assert row["before"] < row["after"] < 100
            assert len(preview["changes"]) == row["after"] - row["before"]
            assert all(c["reason"] == "case" for c in preview["changes"])
            args = {k: preview[k] for k in ("preview_id", "approval_digest")}
            await refused(client, "save_regrade", **args, approved=False)
            saved = await tool(client, "save_regrade", **args, approved=True)
            await refused(client, "save_regrade", **args, approved=True)
            assert saved["history"][0]["changes"] == preview["changes"]
            assert "wrong-answer-canary" not in json.dumps(saved)

    with operator(settings) as api:
        asyncio.run(check(api))
        assert api.get(path).json()["cases"] == run["cases"]
        second = api.get(path + "/regrades").json()
        assert not second["changes"] and len(second["history"]) == 1
        assert (
            api.post(
                path + "/regrades",
                json={
                    "approved": True,
                    "grader": "label-v1",
                    "approval_digest": second["approval_digest"],
                },
            ).status_code
            == 409
        )
        assert api.get(path + "/regrades?grader=json-v1").status_code == 409
        assert api.get(path + "/regrades?grader=arbitrary").status_code == 422
    assert len(wire["requests"]) == 100


@pytest.mark.parametrize("mode", ["revoked", "expired", "redacted", "no-capture", "final"])
def test_unavailable_answers_are_excluded(settings, wire, mode):
    service, env = setup_orders(settings, wire, capture=mode != "no-capture")
    run = comparison(service, env, split="test" if mode == "final" else "dev")
    path = f"/v1/environments/reports/{run['id']}/regrades"
    with operator(settings) as api:
        response = api.get(path)
        if mode == "final":
            assert response.status_code == 409
            return
        card = response.json()
        save = dict(approved=True, grader=card["grader"], approval_digest=card["approval_digest"])
        if mode == "no-capture":
            assert not card["graded"] and card["excluded"] == {"unavailable": 5}
            assert card["unavailable_by_reason"] == {"capture_off": 5}
            assert "wrong-answer-canary" not in response.text
            assert api.post(path, json=save).status_code == 409
            return
        assert len(api.post(path, json=save).json()["history"]) == 1
        assert len(api.post(path, json=save).json()["history"]) == 1
        traces = TraceService(settings)
        record = traces.get(traces.list()["items"][0]["id"])
        if mode == "revoked":
            traces.revoke(
                record["id"], TraceRevocation(digest=record["digest"], reason="consent_withdrawn")
            )
        else:
            with service.store.connection() as db:
                change = "redactions=1" if mode == "redacted" else "expires_at='2000-01-01'"
                db.execute(f"UPDATE traces SET {change} WHERE id=?", (record["id"],))
        assert api.post(path, json=save).status_code == 409
        current = api.get(path).json()
        assert current["graded"] == 4 and current["excluded"] == {"unavailable": 1}
        assert current["unavailable_by_reason"] == {"not_available": 1}
        assert not current["history"]
    assert len(wire["requests"]) == 5


def test_json_grader_checks_types_and_duplicates():
    assert grade('{"a": 1, "b": 2}', '{"b":2,"a":1}', "json-v1")
    assert not grade('{"b":true}', '{"b":1}', "json-v1")
    assert not grade('{"a":1,"a":2}', '{"a":2}', "json-v1")


def test_provider_retry_through_stdio(settings, wire):
    engine = "harbor" if runtime_available() else "recorded"
    settings = replace(settings, workflow_engine=engine)
    service, env = setup_orders(settings, wire)
    service.inference.close()
    timed = {2: 408, 24: 504, 65: 504}
    wire["response_status"] = lambda _: timed.get(len(wire["requests"]), 200)
    args = dict(
        environment_id=env,
        models=["orders"],
        protocol="direct_answer",
        max_cases=100,
        max_requests=100,
    )
    base = "/v1/environments/"

    async def terminal(client, run_id):
        for _ in range(1200):
            status = await tool(client, "benchmark_status", run_id=run_id)
            if not status["active"]:
                assert status["status"] == "completed", status
                return status
            await asyncio.sleep(0.15)
        pytest.fail("Comparison did not finish")

    async def exercise(api):
        async with stdio(api, settings, max_hold="1") as client:
            quote = await tool(client, "plan_benchmark", **args)
            assert quote["regrade_capture"] == {"orders": "output_requested"}
            await tool(client, "start_benchmark", **approval(quote))
            run = quote["run_id"]
            initial = await terminal(client, run)
            assert initial["comparison_metrics"]["rows"][0]["pass_rate"] is None
            assert initial["retryable_timeouts"] == 3
            assert len(wire["requests"]) == 100
            before = api.get(base + "reports/" + run).json()
            assert before["request_accounting"]["failed"] == 3
            retry = dict(**args, resume_run_id=run, retry_timeouts=True)
            await refused(client, "plan_benchmark", **{**retry, "split": "test"})
            await refused(client, "plan_benchmark", **{**retry, "seed": 1})
            await refused(client, "plan_benchmark", **{**retry, "retry_timeouts": False})
            fresh = await tool(client, "plan_benchmark", **retry)
            assert fresh["maximum_model_requests"] == 3
            assert fresh["resume"]["remaining_by_model"] == {"orders": 3}
            assert fresh["run_id"] == run and fresh["total_hold_usd"] == "0.030000"
            assert fresh["approval_digest"] != quote["approval_digest"]
            await refused(client, "start_benchmark", **approval(quote))
            await refused(client, "start_benchmark", **approval(fresh, max_hold_usd="0.02"))
            await refused(client, "start_benchmark", **approval(fresh, approved=False))
            assert len(wire["requests"]) == 100
            await tool(client, "start_benchmark", **approval(fresh))
            await refused(client, "start_benchmark", **approval(fresh))
            final = await terminal(client, run)
            await refused(client, "plan_benchmark", **retry)
            assert final["comparison_metrics"]["rows"][0]["complete"]
            assert not final["comparison_metrics"]["rows"][0]["throughput"]["complete"]
            after = api.get(base + "reports/" + run).json()
            assert after["plan"] == before["plan"]
            assert after["request_costs"]["held_usd"] == "1.030000"
            assert after["request_costs"]["awaiting_charge_review"] == 103
            assert after["request_ids"][:100] == before["request_ids"]
            assert len(after["original_timeouts"]) == 3 and len(after["cases"]) == 100
            assert len(set(after["request_ids"])) == 103
            for first in after["original_timeouts"]:
                retried = next(c for c in after["cases"] if c["task_id"] == first["task_id"])
                assert retried["elapsed_ms"] == round(
                    first["elapsed_ms"] + retried["retry_elapsed_ms"], 3
                )
            assert not any(c["status"] == "model_request_failed_or_blocked" for c in after["cases"])
            assert all(c in after["cases"] for c in before["cases"] if c["requests"])
            assert any(c["status"] == "incorrect" for c in after["cases"])
            assert any(e["action"] == "retry_approved" for e in after["execution"]["events"])
            if engine == "harbor":
                assert all(c["harbor_verified"] for c in after["cases"])
            regraded = await tool(client, "preview_regrade", run_id=run, grader="label-v1")
            assert regraded["graded"] == 100
            assert regraded["rows"][0]["before"] < regraded["rows"][0]["after"] < 100

    with operator(settings) as api:
        asyncio.run(exercise(api))
    prompts = [body["messages"][0]["content"] for _, body, _ in wire["requests"]]
    assert len(prompts) == 103 and len(set(prompts)) == 100
    assert set(prompts[100:]) == {prompts[i - 1] for i in timed}


@pytest.mark.parametrize("status", [400, 429, 500, 503])
def test_other_errors_stay_stopped(settings, wire, status):
    service, env = setup_orders(settings, wire)
    wire["status"] = status
    report = comparison(service, env)
    assert report["status"] == "stopped" and not report.get("retryable_timeouts")
    assert report["request_evidence"][0]["failure"]["code"] == "response_failed"
    assert len(wire["requests"]) == 1


def test_cli_regrade_same_answers(settings, wire, monkeypatch):
    from typer.testing import CliRunner

    from faraday_compute.cli import app

    service, env = setup_orders(settings, wire)
    run = comparison(service, env)
    monkeypatch.setattr(
        "faraday_compute.environment_cli.service", lambda: EnvironmentService(settings)
    )
    args = ["env", "regrade", run["id"], "--grader", "label-v1"]
    preview = CliRunner().invoke(app, args)
    assert preview.exit_code == 0, preview.output
    card = json.loads(preview.stdout)
    assert card["graded"] == 5 and not card["history"]
    saved = CliRunner().invoke(app, [*args, "--approve-digest", card["approval_digest"]])
    assert saved.exit_code == 0 and len(json.loads(saved.stdout)["history"]) == 1
    assert len(wire["requests"]) == 5


@pytest.mark.parametrize("damage", ["missing", "unknown", "tampered", "moved", "duplicate"])
def test_retry_requires_matching_terminal_receipts(settings, wire, damage):
    from uuid import uuid4

    from test_environment_runs import finished

    from faraday_compute.environment_runs import ComparisonRuns
    from faraday_compute.store import Conflict

    service, env = setup_orders(settings, wire)
    wire["response_status"] = lambda _: 504 if len(wire["requests"]) == 2 else 200
    spec = EnvironmentBenchmark(
        models=["orders"], protocol="direct_answer", max_cases=3, repetitions=2
    )
    worker = ComparisonRuns(service)
    worker.start()
    run_id = str(uuid4())
    try:
        plan = service.plan(env, spec)
        worker.submit(env, spec, plan["approval_digest"], run_id, "reviewer")
        before = finished(service, run_id)
        preview = worker.resume_plan(env, spec, run_id, retry=True)
        assert preview["maximum_model_requests"] == 1
        with service.store.connection() as db:
            failed = before["request_ids"][1]
            if damage == "missing":
                db.execute("DELETE FROM inference_requests WHERE id=?", (failed,))
            elif damage == "unknown":
                db.execute(
                    """UPDATE inference_requests SET status='unknown',
                    body=jsonb_set(body::jsonb,'{status}','"unknown"')::text WHERE id=?""",
                    (failed,),
                )
            elif damage == "tampered":
                db.execute(
                    """UPDATE inference_requests SET
                    body=jsonb_set(body::jsonb,'{failure_code}','"response_failed"')::text
                    WHERE id=?""",
                    (failed,),
                )
            elif damage == "moved":
                db.execute(
                    """UPDATE environment_benchmarks SET body=jsonb_set(body::jsonb,
                    '{request_attempts,1,repetition}','9')::text WHERE id=?""",
                    (run_id,),
                )
            else:
                db.execute(
                    """UPDATE environment_benchmarks SET body=jsonb_set(body::jsonb,
                    '{request_attempts,1,id}',to_jsonb(?::text))::text WHERE id=?""",
                    (before["request_ids"][0], run_id),
                )
        with pytest.raises((Conflict, KeyError)):
            worker.resume_plan(env, spec, run_id, retry=True)
        with pytest.raises(Conflict):
            worker.submit(
                env,
                spec,
                preview["approval_digest"],
                run_id,
                "reviewer",
                resume_run_id=run_id,
                retry=True,
            )
        assert len(wire["requests"]) == 6
    finally:
        worker.close()
        service.inference.close()


def test_paired_regrade_uses_shared_trials_not_equal_counts(settings, wire):
    service, env = setup_orders(settings, wire, paired=True)
    try:
        run = service.run(
            env,
            EnvironmentBenchmark(
                models=["orders", "second"],
                protocol="direct_answer",
                split="dev",
                max_cases=5,
                max_requests=10,
            ),
        )
        entries = run["request_evidence"]
        first = next(e for e in entries if e["endpoint"] == "orders")
        second = next(
            e for e in entries if e["endpoint"] == "second" and e["task_id"] != first["task_id"]
        )
        missing = {first["task_id"], second["task_id"]}
        # Captures are delivered asynchronously. Expiring a queued trace would
        # update zero rows and silently compare a different set of trials.
        assert service.inference.traces.client.flush(5)
        with service.store.connection() as db:
            expired = db.execute(
                "UPDATE traces SET expires_at='2000-01-01' WHERE trace_id IN (?,?)",
                (first["id"], second["id"]),
            )
            assert expired.rowcount == 2
        with operator(settings) as api:
            path = f"/v1/environments/reports/{run['id']}/regrades"
            card = api.get(path + "?grader=label-v1").json()
            assert card["excluded"] == {"unavailable": 2}
            assert [r["graded"] for r in card["rows"]] == [4, 4]
            assert [r["graded"] for r in card["matched_rows"]] == [3, 3]
            for row in card["matched_rows"]:
                assert row["before"] == sum(
                    c["passed"]
                    for c in run["cases"]
                    if c["task_id"] not in missing and c["model"] == row["model"]
                )
            with service.store.connection() as db:
                expired = db.execute(
                    "UPDATE traces SET expires_at='2000-01-01' WHERE trace_id=?",
                    (next(e["id"] for e in entries if e["task_id"] not in missing),),
                )
                assert expired.rowcount == 1
            assert (
                api.post(
                    path,
                    json=dict(
                        approved=True, grader="label-v1", approval_digest=card["approval_digest"]
                    ),
                ).status_code
                == 409
            )
            assert len(wire["requests"]) == 10
    finally:
        service.inference.close()


def test_plan_distinguishes_capture_without_issuing_requests(settings, wire):
    service, env = setup_orders(settings, wire, capture=False, paired=True)
    with operator(settings) as api:
        path = f"/v1/environments/{env}/benchmark-plan"
        args = dict(
            models=["orders", "second"],
            protocol="direct_answer",
            split="dev",
            max_cases=5,
            max_requests=10,
        )
        plan = api.post(path, json=args).json()
        assert plan["regrade_capture"] == {"orders": "capture_off", "second": "output_requested"}
        assert plan["model_requests_made"] == 0
        assert plan["approval_digest"] == service.approval_digest(plan)
        assert not api.post(path, json=dict(args, split="test")).json()["regrade_capture"]
    assert not wire["requests"]
    service.inference.close()


def test_capture_status_never_promises_reuse():
    from faraday_compute.environment_regrade import regrade_capture

    plan = {
        "spec": {"split": "dev", "protocol": "direct_answer"},
        "capture_contracts": {
            "metadata": {"mode": "metadata", "fields": []},
            "input": {"mode": "content", "fields": ["input"]},
            "both": {"mode": "content", "fields": ["input", "output"]},
        },
    }
    assert regrade_capture(plan) == {
        "metadata": "metadata_only",
        "input": "output_excluded",
        "both": "output_requested",
    }
    for key in ("prompt_search", "evaluation_policy_id"):
        assert regrade_capture(dict(plan, spec=dict(plan["spec"], **{key: True}))) == {}
