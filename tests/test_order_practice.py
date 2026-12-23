"""From a permitted correction to fresh grouped orders, over HTTP and real stdio."""

import asyncio
import json
import re
from collections import defaultdict
from itertools import product
from string import ascii_uppercase

import pytest
from test_inference import capture_policy, config, request
from test_inference import wire as wire
from test_inference_monitor import approve, result
from test_inference_monitor import live as live
from test_synthetic_suites import client, suite
from test_workspace_mcp import REVIEW, operator, refused, stdio, tool

from faraday_compute.cpu_trial import _fit_labels, wording_pattern
from faraday_compute.environment_data import EnvironmentStore
from faraday_compute.inference import InferenceService
from faraday_compute.local_lora.orders import HEADER, require_order
from faraday_compute.record_practice import RecordPractice, practice_examples
from faraday_compute.trace_models import TraceRevocation
from faraday_compute.traces import TraceService

PATH = "/v1/data/record-practice"
SPEC = dict(task="order_release", seed=42, count=480)
QUESTION = HEADER + "Stock 97642 | Reserved 100 | Order 1411 | QA F"


def capture(service, traces, prompt=QUESTION, expected="hold"):
    service.complete(request(messages=[{"role": "user", "content": prompt}]))
    assert service.traces.client.flush()
    row = traces.list()["items"][0]
    approve(traces, row, expected)
    return row


def test_suggestions_only_for_verified_rule_and_unique_orders(live, settings):
    service, api, wire = live
    traces = TraceService(settings)
    capture(service, traces, QUESTION.replace("97642", "100001"), "ship")
    capture(service, traces, QUESTION.removeprefix(HEADER).replace("97642", "100033"))
    capture(service, traces, QUESTION.replace("QA F", "QA C") + " | Policy new")
    assert not result(api)["practice_tasks"]
    first = capture(service, traces)
    assert result(api)["practice_tasks"] == {"order_release": 1}
    second = capture(service, traces, HEADER + "QA F | Order 1411 | Stock 97642 | Reserved 100")
    assert not result(api)["practice_tasks"]
    for row in (first, second):
        traces.revoke(row["id"], TraceRevocation(digest=row["digest"], reason="not_useful"))
    assert not result(api)["practice_tasks"]


@pytest.mark.parametrize("allowed", [["evaluation"], ["training"]])
def test_order_practice_requires_both_rights(settings, wire, allowed):
    service = InferenceService(settings)
    policy = capture_policy(True)
    policy["consent"]["policy"]["allowed_uses"] = allowed
    service.register(config(wire, trace=policy))
    try:
        capture(service, TraceService(settings))
        with client(settings) as api:
            assert not result(api)["practice_tasks"]
    finally:
        service.close()


@pytest.mark.parametrize("seed", [0, 42, 2147483647])
def test_paired_decisions_change_one_condition_at_a_time(seed):
    def generate(offset, count):
        return practice_examples(
            RecordPractice(task="order_release", seed=seed, offset=offset, count=count)
        )

    preview = generate(0, 1000)
    rows = preview["rows"]
    assert preview["labels"] == {"hold": 750, "ship": 250}
    assert preview["edge_cases"] == 500
    assert rows == generate(0, 996)["rows"] + generate(996, 4)["rows"]
    assert len({r["group"] for r in rows}) == 250
    assert len({r["prompt"] for r in rows}) == 1000
    for n in range(0, 1000, 4):
        block = rows[n : n + 4]
        assert len({r["group"] for r in block}) == 1
        orders = [require_order(row["prompt"]) for row in block]
        assert len({(o.order, o.reserved) for o in orders}) == 1
        assert len({o.qa for o in orders}) == len({o.stock for o in orders}) == 2
        assert sum(abs(o.stock - o.order - o.reserved) <= 1 for o in orders) == 2
        cases = set()
        for row, order in zip(block, orders, strict=True):
            eligible, enough = order.qa in ("A", "B"), order.stock >= order.order + order.reserved
            cases.add((eligible, enough))
            assert row["answer"] == ("ship" if eligible and enough else "hold")
        assert cases == set(product([True, False], repeat=2))


