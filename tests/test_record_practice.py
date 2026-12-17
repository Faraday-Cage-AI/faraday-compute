"""Synthetic task suggestions never copy a trace into the data generator."""

import asyncio
import json
from random import Random

import pytest
from test_inference import request
from test_inference import wire as wire
from test_inference_monitor import live as live
from test_inference_monitor import result
from test_workspace_mcp import REVIEW, operator, refused, stdio, tool

from faraday_compute.record_practice import (
    RecordPractice,
    practice_case,
    practice_examples,
    suggest,
)
from faraday_compute.trace_models import TraceReview, TraceRevocation
from faraday_compute.traces import TraceService


@pytest.mark.parametrize("task", ["shipment", "repair", "inspection", "parts"])
def test_recomputed_practice_and_pages(task):
    seed = 107
    spec = RecordPractice(task=task, seed=seed)
    data = practice_examples(spec)
    assert data["model_requests"] == 0 and data["evidence_kind"] == "synthetic"
    assert data["rows"] == (
        practice_examples(RecordPractice(task=task, seed=seed, count=17))["rows"]
        + practice_examples(RecordPractice(task=task, seed=seed, offset=17, count=43))["rows"]
    )
    assert len({r["group"] for r in data["rows"]}) == 60
    assert len({json.loads(r["answer"])["id"] for r in data["rows"]}) == 60
    assert set(data["labels"]) == {"yes", "no"}
    for i, anchor in enumerate(Random(seed).sample(range(100, 10100), 1000)[:60]):
        row = data["rows"][i]
        assert suggest(row["prompt"], row["answer"]) == task
        _, _, operands = practice_case(task, seed, i, anchor)
        a, b, *extra = operands
        expected = a - b
        if task == "shipment":
            expected = a - b * extra[0]
        if task == "parts":
            expected = max(expected - extra[0], 0)
        obj = json.loads(row["answer"])
        assert obj["units"] == expected
        assert (obj["yes_no"] == "yes") == (expected > (extra[0] if task == "inspection" else 0))


def test_suggestions_need_a_unique_reviewed_mistake(live, settings):
    service, api, wire = live
    traces = TraceService(settings)
    prompt = "Count repairs.\n---\nXY-651482\n110 assigned, 93 completed"
    answer = '{"id":"XY-651482","units":17,"yes_no":"yes"}'
    assert not suggest(prompt.replace("repairs", "repairs and shipments to ship"), answer)
    assert not suggest(prompt, answer.replace("XY", "YY"))
    for i in range(2):
        service.complete(request(messages=[{"role": "user", "content": prompt}]))
        assert service.traces.client.flush()
        row = traces.list()["items"][0]
        if not i:
            assert not result(api)["practice_tasks"]
        traces.review(
            row["id"],
            TraceReview(
                digest=row["digest"],
                decision="approve",
                expected=answer,
                group=row["trace_id"],
                review_ref="practice-review",
                metric="json_match",
            ),
        )
        report = result(api)
        assert report["practice_tasks"] == ({} if i else {"repair": 1})
        assert "XY-651482" not in json.dumps(report)
        if not i:
            first = row
    traces.revoke(first["id"], TraceRevocation(digest=first["digest"], reason="not_useful"))
    assert result(api)["practice_tasks"] == {"repair": 1}
    traces.revoke(row["id"], TraceRevocation(digest=row["digest"], reason="not_useful"))
    assert not result(api)["practice_tasks"]


def test_practice_to_reviewed_evals_over_stdio(settings):
    async def exercise():
        async with stdio(api, settings, workspace) as client:
            spec = dict(task="shipment", seed=1925, count=20)
            for bad in [
                dict(source="canary"),
                dict(count=2),
                dict(task="arbitrary"),
                dict(offset=991),
            ]:
                await refused(client, "preview_record_practice", **(spec | bad))
            p = await tool(client, "preview_record_practice", **spec)
            assert p["groups"] == 20 and p["model_requests"] == 0
            assert len(p["rows"]) == 10
            rest = await tool(client, "review_data", preview_id=p["preview_id"], offset=10)
            assert len(rest["rows"]) == 10 and rest["next_offset"] is None
            assert not (await tool(client, "workspace"))["items"]
            saved = await tool(client, "save_data", **REVIEW, preview_id=p["preview_id"])
            assert saved["workspace_id"] == workspace
            assert saved["evaluation"]["controls"]["wrong_rejected"] > 0
            assert saved["dataset"]["metric"] == "json_match"
            await refused(client, "save_data", **REVIEW, preview_id=p["preview_id"])
            assert not api.get("/v1/data/workspace").json()["artifacts"]
            assert not api.get(f"/w/{workspace}/v1/inference/requests").json()

    with operator(settings) as api:
        workspace = api.post("/v1/workspaces", json={"name": "Practice lab"}).json()["id"]
        asyncio.run(exercise())


def test_portable_reader_preserves_old_weights_and_groups_terms_by_field(tmp_path):
    from faraday_compute.efficiency import phrases, record_cpu
    from faraday_compute.efficiency.records import Record

    prompt = "Intake AB-23451\nAssigned 30; 20 passed | reopened 2 [4 retired]."
    r = Record.parse(prompt)
    old = record_cpu.features(r)
    contextual = record_cpu.features(r, field_context=True)
    (_, heading), groups = phrases.groups(r)
    assert contextual[0] == old[0] + ["head:" + w for w in heading]
    for i, (words, _) in enumerate(groups, 1):
        assert contextual[i] == old[i] + ["field:" + w for w in words]
    # Old readers have no feature version and use only the original terms.
    weights = {"field:assigned": [0, 20, 0, 0], "field:passed": [20, 0, 0, 0]}
    assert record_cpu.predict(prompt, weights) == r.execute("repair", (0, 1))
    assert record_cpu.predict(prompt, {**weights, "format": "field-context-v1"}) is None
    samples = []
    for i, anchor in enumerate(Random(351).sample(range(100, 10100), 40)):
        q, slots, _ = practice_case("repair", 351, i, anchor)
        samples.append((Record.parse(q), "repair", slots))
    result = record_cpu.control(tmp_path, samples, [prompt])
    live = json.loads((tmp_path / "reader.json").read_bytes())
    assert live["format"] == "field-context-v1"
    assert record_cpu.predict(prompt, live) == result["predictions"][0]
