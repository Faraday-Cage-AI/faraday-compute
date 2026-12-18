"""Workload monitoring touches a real database and loopback fixtures only."""

import asyncio
import json
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient
from test_inference import capture_policy, config, request
from test_inference import wire as wire
from test_inference_credentials import headers, issue
from test_workspace_mcp import operator, refused, stdio, tool

from faraday_compute.api import create_app
from faraday_compute.inference import InferenceService
from faraday_compute.inference_coalescing import WarmBatches
from faraday_compute.inference_models import InferenceError
from faraday_compute.store import now
from faraday_compute.trace_models import TraceOutcome, TraceReview, TraceRevocation
from faraday_compute.traces import TraceService

PATH = "/v1/inference/endpoints/test-model/monitor"


@pytest.fixture
def live(settings, wire):
    policy = capture_policy(True)
    policy["project"] = policy["consent"]["policy"]["project"] = "fixture"
    policy["consent"]["fields"].append("outcomes")
    service = InferenceService(settings)
    service.register(config(wire, trace=policy, limits={"max_requests": 100, "max_concurrency": 8}))
    with TestClient(
        create_app(settings), headers={"Authorization": "Bearer " + settings.token}
    ) as api:
        yield service, api, wire
    service.close()


def result(api, **query):
    response = api.get(PATH, params=query)
    assert response.status_code == 200, response.text
    assert "canary" not in response.text and "private-" not in response.text
    return response.json()


def approve(traces, r, answer):
    traces.review(
        r["id"],
        TraceReview(
            digest=r["digest"],
            decision="approve",
            expected=answer,
            group=r["trace_id"],
            review_ref="expert-canary",
        ),
    )


def test_reviews_cost_and_expiry(live, settings):
    service, api, wire = live
    assert result(api)["requests"] == 0
    traces = TraceService(settings)
    for n in range(2):
        service.complete(request(messages=[{"role": "user", "content": f"private-case-{n}"}]))
    assert service.traces.client.flush()
    records = traces.list()["items"]
    assert result(api)["next_review"] in {r["id"] for r in records}
    for r, answer in zip(records, ("private-answer-canary", "corrected-canary"), strict=True):
        approve(traces, r, answer)
    m = result(api)
    assert m["next_review"] is None
    assert m["reviewed"] == m["completed"] == m["trace_coverage"] == 2
    assert m["correct"] == 1 and m["attention"][0]["reasons"] == ["correction"]
    assert m["token_usd_per_1000_correct"] == pytest.approx(0.04)
    assert set(m["approved_trace_ids"]["exact_match"]) == {r["id"] for r in records}
    assert m["p50_ms"] <= m["p95_ms"] and not m["adaptive_supported"]
    assert result(api, limit=1)["requests"] == 1
    traces.revoke(
        records[1]["id"], TraceRevocation(digest=records[1]["digest"], reason="not_useful")
    )
    m = result(api)
    assert m["reviewed"] == 1 and not m["attention"]
    assert m["token_usd_per_1000_correct"] is None
    with service.store.connection() as db:
        db.execute("UPDATE traces SET expires_at='2000-01-01'")
    m = result(api)
    assert not m["reviewed"] and not m["approved_trace_ids"]
    assert len(wire["requests"]) == 2


def test_current_outcomes_and_late_corrections(live, settings):
    service, api, _ = live
    service.complete(request())
    assert service.traces.client.flush()
    traces = TraceService(settings)
    r = traces.list()["items"][0]
    approve(traces, r, "private-answer-canary")
    bad = TraceOutcome(
        outcome_id=uuid4(),
        project=r["project"],
        trace_id=r["trace_id"],
        signal="returns",
        value="failure",
        basis="human_feedback",
        observed_at=now(),
        evidence_ref="private-source",
        note="private-canary",
    )
    traces.outcomes.record(bad)
    m = result(api)
    assert m["reported_failures"] == 1 and not m["reviewed"] and not m["approved_trace_ids"]
    assert m["attention"][0]["reasons"] == ["reported_failure", "new_evidence"]
    traces.outcomes.record(
        bad.model_copy(update=dict(outcome_id=uuid4(), value="success", supersedes=bad.outcome_id))
    )
    m = result(api)
    assert not m["reported_failures"] and m["attention"][0]["reasons"] == ["new_evidence"]


def test_scope_errors_and_bounds(live):
    service, api, wire = live
    assert api.get(PATH, headers=headers(issue(live))).status_code == 403
    for query in ("limit=257", "target_ms=0", "limit=-1"):
        assert api.get(PATH + "?" + query).status_code == 422
    service.register(config(wire, name="second-model"))
    service.complete(request(model="second-model"))
    wire["status"] = 503
    with pytest.raises(InferenceError):
        service.complete(request())
    m = result(api)
    assert m["requests"] == m["failed"] == 1 and not m["reviewed"]
    assert m["attention"][0]["reasons"] == ["delivery_error"]
    assert m["token_usd_per_1000_correct"] is None