def test_saved_order_groups_never_cross_a_split(settings, monkeypatch):
    with client(settings) as api:
        for extra in [{"count": 8}, {"count": 14}, {"offset": 1}, {"prompt": QUESTION}]:
            assert api.post(PATH, json=SPEC | extra).status_code == 422
        sample = api.post(PATH, json=SPEC).json()
        assert sample["model_requests"] == 0
        saved = api.post("/v1/data/eval-suites", json=suite(sample["rows"]))
        assert saved.status_code == 201, saved.text
        dataset = saved.json()["dataset"]
        folder = settings.data_dir / settings.tenant / "sources" / "datasets" / dataset["id"]
        groups = defaultdict(set)
        grades = defaultdict(set)
        for row in map(json.loads, (folder / "lineage.jsonl").read_text().splitlines()):
            groups[row["group"]].add(row["split"])
        assert len(groups) == 120 and all(len(x) == 1 for x in groups.values())
        for row in sample["rows"]:
            (key,) = groups[row["group"]]
            grades[key].add(require_order(row["prompt"]).qa)
        assert all(g == set(ascii_uppercase) for g in grades.values())
        assert set(grades) == {"train", "dev", "test"}
        assert dataset["counts"] == {"train": 288, "dev": 96, "test": 96}
        seen = []
        original = EnvironmentStore.tasks

        def watch(store, identifier, split):
            assert split != "test"
            seen.append(split)
            return original(store, identifier, split)

        monkeypatch.setattr(EnvironmentStore, "tasks", watch)
        evaluation = saved.json()["evaluation"]
        result = api.post(
            f"/v1/data/datasets/{dataset['id']}/cpu-trial",
            json=dict(expected_dev_sha256=evaluation["dev_sha256"], mode="labels", approved=True),
        )
        assert result.status_code == 200, result.text
        trial = result.json()
        assert seen == ["train", "dev"]
        assert trial["method"] == "order_tree"
        assert trial["candidate"]["correct"] == trial["dev"] == trial["test_reserved"] == 96
        assert trial["baseline"]["correct"] == 72
        assert not trial["retained"] and trial["provider_requests"] == 0
        assert api.get("/v1/inference/requests").json() == []


def test_order_notes_keep_facts_and_separate_templates(settings):
    with client(settings) as api:
        spec = SPEC | {"varied_wording": True}
        for extra in ({"task": "shipment"}, {"varied_wording": "true"}, {"count": 13}):
            assert api.post(PATH, json=spec | extra).status_code == 422
        old = api.post(PATH, json=SPEC).json()
        assert old == api.post(PATH, json=SPEC | {"varied_wording": False}).json()
        assert "varied_wording" not in old["recipe"]
        sample = api.post(PATH, json=spec).json()
        assert sample["version"] == "order-notes-v1" and sample["model_requests"] == 0
        assert sample["rows"] == (
            api.post(PATH, json=spec | {"count": 164}).json()["rows"]
            + api.post(PATH, json=spec | {"offset": 164, "count": 316}).json()["rows"]
        )
        assert not api.get("/v1/data/workspace").json()["artifacts"]
        saved = api.post("/v1/data/eval-suites", json=suite(sample["rows"]))
        assert saved.status_code == 201, saved.text
        dataset = saved.json()["dataset"]
        report = saved.json()["evaluation"]
        assert report["group_counts"] == {"train": 72, "dev": 24, "test": 24}
        assert report["controls"]["new_wording"] == report["controls"]["checked"] == 96
        assert report["controls"]["constant_hits"] == 72
        assert report["model_requests"] == 0
        folder = settings.data_dir / settings.tenant / "sources" / "datasets" / dataset["id"]
        groups = defaultdict(set)
        for row in map(json.loads, (folder / "lineage.jsonl").read_text().splitlines()):
            groups[row["group"]].add(row["split"])
        templates = defaultdict(set)
        for note, original in zip(sample["rows"], old["rows"], strict=True):
            order = require_order(original["prompt"])
            assert note == dict(original, prompt=note["prompt"])
            assert note["prompt"].startswith(HEADER)
            text = note["prompt"].removeprefix(HEADER)
            assert sorted(map(int, re.findall(r"\d+", text))) == sorted(
                (order.stock, order.order, order.reserved)
            )
            assert re.search(rf"\b{order.qa}\b", text.removeprefix("A "))
            (split,) = groups[note["group"]]
            templates[split].add(wording_pattern(re.sub(r"\b[A-Z]\b", "_", text)))
        assert {k: len(v) for k, v in templates.items()} == {"train": 6, "dev": 3, "test": 3}
        assert len(set.union(*templates.values())) == 12
        assert api.get("/v1/inference/requests").json() == []


