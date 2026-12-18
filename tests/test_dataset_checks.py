"""From reviewed rows to an unbilled, development-only grader check."""

from dataclasses import replace

import pytest
from test_harbor_bridge import runtime
from test_managed_sagemaker import aws_managed as aws_managed
from test_reviewed_uploads import URL, configure, upload
from test_source_api import client_for

from faraday_compute import dataset_checks, harbor_bridge
from faraday_compute.environment_service import EnvironmentService
from faraday_compute.managed_models import ManagedRunOptions

PRACTICE = URL + "/practice"


def practice():
    return {**upload(), "project": "practice", "evidence_kind": "synthetic"}


def endpoint(dataset_id):
    return f"/v1/data/datasets/{dataset_id}/eval-check"


def test_practice_is_temporary_cannot_score_test_or_upload_company_rows(settings, monkeypatch):
    folders = []
    original = dataset_checks.check_grader

    def inspect(scratch, package):
        folders.append(scratch.settings.data_dir)
        original_tasks = scratch.artifacts.tasks

        def tasks(identifier, split):
            assert split in ("train", "dev")
            return original_tasks(identifier, split)

        scratch.artifacts.tasks = tasks
        return original(scratch, package)

    monkeypatch.setattr(dataset_checks, "check_grader", inspect)
    with client_for(settings) as client:
        assert client.post(PRACTICE, json=upload()).status_code == 409
        assert client.post(PRACTICE, json={**practice(), "split": "test"}).status_code == 422
        assert client.post(PRACTICE, content=b" " * (2 * 1024 * 1024 + 1)).status_code == 413
        body = practice()
        for row in body["rows"]:
            row["answer"] = "same answer"
        response = client.post(PRACTICE, json=body)
        assert response.status_code == 200, response.text
        check = response.json()
        assert check["practice"] and check["engine"] == "recorded" and check["harbor"] is None
        n = check["counts"]["dev"]
        assert n > 0 and check["controls"] == {
            "checked": n,
            "correct_accepted": n,
            "wrong_rejected": n,
            "constant_hits": n,
            "distinct_train_answers": 1,
            "distinct_dev_answers": 1,
            "new_wording": 0,
        }
        assert sum(check["group_counts"].values()) == 30
        assert not any(s in response.text for s in ("same answer", "Review order", "reviewer"))
        assert len(folders) == 1 and not folders[0].exists()
        assert not client.get("/v1/data/workspace").json()["artifacts"]
        assert not client.get("/v1/environments").json()["items"]
        client.headers.clear()
        assert client.post(PRACTICE, json=body).status_code == 401
        assert client.post(endpoint(check["dataset_id"])).status_code == 401


def test_approved_upload_to_eval_to_quote_without_compute(settings, aws_managed):
    runs, _, cloud, _ = aws_managed
    configure(runs, company=True)
    with client_for(settings) as client:
        client.app.state.managed_runs = runs
        dataset = client.post(URL, json=upload()).json()["dataset"]
        identifier = dataset["id"]
        response = client.post(endpoint(identifier))
        assert response.status_code == 200, response.text
        result = response.json()
        assert result["dataset_id"] == identifier and not result["practice"]
        assert result["counts"] == dataset["counts"]
        assert result["group_counts"] == dataset["group_counts"]
        assert result["split"] == "dev" and result["model_requests"] == 0
        assert result["controls"]["checked"] == result["counts"]["dev"]
        assert result["controls"]["distinct_train_answers"] == 2
        assert not client.get("/v1/environments").json()["items"]
        quote = runs.prepare(ManagedRunOptions(name="orders", method="sft", dataset=identifier))
        assert quote["reserved"] is False
        assert quote["request"]["source"]["id"] == identifier
        assert not any(method.startswith("create_") for method, _ in cloud.calls)
        saved = client.post(
            "/v1/environments/from-dataset",
            json={"dataset": identifier, "approve_retained_copy": True},
        ).json()
        assert saved["files"]["dev.tasks.jsonl"] == result["dev_sha256"]


