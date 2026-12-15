import json
from collections import defaultdict
from itertools import combinations

import pytest
from fastapi.testclient import TestClient
from typer.testing import CliRunner

from faraday_compute.api import create_app
from faraday_compute.cli import app
from faraday_compute.company_example import DATES, MEASURES, company_example, preview
from faraday_compute.company_retrieval import evaluate_company
from faraday_compute.data import check_overlap, read_dataset
from faraday_compute.environment_runtime import ReplaySession
from faraday_compute.environment_service import EnvironmentService


@pytest.fixture
def built(settings):
    svc = EnvironmentService(settings)
    try:
        spec, records = company_example(settings.tenant, "research")
        saved = svc.create(spec, records)
        yield svc, saved
    finally:
        svc.inference.close()


def test_train_and_held_out_companies_dates_and_questions(built):
    svc, saved = built
    assert saved["counts"] == {"train": 128, "dev": 24, "test": 40}
    assert saved["evidence_kind"] == "synthetic"
    assert svc.create(*company_example(svc.tenant, "research"))["id"] == saved["id"]
    assert svc.verify(saved["id"])["checked"] == 192
    groups, questions = defaultdict(set), defaultdict(set)
    cases = defaultdict(set)
    snapshots = defaultdict(set)
    for split in saved["counts"]:
        for t in svc.artifacts.tasks(saved["id"], split):
            (call,) = t["calls"]
            date, metric = call["arguments"]["as_of"], call["arguments"]["metric"]
            assert call["name"] == "company.measure"
            assert call["result"] == {"as_of": date, "value": int(t["expected"])}
            assert date in t["input"] and t["review_ref"].endswith("/" + metric)
            snapshots[t["group"], date].add(t["review_ref"].split("/")[2])
            cases[t["group"]].add((metric, date))
            groups[split].add(t["group"])
            questions[split].add(t["input"].split(". ", 1)[1])
    for left, right in combinations(groups, 2):
        assert groups[left].isdisjoint(groups[right])
        assert questions[left].isdisjoint(questions[right])
    assert "company-01" in groups["train"]
    assert len(questions["train"]) == 32
    assert len(cases) == 24 and len(snapshots) == 48
    assert len(set.union(*snapshots.values())) == 48
    for values in cases.values():
        assert values == {(metric, date) for date in DATES for metric in MEASURES}
    folder = svc.artifacts._folder("environments", saved["id"])
    for method, filename in [("sft", "train.sft.jsonl"), ("grpo_env", "train.grpo.jsonl")]:
        tasks, _ = read_dataset(folder / filename, method)
        assert len(tasks) == 128
        for test in ["dev", "test"]:
            assert check_overlap(folder / filename, folder / f"{test}.eval.jsonl", method)["passed"]


def test_correct_date_required_and_old_answer_cannot_pass(built):
    svc, saved = built
    dates = {
        t["calls"][0]["arguments"]["as_of"]: t
        for t in svc.artifacts.tasks(saved["id"], "train")
        if t["group"] == "company-01" and t["calls"][0]["arguments"]["metric"] == "engineers"
    }
    before, now = dates[DATES[0]], dates[DATES[1]]
    assert (before["expected"], now["expected"]) == ("100", "103")
    assert before["id"] != now["id"]

    def lookup(task):
        return {"tool": "company.measure", "arguments": task["calls"][0]["arguments"]}

    assert ReplaySession(now).step(lookup(before))["status"] == "out_of_coverage"
    assert ReplaySession(now).step({"final": "103"})["status"] == "incomplete_tools"
    for task, value, reward in [(before, "100", 1), (now, "100", 0), (now, "103", 1)]:
        session = ReplaySession(task)
        assert "value" not in session.messages[0]["content"]
        session.step(lookup(task))
        assert session.step({"final": value})["reward"] == reward


def test_company_api_rejects_source_text_and_honors_workspace(settings):
    path = "/v1/environments/company-example"
    with TestClient(create_app(settings)) as client:
        assert client.get(path).status_code == 401
        assert client.post(path, json={}).status_code == 401
        client.headers["Authorization"] = f"Bearer {settings.token}"
        assert client.get(path).json() == preview()
        assert [x["value"] for x in preview()["points"]] == [100, 103]
        assert not client.get("/v1/environments").json()["items"]
        for bad in [{"content": "customer data"}, {"sql": "SELECT 1"}, {"tenant": "other"}]:
            assert client.post(path, json=bad).status_code == 422
        response = client.post(path, json={"project": "inventory"})
        assert response.status_code == 201
        result = response.json()
        assert result["policy"]["tenant"] == settings.tenant
        assert result["policy"]["project"] == "inventory"
        assert result["evidence_kind"] == "synthetic"
        assert client.post(f"/v1/environments/{result['id']}/verify").json()["model_requests"] == 0


def test_cli_creates_fictional_environment_without_a_model(tmp_path, monkeypatch):
    monkeypatch.setenv("FARADAY_DATA_DIR", str(tmp_path))
    result = CliRunner().invoke(app, ["env", "company-example", "--project", "inventory"])
    assert result.exit_code == 0, result.output
    body = json.loads(result.output)
    assert body["environment"]["project"] == "inventory"
    assert body["check"]["model_requests"] == 0
    assert body["check"]["checked"] == 192


def test_measure_selection_sees_questions_only_and_checks_fresh_values(built):
    svc, saved = built
    tasks = svc.artifacts.tasks(saved["id"], "test")
    train = svc.artifacts.tasks(saved["id"], "train")
    calls = []

    def compare(questions, examples):
        calls.append(questions)
        assert len(questions) == 4 and len(examples) == 32
        assert not any(ch.isdigit() for q in questions + examples for ch in q)
        return [[int("engineer" in q and "engineer" in x) for x in examples] for q in questions]

    result = evaluate_company(train, tasks, compare)
    assert len(calls) == 1
    assert result["changed_reference_answers"] == 17
    # Only engineering has support. All three tied intents are counted as misses.
    assert result["correct"] == 10 and result["attempted"] == 40
    with pytest.raises(ValueError, match="companies"):
        evaluate_company(train, train, compare)
    with pytest.raises(ValueError, match="both snapshots"):
        evaluate_company(train, tasks[:-1], compare)
    bad = json.loads(json.dumps(tasks))
    for row in bad:
        row["calls"][0]["result"]["as_of"] = "2001-01-01"
    with pytest.raises(ValueError, match="snapshot date"):
        evaluate_company(train, bad, compare)