def test_note_previews_keep_four_variants_together_over_stdio(settings):
    async def exercise(api):
        async with stdio(api, settings) as c:
            spec = SPEC | {"varied_wording": True, "count": 12}
            preview = await tool(c, "preview_record_practice", **spec)
            assert preview["version"] == "order-notes-v1" and preview["next_offset"] == 8
            await refused(c, "review_data", preview_id=preview["preview_id"], offset=6)
            rest = await tool(c, "review_data", preview_id=preview["preview_id"], offset=8)
            assert rest["next_offset"] is None
            assert preview["rows"] + rest["rows"] == api.post(PATH, json=spec).json()["rows"]
            assert not api.get("/v1/data/workspace").json()["artifacts"]

    with operator(settings) as api:
        asyncio.run(exercise(api))


def test_cpu_learns_each_grade_from_labels_and_abstains_without_support():
    def question(qa, stock):
        return f"Order 10 | Reserved 4 | Stock {stock} | QA {qa}"

    def row(qa, stock, label, group):
        return dict(input=question(qa, stock), expected=label, group=group)

    # A different policy with a buffer and inverted labels, a constant grade,
    # one unsupported grade and conflicting evidence on a fourth grade.
    train = [
        row("F", 17, "urgent", "first"),
        row("F", 20, "normal", "second"),
        row("B", 13, "urgent", "second"),
        row("B", 14, "urgent", "third"),
        row("C", 13, "urgent", "first"),
        row("C", 14, "normal", "first"),
        row("D", 13, "urgent", "third"),
        row("D", 13, "normal", "fourth"),
    ]
    method, _, classify, _ = _fit_labels(train)
    assert method == "order_tree"
    assert classify(question("F", 16)) == "urgent"
    assert classify('{"stock":23,"reserved":4,"qa":"F","order":10}') == "normal"
    assert classify(question("F", 19)) is None
    assert classify(question("B", 60)) == "urgent"
    assert all(classify(question(qa, 13)) is None for qa in "ACD")
    assert classify("Order 10 | Reserved 4 | Stock 10") is None


def test_monitor_to_fresh_grader_check_over_mcp(settings, wire):
    service = InferenceService(settings)
    service.register(config(wire, trace=capture_policy(True)))
    try:
        capture(service, TraceService(settings))
    finally:
        service.close()

    async def exercise(api):
        async with stdio(api, settings) as c:
            report = await tool(c, "monitor_inference", model="test-model")
            assert report["practice_tasks"] == {"order_release": 1}
            assert "Stock 97642" not in json.dumps(report)
            targeted = await tool(c, "monitor_inference", model="test-model", preview_practice=True)
            fresh = targeted["practice_preview"]
            assert fresh["count"] == 480 and fresh["groups"] == 120
            assert fresh["evidence_kind"] == "synthetic" and fresh["model_requests"] == 0
            assert fresh["recipe"]["varied_wording"] and fresh["recipe"]["task"] == "order_release"
            assert fresh["split_preview"]["warnings"] == []
            assert "Stock 97642" not in json.dumps(fresh)
            await refused(c, "preview_record_practice", **SPEC, source=QUESTION)
            page = await tool(c, "preview_record_practice", **SPEC)
            assert page["groups"] == 120 and page["model_requests"] == 0
            assert len(page["rows"]) == page["next_offset"] == 8
            key = page["preview_id"]
            await refused(c, "review_data", preview_id=key, offset=10)
            await refused(c, "review_data", preview_id=key, offset=8, limit=3)
            partial = await tool(c, "review_data", preview_id=key, offset=8, limit=7)
            assert len(partial["rows"]) == 4 and partial["next_offset"] == 12
            rows = page["rows"][:]
            while page["next_offset"] is not None:
                page = await tool(
                    c,
                    "review_data",
                    preview_id=page["preview_id"],
                    offset=page["next_offset"],
                    limit=20,
                )
                assert len(page["rows"]) % 4 == 0
                assert page["rows"][0]["group"] != rows[-1]["group"]
                rows.extend(page["rows"])
            assert rows == api.post(PATH, json=SPEC).json()["rows"]
            assert all("97642" not in row["prompt"] for row in rows)
            assert not api.get("/v1/data/workspace").json()["artifacts"]
            saved = await tool(c, "save_data", **REVIEW, preview_id=page["preview_id"])
            check = saved["evaluation"]
            assert (
                check["controls"]["wrong_rejected"]
                == check["controls"]["correct_accepted"]
                == check["counts"]["dev"]
                > 0
            )
            assert check["model_requests"] == 0

    with operator(settings) as api:
        asyncio.run(exercise(api))
    assert len(wire["requests"]) == 1