def test_grader_control_failure_blocks_check(settings, monkeypatch):
    monkeypatch.setattr(dataset_checks, "grade", lambda *_: 1)
    with client_for(settings) as client:
        response = client.post(PRACTICE, json=practice())
        assert response.status_code == 409 and "failed a control" in response.text


def test_check_revalidates_source_after_worker(settings, monkeypatch):
    with client_for(settings) as client:
        identifier = client.post("/v1/data/demo").json()["dataset"]["id"]
        original = dataset_checks.check_grader

        def change_source(scratch, package):
            result = original(scratch, package)
            path = settings.data_dir / settings.tenant / "sources" / "datasets" / identifier
            (path / "dev.eval.jsonl").write_text("changed")
            return result

        monkeypatch.setattr(dataset_checks, "check_grader", change_source)
        assert client.post(endpoint(identifier)).status_code == 422


def test_checks_bound_the_waiting_queue(settings):
    source = EnvironmentService(settings)
    checks = dataset_checks.DatasetChecks(source)
    try:
        with (
            checks.admission,
            checks.admission,
            checks.admission,
            pytest.raises(dataset_checks.Conflict, match="Another"),
        ):
            checks.run("a" * 64)
    finally:
        source.inference.close()


def test_harbor_is_never_silently_replaced(settings, monkeypatch):
    monkeypatch.setattr(harbor_bridge, "runtime_available", lambda: False)
    with client_for(replace(settings, workflow_engine="harbor")) as client:
        response = client.post(PRACTICE, json=practice())
        assert response.status_code == 422 and "harbor==" in response.text
        assert not client.get("/v1/environments").json()["items"]


def test_real_harbor_job_on_json_examples(settings):
    runtime()
    with client_for(replace(settings, workflow_engine="harbor")) as client:
        dataset = client.post("/v1/data/demo").json()["dataset"]
        response = client.post(endpoint(dataset["id"]))
        assert response.status_code == 200, response.text
        result = response.json()
        assert result["harbor"] == {"version": harbor_bridge.HARBOR_VERSION, "checked": 3}
        assert result["engine"] == "harbor" and result["model_requests"] == 0
        assert result["metric"] == "json_match"
        assert result["controls"]["checked"] == 18
        assert 0 < result["controls"]["constant_hits"] < 18
        assert not client.get("/v1/environments").json()["items"]


def test_rejects_a_reordered_copy_of_the_approved_answer_in_mixed_preferences(settings):
    body = practice()
    for row in body["rows"]:
        row["rejected"] = "incorrect"
    body["rows"][0].update(answer='{"state":"open","n":1}', rejected='{"n":1, "state":"open"}')
    with client_for(settings) as client:
        response = client.post(PRACTICE, json=body)
        assert response.status_code == 422
        assert "identical answers" in response.text
        assert "state" not in response.text


def test_failed_harbor_reference_is_not_a_success(settings, monkeypatch):
    def fail(*args, **kwargs):
        return {"passed": False}

    monkeypatch.setattr(harbor_bridge, "reference_check", fail)
    with client_for(replace(settings, workflow_engine="harbor")) as client:
        response = client.post(PRACTICE, json=practice())
        assert response.status_code == 409 and "Harbor failed" in response.text
        assert not client.get("/v1/environments").json()["items"]


def test_checks_only_count_unseen_wording_after_folding_identifiers(monkeypatch):
    monkeypatch.setattr(
        dataset_checks, "grade", lambda task, answer: float(task["expected"] == answer)
    )
    training = [{"input": "Ship order 100", "expected": "yes"}]
    dev = [
        {"input": " SHIP   order 101", "expected": "yes"},
        {"input": "Dispatch the load", "expected": "yes"},
    ]
    assert dataset_checks.controls(training, dev)["new_wording"] == 1
