"""Deterministic answer checks through the real operator, trace store and stdio server."""

import asyncio
import json

import pytest
from pydantic import ValidationError
from test_inference import capture_policy, config, request
from test_inference import wire as wire
from test_inference_credentials import headers, issue
from test_inference_monitor import PATH, approve, result
from test_inference_monitor import live as live
from test_workspace_mcp import operator, refused, stdio, tool

from faraday_compute.answer_checks import AnswerCheckRule, check
from faraday_compute.inference import InferenceService
from faraday_compute.trace_models import TraceRevocation
from faraday_compute.traces import TraceService

RULE = {"mode": "json", "fields": {"units": "count"}}


def change(api, rule):
    m = result(api)
    return {
        "endpoint_digest": m["endpoint_digest"],
        "revision": m["answer_checks"]["settings"]["revision"],
        "rule": rule,
    }


def prepare(api, rule, limit=100):
    spec = change(api, rule)
    preview = api.post(PATH + "/preview", params={"limit": limit}, json=spec)
    assert preview.status_code == 200, preview.text
    data = preview.json()
    assert data["model_requests"] == 0
    return data["report"], dict(**spec, approved=True, approval_digest=data["approval_digest"])


@pytest.mark.parametrize(
    ("answer", "error"),
    [
        ('{"units":0}', None),
        ('{"units":false}', "wrong_type"),
        ('{"units":-1}', "wrong_type"),
        ('{"units":3.0}', "wrong_type"),
        ('{"units":1,"units":2}', "invalid_json"),
        ('{"units":1,"price":1e999}', "invalid_json"),
        ('{"units":NaN}', "invalid_json"),
        ("[]", "not_object"),
        ("{}", "missing_field"),
        ("{" * 2000, "invalid_json"),
        ('Here is {"units":2}', "invalid_json"),
    ],
)
def test_strict_json(answer, error):
    failure = check(AnswerCheckRule(**RULE), answer)
    assert (failure[0] if failure else None) == error


@pytest.mark.parametrize(
    "spec",
    [
        {"mode": "labels", "labels": ["ship", "ship"]},
        {"mode": "labels", "labels": ["one"]},
        {"mode": "json", "fields": {"api_key": "text"}},
        {"mode": "json", "fields": {"x.y": "text"}},
        {"mode": "labels", "labels": ["x", "person@example.com"]},
        {"mode": "off", "labels": ["x", "y"]},
        {"mode": "json", "fields": {f"f{i}": "integer" for i in range(17)}},
    ],
)
def test_reject_private_or_incompatible_config(spec):
    with pytest.raises(ValidationError):
        AnswerCheckRule(**spec)


def reply(service, wire, n, answer):
    wire["payload"] = {"choices": [{"message": {"content": answer}, "finish_reason": "stop"}]}
    service.complete(request(messages=[{"role": "user", "content": f"private-canary-{n}"}]))
    assert service.traces.client.flush()


def test_real_windows_independent_grades_and_consent(live, settings):
    service, api, wire = live
    traces = TraceService(settings)
    for index, answer in enumerate(
        [
            '{"units":2}',
            '{"units":3}',
            "private-canary-response",
            '{"units":"4"}',
            '{"units":5}',
            '{"units":6}',
            "[]",
        ]
    ):
        reply(service, wire, index, answer)
        r = traces.list()["items"][0]
        if index == 6:
            pending = r
        else:
            approve(traces, r, answer if index in (0, 1, 3, 5) else '{"units":19}')
    preview, save = prepare(api, RULE, 5)
    counts = preview["results"]["current"]
    assert counts == dict(
        requests=5, checked=5, flagged=3, caught=1, missed=1, false_alarms=1, correct_passes=1
    )
    prior = preview["results"]["previous"]
    assert prior["requests"] == prior["checked"] == prior["correct_passes"] == 2
    assert "canary" not in json.dumps(preview)
    assert result(api)["answer_checks"]["settings"]["rule"]["mode"] == "off"
    assert api.post(PATH + "/checks", json=save).json()["revision"] == 1
    actual = result(api, limit=5)
    assert actual["requests"] == actual["completed"] == 5
    assert actual["reviewed"] == 4 and actual["correct"] == 2 and actual["flagged"] == 2
    assert actual["answer_checks"]["results"] == preview["results"]
    flags = actual["answer_checks"]["results"]["flags"]
    assert [x["grade"] for x in flags] == ["ungraded", "correct", "incorrect"]
    assert flags[0]["trace_id"] == pending["id"] and flags[0]["reviewable"]
    assert len(actual["approved_trace_ids"]["exact_match"]) == 4
    traces.revoke(pending["id"], TraceRevocation(digest=pending["digest"], reason="not_useful"))
    state = result(api, limit=5)["answer_checks"]["results"]
    assert state["current"]["checked"] == 4 and pending["id"] not in json.dumps(state)
    with service.store.connection() as db:
        db.execute("UPDATE traces SET expires_at='2000-01-01'")
        record = db.execute("SELECT body FROM inference_answer_checks").fetchone()["body"]
        assert "canary" not in record and pending["id"] not in record
    cleared = result(api, limit=5)["answer_checks"]["results"]
    assert not cleared["current"]["checked"] and not cleared["previous"]["checked"]
    assert not cleared["flags"] and len(wire["requests"]) == 7


def test_reference_window_never_changes_the_price_or_grade(live, settings):
    service, api, wire = live
    traces = TraceService(settings)
    for index in range(4):
        service.complete(request(messages=[{"role": "user", "content": f"order-{index}"}]))
        assert service.traces.client.flush()
        record = traces.list()["items"][0]
        approve(traces, record, "private-answer-canary")
    before = result(api, limit=2)
    assert before["token_usd_per_1000_correct"] > 0
    _, save = prepare(api, RULE, 2)
    assert api.post(PATH + "/checks", json=save).status_code == 200
    after = result(api, limit=2)
    assert after.pop("answer_checks")["results"]["previous"]["checked"] == 2
    before.pop("answer_checks")
    assert before == after


