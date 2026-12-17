"""Real CPU training from an approved Studio split. No cloud profile required."""

import asyncio
import json

import pytest
from test_dataset_checks import practice
from test_record_practice import REVIEW
from test_source_api import client_for
from test_workspace_mcp import operator, refused, stdio, tool

from faraday_compute import cpu_trial
from faraday_compute.environment_data import EnvironmentStore
from faraday_compute.record_practice import RecordPractice, practice_examples
from faraday_compute.synthetic_examples import SyntheticExamples, synthetic_examples


def save(api, rows=None, **changes):
    data = {**practice(), "project": "workspace", "approve_retained_copy": True, **changes}
    if rows:
        data["rows"] = rows
    response = api.post("/v1/data/eval-suites", json=data)
    assert response.status_code == 201, response.text
    return response.json()["evaluation"]


def request(report):
    return f"/v1/data/datasets/{report['dataset_id']}/cpu-trial", {
        "expected_dev_sha256": report["dev_sha256"],
        "mode": report["cpu_trial"],
        "approved": True,
    }


@pytest.mark.parametrize("task", ["repair", "inspection", "shipment", "parts"])
def test_real_readers_only_learn_from_training(settings, monkeypatch, task):
    rows = practice_examples(RecordPractice(task=task, seed=105555581))["rows"]
    with client_for(settings) as api:
        report = save(api, rows)
        assert report["cpu_trial"] == "records"
        path, body = request(report)
        events = []
        original_tasks = EnvironmentStore.tasks
        original_fit = cpu_trial.record_cpu.fit

        def watched(self, identifier, split):
            events.append(split)
            assert split != "test"
            return original_tasks(self, identifier, split)

        def fit(examples, **options):
            events.append("fit")
            assert len(examples) == report["counts"]["train"]
            assert all(op == task for _, op, _ in examples)
            return original_fit(examples, **options)

        monkeypatch.setattr(EnvironmentStore, "tasks", watched)
        monkeypatch.setattr(cpu_trial.record_cpu, "fit", fit)
        response = api.post(path, json=body)
        assert response.status_code == 200, response.text
        score = response.json()
        assert events == ["train", "fit", "fit", "dev"]
        assert score["dev"] == report["counts"]["dev"] and score["method"] == "field_reader"
        assert score["provider_requests"] == 0 and score["retained"] is False
        assert "examples" not in score and "prediction" not in score
        assert score["test_reserved"] == report["counts"]["test"]
        events.clear()
        tried = api.post(path, json={**body, "probe": rows[0]["prompt"]}).json()
        assert events == ["train", "fit", "fit"]
        assert set(tried["prediction"]) == {"baseline", "candidate"}
        assert "examples" not in tried and "dev" not in tried
        result = api.post(path, json={**body, "include_examples": True}).json()
        cases = result["examples"]
        assert len(cases) == score["dev"]
        assert score["candidate"]["correct"] == sum(c["candidate_correct"] for c in cases)
        assert score["fixed"] == sum(
            c["candidate_correct"] and not c["baseline_correct"] for c in cases
        )
        assert score["regressed"] == sum(
            c["baseline_correct"] and not c["candidate_correct"] for c in cases
        )
        assert (
            score["regressed"] + score["candidate"]["correct"]
            == score["baseline"]["correct"] + score["fixed"]
        )
        for case in cases:
            for role in ("candidate", "baseline"):
                assert case[role + "_correct"] == bool(
                    case[role] and json.loads(case[role]) == json.loads(case["expected"])
                )
        assert len(api.get("/v1/environments").json()["items"]) == 1
        assert not api.get("/v1/inference/requests").json()