def test_auto_is_bounded_and_scoped():
    b = WarmBatches()
    assert b.window_ms("app1", 0) == 2
    assert b.window_ms("app2", 0.004) == 2
    assert b.window_ms("app1", 0.008) == 24
    assert b.window_ms("app1", 0.1) == 2
    for i in range(1000):
        assert b.window_ms(i, 0.11) == 2
    assert len(b.arrivals) == 128


def test_header_validation_and_non_managed_compatibility(live):
    _, api, wire = live
    for option, code in [
        ("-1", 422),
        ("26", 422),
        ("unknown", 422),
        ("0", 200),
        ("25", 200),
        ("auto", 200),
    ]:
        r = api.post(
            "/v1/chat/completions",
            json=request().model_dump(mode="json"),
            headers={"X-Faraday-Batch-Window-Ms": option, "X-Faraday-Queue-Seconds": "1"},
        )
        assert r.status_code == code, r.text
    m = result(api)
    assert m["requests"] == len(wire["requests"]) == 3 and not m["grouped"]


def test_monitor_through_stdio(settings, wire):
    service = InferenceService(settings)
    service.register(config(wire, trace=capture_policy(True), limits={"max_requests": 40}))
    traces = TraceService(settings)
    for index in range(32):
        service.complete(request(messages=[{"role": "user", "content": f"private-order-{index}"}]))
    assert service.traces.client.flush()
    service.close()
    for index, r in enumerate(traces.list()["items"]):
        approve(traces, r, "corrected-canary" if index % 3 == 0 else "private-answer-canary")

    async def exercise():
        async with stdio(api, settings) as client:
            state = await tool(client, "monitor_inference", model="test-model", target_ms=600000)
            assert state["requests"] == state["completed"] == 32 and state["target_ms"] == 600000
            assert state["correct"] == 21 and state["reviewed"] == 32 and state["flagged"] == 11
            assert len(state["approved_trace_ids"]["exact_match"]) == 32
            plan = await tool(
                client,
                "preview_trace_environment",
                name="parts-review",
                trace_ids=state["approved_trace_ids"]["exact_match"],
            )
            assert plan["model_requests"] == 0 and plan["task_count"] == 32
            assert "canary" not in json.dumps(plan)
            assert "canary" not in json.dumps(state)
            await refused(client, "monitor_inference", model="../escape")
            await refused(client, "monitor_inference", model="test-model", limit=0)

    with operator(settings) as api:
        asyncio.run(exercise())
    assert len(wire["requests"]) == 32


def test_duplicate_inputs_are_excluded_from_training(live, settings):
    service, api, _ = live
    traces = TraceService(settings)
    for _ in range(2):
        service.complete(request())
    assert service.traces.client.flush()
    for index, r in enumerate(traces.list()["items"]):
        approve(traces, r, f"answer-{index}")
    state = result(api)
    assert state["reviewed"] == state["duplicate_reviews"] == 2
    assert not state["approved_trace_ids"] and state["token_usd_per_1000_correct"] is None


@pytest.mark.parametrize(("rights", "graded"), [("training", 0), ("evaluation", 1)])
def test_only_consented_uses(settings, wire, rights, graded):
    policy = capture_policy(True)
    policy["consent"]["policy"]["allowed_uses"] = [rights]
    service = InferenceService(settings)
    service.register(config(wire, trace=policy))
    service.complete(request())
    assert service.traces.client.flush()
    service.close()
    traces = TraceService(settings)
    approve(traces, traces.list()["items"][0], "private-answer-canary")
    with TestClient(
        create_app(settings), headers={"Authorization": "Bearer " + settings.token}
    ) as client:
        state = result(client)
    assert state["reviewed"] == state["correct"] == graded
    assert not state["approved_trace_ids"]


def test_each_answer_metric_can_be_previewed_separately(live, settings):
    service, api, _ = live
    traces = TraceService(settings)
    for n in range(2):
        service.complete(request(messages=[{"role": "user", "content": f"private-case-{n}"}]))
    assert service.traces.client.flush()
    first, second = traces.list()["items"]
    approve(traces, first, "private-answer-canary")
    traces.review(
        second["id"],
        TraceReview(
            digest=second["digest"],
            decision="approve",
            metric="json_match",
            expected='{"count":3}',
            group="order-two",
            review_ref="expert-canary",
        ),
    )
    m = result(api)
    assert m["approved_trace_ids"] == {"exact_match": [first["id"]], "json_match": [second["id"]]}
    for ids in m["approved_trace_ids"].values():
        preview = api.post(
            "/v1/traces/environment-plan", json={"name": "orders-review", "trace_ids": ids}
        )
        assert preview.status_code == 200 and preview.json()["task_count"] == 1