def test_approval_scope_tamper_stale_version_and_disable(live):
    service, api, wire = live
    service.register(config(wire, name="another", trace=capture_policy(True)))
    _, spec = prepare(api, RULE)
    for override in ({"approved": False}, {"rule": {"mode": "off"}}, {"approval_digest": "c" * 64}):
        assert api.post(PATH + "/checks", json=spec | override).status_code == 409
    assert api.post(PATH.replace("test-model", "another") + "/checks", json=spec).status_code == 409
    assert api.post(PATH + "/checks", json=spec, headers=headers(issue(live))).status_code == 403
    assert api.post(PATH + "/checks", json=spec).status_code == 200
    assert api.post(PATH + "/checks", json=spec).status_code == 409
    _, disable = prepare(api, {"mode": "off"})
    assert api.post(PATH + "/checks", json=disable).json()["rule"]["mode"] == "off"
    assert api.post(PATH + "/checks", json=spec).status_code == 409
    with service.store.connection() as db:
        db.execute("UPDATE inference_answer_checks SET body='{}'")
    assert api.get(PATH).status_code == 409
    assert not wire["requests"]


@pytest.mark.parametrize("kind", ["capture_off", "output_denied", "evaluation_denied"])
def test_no_permission_for_check(settings, wire, kind):
    policy = None if kind == "capture_off" else capture_policy(kind != "output_denied")
    if kind == "evaluation_denied":
        policy["consent"]["policy"]["allowed_uses"] = ["training"]
    service = InferenceService(settings)
    service.register(config(wire, trace=policy))
    service.close()
    with operator(settings) as api:
        assert result(api)["answer_checks"]["scope"] == kind
        assert api.post(PATH + "/preview", json=change(api, RULE)).status_code == 409


def test_synthetic_example_and_real_check_preview_through_stdio(settings, wire):
    async def exercise():
        async with stdio(api, settings) as client:
            example = await tool(client, "try_answer_checks")
            assert example["synthetic"] and not example["model_requests"]
            assert example["results"]["caught"] == 4 and example["results"]["missed"] == 1
            guide = await tool(client, "next_step", goal="monitor")
            assert guide["calls"][0]["tool"] == "try_answer_checks"
            service = InferenceService(settings)
            service.register(config(wire, trace=capture_policy(True)))
            reply(service, wire, 0, "ship")
            reply(service, wire, 1, "private-canary")
            service.close()
            guide = await tool(client, "next_step", goal="monitor")
            assert guide["calls"][0]["tool"] == "monitor_inference"
            rule = {"mode": "labels", "labels": ["ship", "hold"]}
            plan = await tool(client, "preview_answer_checks", model="test-model", rule=rule)
            assert plan["report"]["results"]["current"]["flagged"] == 1
            assert "private-canary" not in json.dumps(plan)
            save = {
                "preview_id": plan["preview_id"],
                "approval_digest": plan["approval_digest"],
                "approved": True,
            }
            await refused(client, "save_answer_checks", **(save | {"approved": False}))
            await refused(client, "save_answer_checks", **(save | {"approval_digest": "b" * 64}))
            assert not result(api)["answer_checks"]["settings"]["revision"]
            applied = await tool(client, "save_answer_checks", **save)
            assert applied["settings"]["revision"] == 1
            await refused(client, "save_answer_checks", **save)
            state = await tool(client, "monitor_inference", model="test-model")
            assert state["answer_checks"]["results"]["current"]["flagged"] == 1
            assert state["reviewed"] == 0 and not state["approved_trace_ids"]
            assert len(wire["requests"]) == 2

    with operator(settings) as api:
        asyncio.run(exercise())


def test_only_graded_mistakes_are_grouped_without_text(live, settings):
    from faraday_compute.trace_models import TraceReview

    service, api, wire = live
    traces = TraceService(settings)
    for i, output in enumerate(
        ["null", '{"stock":2}', '{"stock":0}', "not-json", '{"stock":1}', "unreviewed"]
    ):
        reply(service, wire, i, output)
        if i == 5:
            continue
        row = traces.list()["items"][0]
        if i == 2:
            latest = row["id"]
        traces.review(
            row["id"],
            TraceReview(
                digest=row["digest"],
                decision="approve",
                metric="json_match",
                expected='{"stock":1}',
                group=row["trace_id"],
                review_ref="synthetic-test",
            ),
        )
    report = result(api)
    assert report["reviewed"] == 5 and report["correct"] == 1
    assert report["corrections"][0] == dict(reason="wrong_number", count=2, trace_id=latest)
    assert {x["reason"] for x in report["corrections"]} == {
        "invalid_json",
        "missing_answer",
        "wrong_number",
    }
    assert "stock" not in json.dumps(report)
    assert result(api, limit=2)["corrections"] == []


@pytest.mark.parametrize(
    ("answer", "expected", "category"),
    [
        ('{"count":"1"}', '{"count":1}', "wrong_type"),
        ("true", "1", "wrong_type"),
        ("{}", '{"a":1}', "missing_field"),
        ('{"a":1}', "{}", "extra_field"),
        ('{"name":"a"}', '{"name":"b"}', "wrong_value"),
        ("1", "2", "wrong_number"),
    ],
)
def test_first_difference(answer, expected, category):
    from faraday_compute.inference_monitor import correction_reason

    assert correction_reason(answer, expected, "json_match") == category
