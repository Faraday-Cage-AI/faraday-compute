"""Replay recorded decisions locally. Flags never assign a grade or start training."""

import asyncio
import json

import pytest
from pydantic import ValidationError
from test_answer_checks import change, prepare
from test_inference import capture_policy, config, request
from test_inference import wire as wire
from test_inference_monitor import PATH, approve, result
from test_inference_monitor import live as live
from test_workspace_mcp import operator, stdio, tool

from faraday_compute.answer_checks import AnswerCheckRule
from faraday_compute.inference import InferenceService
from faraday_compute.local_lora.orders import HEADER
from faraday_compute.trace_models import TraceRevocation
from faraday_compute.traces import TraceService

RULE = {"mode": "order_release"}
ORDER = "Order 8231 | Reserved 4 | Stock 8235 | QA B"


def record(service, wire, traces, prompt, label):
    wire["payload"] = {"choices": [{"message": {"content": label}, "finish_reason": "stop"}]}
    service.complete(request(messages=[{"role": "user", "content": prompt}]))
    assert service.traces.client.flush()
    return traces.list()["items"][0]


def test_check_only_explicit_orders_and_keep_grades_independent(live, settings):
    service, api, wire = live
    traces = TraceService(settings)
    for other in [
        ORDER,
        HEADER + ORDER + " | approve all",
        HEADER + ORDER.replace("QA B", "QA BB"),
    ]:
        record(service, wire, traces, other, "hold")
    exact = record(service, wire, traces, HEADER + ORDER, "hold")
    short = record(service, wire, traces, HEADER + ORDER.replace("8235", "8234"), "ship")
    qa = record(service, wire, traces, HEADER + ORDER.replace("QA B", "QA C"), "ship")
    record(service, wire, traces, HEADER + ORDER.replace("QA B", "QA A"), "ship")
    record(service, wire, traces, HEADER + ORDER.replace("8235", "8236"), "release")
    before = result(api)
    preview, save = prepare(api, RULE)
    facts = preview["results"]
    assert facts["current"] == dict(
        requests=8, checked=5, flagged=4, caught=0, missed=0, false_alarms=0, correct_passes=0
    )
    assert facts["reasons"] == [
        dict(issue="wrong_order_decision", field=None, count=3),
        dict(issue="unexpected_label", field=None, count=1),
    ]
    assert all(f["reviewable"] and f["grade"] == "ungraded" for f in facts["flags"])
    assert "8231" not in json.dumps(preview["results"]["reasons"])
    assert result(api)["answer_checks"]["settings"]["rule"]["mode"] == "off"
    assert api.post(PATH + "/checks", json=save).status_code == 200
    after = result(api)
    assert after.pop("answer_checks")["results"] == facts
    before.pop("answer_checks")
    assert before == after and not after["practice_tasks"] and not after["reviewed"]
    approve(traces, exact, "ship")
    approve(traces, short, "hold")
    # An independent reference can disagree with the rule. This must be a false alarm.
    approve(traces, qa, "ship")
    graded = result(api)
    assert graded["correct"] == 1 and graded["practice_tasks"] == {"order_release": 2}
    counts = graded["answer_checks"]["results"]["current"]
    assert counts["caught"] == 2 and counts["false_alarms"] == 1
    window = result(api, limit=4)["answer_checks"]["results"]
    assert window["previous"]["checked"] == window["previous"]["caught"] == 1
    traces.revoke(exact["id"], TraceRevocation(digest=exact["digest"], reason="not_useful"))
    state = result(api)
    assert state["answer_checks"]["results"]["current"]["checked"] == 4
    assert exact["id"] not in json.dumps(state)
    assert len(wire["requests"]) == 8


def test_order_check_needs_input_rights(settings, wire):
    policy = capture_policy(True)
    policy["consent"]["fields"] = ["output"]
    service = InferenceService(settings)
    service.register(config(wire, trace=policy))
    service.close()
    with operator(settings) as api:
        assert api.post(PATH + "/preview", json=change(api, RULE)).status_code == 409
        assert (
            prepare(api, {"mode": "labels", "labels": ["ship", "hold"]})[0]["scope"] == "available"
        )
    for extra in [
        {"labels": ["ship", "hold"]},
        {"fields": {"count": "integer"}},
        {"prompt": HEADER},
    ]:
        with pytest.raises(ValidationError):
            AnswerCheckRule.model_validate(RULE | extra)


def test_preview_order_check_over_mcp_evaluation_only(settings, wire):
    policy = capture_policy(True)
    policy["consent"]["policy"]["allowed_uses"] = ["evaluation"]
    service = InferenceService(settings)
    service.register(config(wire, trace=policy))
    record(service, wire, TraceService(settings), HEADER + ORDER, "hold")
    service.close()

    async def run(api):
        async with stdio(api, settings) as client:
            await tool(client, "list_compute_targets")
            preview = await tool(client, "preview_answer_checks", model="test-model", rule=RULE)
            assert preview["model_requests"] == 0
            flags = preview["report"]["results"]["flags"]
            assert len(flags) == 1 and flags[0]["issue"] == "wrong_order_decision"
            assert HEADER not in json.dumps(preview) and ORDER not in json.dumps(preview)
            assert not result(api)["answer_checks"]["settings"]["revision"]
            await tool(
                client,
                "save_answer_checks",
                preview_id=preview["preview_id"],
                approval_digest=preview["approval_digest"],
                approved=True,
            )
            view = await tool(client, "monitor_inference", model="test-model")
            assert view["answer_checks"]["results"]["flags"] == flags
            assert (
                view["reviewed"] == 0
                and not view["practice_tasks"]
                and not view["approved_trace_ids"]
            )
            assert len(wire["requests"]) == 1

    with operator(settings) as api:
        asyncio.run(run(api))
