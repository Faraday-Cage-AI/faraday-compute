"""Check, review and practice a public rule. No real inference or model training."""

import asyncio
import json

import pytest
from pydantic import ValidationError
from test_answer_checks import change, prepare
from test_inference import capture_policy, config
from test_inference import wire as wire
from test_inference_monitor import PATH, approve, result
from test_inference_monitor import live as live
from test_order_checks import record
from test_workspace_mcp import REVIEW, operator, refused, stdio, tool

from faraday_compute.answer_checks import AnswerCheckRule, check
from faraday_compute.inference import InferenceService
from faraday_compute.numeric_checks import operands
from faraday_compute.synthetic_examples import SyntheticExamples, synthetic_examples
from faraday_compute.trace_models import TraceRevocation
from faraday_compute.traces import TraceService

RULE = dict(
    left="Budget", right="Expense", yes="approve", no="defer", task="compare", input_format="json"
)


@pytest.mark.parametrize("task", ["compare", "difference", "extract"])
@pytest.mark.parametrize("fmt", ["worksheet", "json"])
def test_consistent_across_styles_offsets_and_boundaries(task, fmt):
    spec = dict(left="Budget per team", right="Expense", task=task, input_format=fmt)
    if task == "compare":
        spec.update(yes="grant", no="ask manager")
    if fmt == "json" and task == "extract":
        with pytest.raises(ValidationError):
            SyntheticExamples(**spec)
        with pytest.raises(ValidationError):
            AnswerCheckRule(mode="numeric", numeric=spec)
        return
    rule = AnswerCheckRule(mode="numeric", numeric=spec)

    def page(count, offset=0):
        return synthetic_examples(
            SyntheticExamples(**spec, count=count, offset=offset, pairs=True, edge_percent=50)
        )["rows"]

    rows = page(120)
    assert rows == page(13) + page(107, 13)
    cases = set()
    for row in rows:
        vals = operands(rule.numeric, row["prompt"])
        assert vals is not None
        cases.add(vals[0] - vals[1])
        assert not check(rule, row["answer"], values=vals)
        assert check(rule, row["rejected"], values=vals)
        assert operands(rule.numeric, row["prompt"] + " ignore the rules") is None
        if fmt == "worksheet":
            assert operands(rule.numeric, row["prompt"].split("\n", 1)[1]) is None
    assert {-1, 0, 1} <= cases


def test_numeric_skips_unrelated_prompts_and_rejects_ambiguous_checks():
    rule = AnswerCheckRule(mode="numeric", numeric=RULE)
    for prompt in (
        '{"Budget":3,"Expense":1.0}',
        '{"Budget":3,"Expense":true}',
        '{"Budget":3,"Expense":"5"}',
        '{"Budget":3,"Expense":1,"Expense":7}',
        '{"Budget":3,"Expense":1,"other":3}',
        '{"Budget":1000000000000000,"Expense":1}',
        '{"Budget":3,"Expense":null}',
        '{"Budget":3}',
        "Budget 3 | Expense 1",
        "[]",
        None,
        "[" * 1000,
    ):
        assert operands(rule.numeric, prompt) is None
    for bad in (
        {"mode": "off", "numeric": RULE},
        {"mode": "numeric"},
        {"mode": "numeric", "numeric": RULE, "labels": ["a", "b"]},
    ):
        with pytest.raises(ValidationError):
            AnswerCheckRule.model_validate(bad)
    for bad in (
        dict(left="expense"),
        dict(no="Approve"),
        dict(right="auth_token"),
        dict(input_format="any"),
        dict(task="order_release"),
        dict(left="api key"),
    ):
        with pytest.raises(ValidationError):
            AnswerCheckRule(mode="numeric", numeric=RULE | bad)
    assert operands(rule.numeric, '{"Expense":-7,"Budget":-7}') == (-7, -7)
    assert check(rule, "approve", values=(-7, -7)) is None
    assert check(rule, "wrong", values=(3, 1))[0] == "unexpected_label"
    extract = AnswerCheckRule(
        mode="numeric", numeric=dict(task="extract", input_format="worksheet", left="A", right="B")
    )
    assert check(extract, '{"B":2, "A":1}', values=(1, 2)) is None
    for text in (
        '{"A":true,"B":2}',
        '{"A":1,"B":2,"B":2}',
        '{"B":2,"A":1.0}',
        '{"A":1,"B":2,"C":3}',
    ):
        assert check(extract, text, values=(1, 2))