def test_label_trial_and_freeform_probe(settings):
    rows = practice()["rows"]
    for i, row in enumerate(rows):
        row["prompt"] = ("broken pump" if i % 2 else "in stock") + " ref " + str(i)
    with client_for(settings) as api:
        report = save(api, rows)
        assert report["cpu_trial"] == "labels"
        path, body = request(report)
        score = api.post(path, json=body).json()
        assert score["method"] == "word_classifier"
        assert score["new_wording"] == {"count": 0, "baseline_correct": 0, "candidate_correct": 0}
        assert score["candidate"]["correct"] == score["dev"]
        assert score["baseline"]["correct"] == report["controls"]["constant_hits"]
        tried = api.post(path, json={**body, "probe": "broken pump ref 172"}).json()
        assert tried["prediction"]["candidate"] == "hold"
        for i, row in enumerate(rows):
            row["prompt"] += " " + chr(97 + i // 26) + chr(97 + i % 26)
        path, body = request(save(api, rows))
        unique = api.post(path, json={**body, "include_examples": True}).json()
        assert all(item["new_wording"] is True for item in unique["examples"])
        assert unique["new_wording"] == {
            "count": unique["dev"],
            "baseline_correct": unique["baseline"]["correct"],
            "candidate_correct": unique["candidate"]["correct"],
        }
        for row in rows:
            row["answer"] = "same"
        assert "cpu_trial" not in save(api, rows)
        for row in rows:
            row["answer"] = "reply " + str(row["row"])
        assert "cpu_trial" not in save(api, rows)


def test_synthetic_inventory_boundary_and_invalid_input(settings):
    rows = synthetic_examples(
        SyntheticExamples(
            task="compare", left="Available", right="Requested", yes="ship", no="hold"
        )
    )["rows"]
    with client_for(settings) as api:
        report = save(api, rows)
        path, body = request(report)
        assert "rule" not in api.post(path, json=body).json()
        run = api.post(path, json={**body, "include_examples": True}).json()
        assert run["candidate"]["correct"] == run["dev"] and run["rule"]["above"] == "ship"
        assert run["new_wording"] is None
        for probe, expected in [
            ("Available: 24\nRequested: 25", "hold"),
            ('{"Available":25,"Requested":25}', "ship"),
            ("Available=20,Requested=20", "ship"),
            ("Available=20,Available=17,Requested=20", None),
            ('{"Available":"20","Requested":"21"}', "hold"),
            ('{"Available":"20","Requested":"20"}', "ship"),
            ("Unrelated", None),
        ]:
            score = api.post(path, json={**body, "probe": probe}).json()
            assert (
                score["method"] == "numeric_comparison"
                and score["prediction"]["candidate"] == expected
            )
            assert "examples" not in score


def test_changed_split_permissions_and_malformed_requests_fail_closed(settings, monkeypatch):
    with client_for(settings) as api:
        report = save(api)
        path, body = request(report)
        for bad in [
            {"approved": False},
            {"approved": 1},
            {"mode": "gpu"},
            {"model": "other"},
            {"split": "test"},
            {"include_examples": 1},
            {"probe": "hello", "include_examples": True},
            {"probe": "test@example.org"},
        ]:
            assert api.post(path, json={**body, **bad}).status_code == 422
        for mismatch in [{"mode": "records"}, {"expected_dev_sha256": "a" * 64}]:
            assert api.post(path, json={**body, **mismatch}).status_code == 409
        original = cpu_trial.run

        def change(*args):
            result = original(*args)
            folder = (
                settings.data_dir / settings.tenant / "sources" / "datasets" / report["dataset_id"]
            )
            (folder / "dev.eval.jsonl").write_text("changed")
            return result

        monkeypatch.setattr(cpu_trial, "run", change)
        res = api.post(path, json={**body, "include_examples": True})
        assert res.status_code == 422 and "Review order" not in res.text
        api.headers.clear()
        assert api.post(path, json=body).status_code == 401


def test_workspace_policy_and_preferences(settings):
    with client_for(settings) as api:
        api.app.state.synthetic_only = False
        report = save(api, evidence_kind="customer")
        path, body = request(report)
        assert api.post(path, json=body).status_code == 200
        api.app.state.synthetic_only = True
        assert api.post(path, json=body).status_code == 409
        assert "cpu_trial" not in api.post(path.replace("cpu-trial", "eval-check")).json()
        api.app.state.synthetic_only = False
        rows = [{**row, "rejected": "incorrect"} for row in practice()["rows"]]
        pair = save(api, rows)
        assert "cpu_trial" not in pair
        assert (
            api.post(
                path.replace(report["dataset_id"], pair["dataset_id"]),
                json={**body, "expected_dev_sha256": pair["dev_sha256"]},
            ).status_code
            == 409
        )


def test_mcp_trial_uses_reviewed_workspace_and_returns_only_metrics(settings):
    async def exercise():
        async with stdio(api, settings, workspace) as client:
            plan = await tool(client, "preview_record_practice", task="repair", seed=457, count=10)
            saved = await tool(client, "save_data", **REVIEW, preview_id=plan["preview_id"])
            args = dict(dataset_id=saved["dataset"]["id"])
            report = await tool(client, "check_dataset", **args)
            args.update(expected_dev_sha256=report["dev_sha256"], mode=report["cpu_trial"])
            await refused(client, "train_cpu_trial", **args, approved=False)
            await refused(client, "train_cpu_trial", **args, approved=True, include_examples=True)
            await refused(client, "train_cpu_trial", **args, approved=True, probe="new")
            score = await tool(client, "train_cpu_trial", **args, approved=True)
            assert score["workspace_id"] == workspace and score["mode"] == "records"
            assert score["dev"] == report["counts"]["dev"] and score["provider_requests"] == 0
            assert all(
                s not in json.dumps(score)
                for s in ("REPA-", "Assigned", "examples", "expected", "prediction")
            )
            assert not api.get("/v1/data/workspace").json()["artifacts"]

    with operator(settings) as api:
        workspace = api.post("/v1/workspaces", json={"name": "Local trial"}).json()["id"]
        asyncio.run(exercise())