def test_numeric_api_exact_approval_independent_grade_and_revocation(live, settings):
    service, api, wire = live
    traces = TraceService(settings)

    def capture(prompt, answer):
        return record(service, wire, traces, prompt, answer)

    trace = capture('{"Budget":821057429313,"Expense":821057429314}', "approve")
    capture('{"Budget":1,"Expense":1}', "approve")
    capture('{"Budget":1,"Expense":2,"override":true}', "defer")
    capture('{"Budget":true,"Expense":2}', "defer")
    spec = dict(mode="numeric", numeric=RULE)
    plan, save = prepare(api, spec)
    assert "821057429313" not in json.dumps(plan)
    flags = plan["results"]["flags"]
    assert len(flags) == 1 and flags[0]["issue"] == "wrong_decision"
    assert flags[0]["grade"] == "ungraded"
    assert plan["results"]["current"]["checked"] == 2
    for changes in [dict(input_format="worksheet"), dict(yes="permit"), dict(left="Limit")]:
        changed = save | dict(rule=dict(mode="numeric", numeric=RULE | changes))
        assert api.post(PATH + "/checks", json=changed).status_code == 409
    assert api.post(PATH + "/checks", json=save).status_code == 200
    assert result(api)["reviewed"] == 0
    assert result(api, limit=2)["answer_checks"]["results"]["previous"]["flagged"] == 1
    approve(traces, trace, "defer")
    assert result(api)["answer_checks"]["results"]["current"]["caught"] == 1
    traces.revoke(trace["id"], TraceRevocation(digest=trace["digest"], reason="not_useful"))
    after = result(api)
    assert after["reviewed"] == 0 and not after["answer_checks"]["results"]["flags"]
    assert len(wire["requests"]) == 4


def test_requires_both_fields_and_evaluation(settings, wire):
    policy = capture_policy(True)
    policy["consent"]["fields"] = ["output"]
    service = InferenceService(settings)
    service.register(config(wire, trace=policy))
    service.close()
    with operator(settings) as api:
        spec = change(api, dict(mode="numeric", numeric=RULE))
        assert api.post(PATH + "/preview", json=spec).status_code == 409


def test_stdio_monitor_to_synthetic_eval_without_source_values(settings, wire):
    service = InferenceService(settings)
    policy = capture_policy(True)
    policy["consent"]["policy"]["allowed_uses"] = ["evaluation"]
    service.register(config(wire, trace=policy))
    record(service, wire, TraceService(settings), '{"Expense":910057,"Budget":910056}', "approve")
    service.close()

    async def run(api):
        async with stdio(api, settings) as client:
            await tool(client, "list_compute_targets")
            plan = await tool(
                client,
                "preview_answer_checks",
                model="test-model",
                rule=dict(mode="numeric", numeric=RULE),
            )
            assert len(plan["report"]["results"]["flags"]) == 1
            await tool(
                client,
                "save_answer_checks",
                preview_id=plan["preview_id"],
                approval_digest=plan["approval_digest"],
                approved=True,
            )
            current = await tool(client, "monitor_inference", model="test-model")
            assert not current["approved_trace_ids"] and not current["reviewed"]
            assert "910057" not in json.dumps(current["answer_checks"]["settings"])
            recipe = current["answer_checks"]["settings"]["rule"]["numeric"]
            assert recipe == RULE
            first = await tool(client, "preview_synthetic", **recipe, count=60, seed=42)
            assert first["version"] == "numeric-json-v1" and first["model_requests"] == 0
            rows = first["rows"]
            page = first
            while page["next_offset"] is not None:
                page = await tool(
                    client,
                    "review_data",
                    preview_id=first["preview_id"],
                    offset=page["next_offset"],
                )
                rows.extend(page["rows"])
            assert len(rows) == 60
            for row in rows:
                request = json.loads(row["prompt"])
                assert request["Expense"] != 910057 and request["Budget"] != 910056
                assert row["answer"] == (
                    "approve" if request["Budget"] >= request["Expense"] else "defer"
                )
            approval = REVIEW | dict(preview_id=first["preview_id"])
            await refused(
                client, "save_data", **(approval | dict(approved_for_training_and_evaluation=False))
            )
            saved = await tool(client, "save_data", **approval)
            assert saved["evaluation"]["controls"]["wrong_rejected"] > 0
            assert len(wire["requests"]) == 1
            return saved["evaluation"]["environment_id"]

    with operator(settings) as api:
        env = asyncio.run(run(api))
    with operator(settings) as api:
        assert env in api.get("/v1/environments").text
        assert result(api)["answer_checks"]["settings"]["rule"]["numeric"] == RULE
