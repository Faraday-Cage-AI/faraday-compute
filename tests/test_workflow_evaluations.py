"""Final-test choices, concurrent admission, actual Harbor and assessment provenance."""

import copy
import json
from concurrent.futures import ThreadPoolExecutor
from decimal import Decimal
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient
from test_environments import benchmark as benchmark
from test_environments import environment as environment
from test_harbor_rollouts import model_server as model_server
from test_harbor_rollouts import wait_report
from test_workflow_costs import assumptions, reconcile
from test_workflow_costs import submission as cost_submission
from typer.testing import CliRunner

from faraday_compute.api import create_app
from faraday_compute.cli import app
from faraday_compute.environment_checks import ComparisonBlocked
from faraday_compute.environment_models import EnvironmentBenchmark
from faraday_compute.inference_credentials import InferenceCredentialSpec
from faraday_compute.portability import Completion
from faraday_compute.store import Conflict
from faraday_compute.workflow_evaluation_models import WorkflowEvaluationSubmission
from faraday_compute.workflow_evaluations import group_lower_bound


@pytest.fixture
def final_workflow(benchmark, monkeypatch):
    svc, manifest, calls, behavior = benchmark
    tasks = [t for split in ("dev", "test") for t in svc.artifacts.tasks(manifest["id"], split)]

    class Provider:
        def __init__(self, _):
            pass

        def __call__(self, target, messages):
            calls.append((target.name, messages))
            task = next(t for t in tasks if messages[0]["content"].endswith(t["input"]))
            call = task["calls"][0]
            action = (
                {"tool": call["name"], "arguments": call["arguments"]}
                if len(messages) == 1
                else {"final": "wrong" if behavior["kind"] == "wrong" else task["expected"]}
            )
            return Completion(
                text=json.dumps(action), prompt_tokens=10, completion_tokens=5, usage_reported=True
            )

    monkeypatch.setattr("faraday_compute.inference.HTTPCompleter", Provider)
    return svc, manifest, calls, behavior


def request(svc, manifest, **criteria):
    spec = EnvironmentBenchmark(
        models=["baseline"], split="test", protocol="json_actions", max_cases=2
    )
    plan = svc.plan(manifest["id"], spec)
    return WorkflowEvaluationSubmission.model_validate(
        {
            "name": "final-test",
            "comparison": spec.model_dump(mode="json"),
            "approved_plan": plan["approval_digest"],
            "criteria": {
                "min_pass_rate": "1",
                "min_independent_groups": 1,
                "independence_ref": "Synthetic test review",
                "independence_reviewed": True,
                **criteria,
            },
        }
    )


def bound(body, record):
    return EnvironmentBenchmark.model_validate(
        {**body.comparison.model_dump(mode="json"), "evaluation_policy_id": record["id"]}
    )


def test_freeze_is_idempotent_without_calls_and_binds_exact_choices(final_workflow):
    svc, manifest, calls, _ = final_workflow
    body = request(svc, manifest)
    record = svc.evaluations.create(manifest["id"], body, "reviewer")
    assert svc.evaluations.create(manifest["id"], body, "reviewer") == record
    assert svc.evaluations.options(manifest["id"], 2)["policies"] == [record]
    assert not calls
    with pytest.raises(Conflict):
        svc.evaluations.create(manifest["id"], body, "another-reviewer")
    wrong = body.model_copy(deep=True)
    wrong.criteria.min_pass_rate = Decimal(0)
    with pytest.raises(Conflict):
        svc.evaluations.create(manifest["id"], wrong, "reviewer")
    spec = bound(body, record)
    for changes in ({"max_cases": 1}, {"split": "dev"}, {"seed": 5}, {"models": ["candidate"]}):
        with pytest.raises(ComparisonBlocked, match="frozen"):
            svc.plan(manifest["id"], spec.model_copy(update=changes))
    assert svc.plan(manifest["id"], spec)["evaluation_policy"]["digest"] == record["digest"]


def test_concurrent_final_admission_and_interruption_consume_test_once(final_workflow):
    svc, manifest, calls, _ = final_workflow
    body = request(svc, manifest)
    a = svc.evaluations.create(manifest["id"], body)
    b = svc.evaluations.create(manifest["id"], body.model_copy(update={"id": uuid4()}))

    def admit(record):
        report = svc.new_report(svc.plan(manifest["id"], bound(body, record)))
        try:
            svc._insert_report(report)
            return report["id"]
        except ComparisonBlocked:
            return None

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(admit, [a, b]))
    assert sum(r is not None for r in results) == 1 and not calls
    run_id = next(r for r in results if r)
    report = svc.report(run_id)
    assert report["evaluation"]["rows"][0]["state"] == "incomplete"
    report["status"] = "cancelled"
    svc._save(report)
    with pytest.raises(ComparisonBlocked, match="already"):
        svc.evaluations.create(manifest["id"], body.model_copy(update={"id": uuid4()}))
    assert svc.evaluations.options(manifest["id"])["test_used"]
    with pytest.raises(ComparisonBlocked, match="already"):
        svc.run(manifest["id"], EnvironmentBenchmark.model_validate(body.comparison.model_dump()))


def test_assessment_fails_critical_work_and_never_recommends_release(final_workflow):
    svc, manifest, calls, behavior = final_workflow
    tasks = svc.artifacts.tasks(manifest["id"], "test")[:2]
    body = request(
        svc,
        manifest,
        critical_tasks=[tasks[0]["id"]],
        tool_slices=[{"tool": tasks[0]["calls"][0]["name"], "min_pass_rate": "1"}],
        min_group_confidence="0.9",
        max_rollout_p95_ms=100000,
    )
    record = svc.evaluations.create(manifest["id"], body)
    behavior["kind"] = "wrong"
    report = svc.run(manifest["id"], bound(body, record))
    result = report["evaluation"]
    row = result["rows"][0]
    assert row["state"] == "failed" and row["groups_passing_all_trials"] == 0
    checks = {c["key"]: c for c in row["checks"]}
    assert checks["critical_tasks"]["state"] == "failed"
    assert checks["recorded_rollout_p95_ms"]["state"] == "passed"
    assert result["exploratory"] and result["recommendation"] is None
    assert not result["production_changed"] and len(calls) == 4
    with svc.store.connection() as db:
        corrupted = copy.deepcopy(report)
        corrupted["plan"]["model_contracts"]["baseline"]["model_revision"] = "different"
        assert svc.evaluations.assess(corrupted, db)["state"] == "unavailable"
    assert len(calls) == 4


def test_prior_unbound_test_blocks_rules_and_mutable_revisions_are_rejected(
    final_workflow, monkeypatch
):
    svc, manifest, _, _ = final_workflow
    body = request(svc, manifest)
    real = svc.plan

    def moving(*args):
        plan = real(*args)
        plan["model_contracts"]["baseline"]["model_revision"] = "main"
        return plan

    monkeypatch.setattr(svc, "plan", moving)
    with pytest.raises(ValueError, match="exact reviewed"):
        svc.evaluations.create(manifest["id"], body)
    monkeypatch.setattr(svc, "plan", real)
    svc.run(manifest["id"], EnvironmentBenchmark.model_validate(body.comparison.model_dump()))
    with pytest.raises(ComparisonBlocked, match="already"):
        svc.evaluations.create(manifest["id"], body)


def test_frozen_cost_uses_final_outcomes_and_current_charge_review(final_workflow):
    svc, manifest, calls, _ = final_workflow
    dev = svc.run(
        manifest["id"],
        EnvironmentBenchmark(models=["baseline"], protocol="json_actions", max_cases=2),
    )
    reconcile(svc, dev)
    costs = svc.evaluations.costs
    saved = costs.save(dev["id"], cost_submission(costs.get(dev["id"])))
    ref = {k: saved["record"][k] for k in ("run_id", "revision", "digest")}
    body = request(svc, manifest, cost_plan=ref, max_cost_per_pass_usd="0.1")
    record = svc.evaluations.create(manifest["id"], body)
    changed = assumptions(saved)
    changed["models"][0]["training_usd"] = "0"
    costs.save(dev["id"], cost_submission(saved, changed))
    report = svc.run(manifest["id"], bound(body, record))
    assert report["evaluation"]["rows"][0]["state"] == "incomplete"
    reconcile(svc, report)
    refreshed = svc.report(report["id"])
    check = next(
        c
        for c in refreshed["evaluation"]["rows"][0]["checks"]
        if c["key"] == "full_cost_per_pass_usd"
    )
    assert check["state"] == "failed" and check["actual"] == "0.350000000000"
    assert svc.evaluations.get(record["id"])["cost_spec"] == record["cost_spec"]
    assert len(calls) == 8


def test_api_cli_contract_auth_bounds_and_no_dispatch(final_workflow, monkeypatch, tmp_path):
    svc, manifest, calls, _ = final_workflow
    body = request(svc, manifest)
    path = f"/v1/environments/{manifest['id']}/evaluation-policies"
    client = TestClient(create_app(svc.settings))
    assert client.post(path, content=b" " * 65537).status_code == 401
    client.headers["Authorization"] = "Bearer " + svc.settings.token
    assert client.post(path, content=b" " * 65537).status_code == 413
    invalid = body.model_dump(mode="json")
    invalid["criteria"]["independence_reviewed"] = 1
    invalid["criteria"]["independence_ref"] = "PRIVATE-CANARY"
    response = client.post(path, json=invalid)
    assert response.status_code == 422 and "PRIVATE-CANARY" not in response.text
    response = client.post(path, json=body.model_dump(mode="json"))
    assert response.status_code == 201
    record = response.json()
    assert client.get(f"/v1/environments/evaluation-policies/{record['id']}").json() == record
    assert "WorkflowFinalComparison" in client.get("/openapi.json").json()["components"]["schemas"]
    endpoint = svc.inference.endpoint("baseline")
    key = svc.inference.credentials.issue(
        InferenceCredentialSpec(
            request_id=uuid4(),
            name="test-app",
            project="workflow",
            models=[
                {
                    "endpoint": "baseline",
                    "digest": endpoint["digest"],
                    "budget_digest": endpoint["budget"]["digest"],
                }
            ],
            approval_ref="Synthetic",
            max_usd="1",
        ),
        "operator",
    )
    for method in ("get", "post"):
        assert (
            getattr(client, method)(
                path, headers={"Authorization": "Bearer " + key["token"]}
            ).status_code
            == 403
        )
    monkeypatch.setenv("FARADAY_DATA_DIR", str(svc.settings.data_dir))
    runner = CliRunner()
    preview = tmp_path / "preview.json"
    preview.write_text(json.dumps(svc.plan(manifest["id"], body.comparison)))
    template = runner.invoke(app, ["env", "rules", manifest["id"], "--template", str(preview)])
    assert template.exit_code == 0, template.output
    draft = json.loads(template.output)
    assert draft["criteria"]["independence_reviewed"] is False
    draft["criteria"].update(independence_reviewed=True, independence_ref="CLI review")
    source = tmp_path / "rules.json"
    source.write_text(json.dumps(draft))
    saved = runner.invoke(app, ["env", "rules", manifest["id"], "--save", str(source)])
    assert saved.exit_code == 0, saved.output
    assert json.loads(saved.output)["id"] == draft["id"]
    check = runner.invoke(
        app,
        [
            "env",
            "benchmark",
            manifest["id"],
            "--model",
            "baseline",
            "--split",
            "test",
            "--protocol",
            "json_actions",
            "--max-cases",
            "2",
            "--rules",
            draft["id"],
        ],
    )
    assert check.exit_code == 0, check.output
    assert json.loads(check.output)["evaluation_policy"]["id"] == draft["id"]
    assert not calls


def test_source_withdrawal_and_rule_corruption_cannot_preserve_a_pass(final_workflow, monkeypatch):
    svc, manifest, calls, _ = final_workflow
    body = request(svc, manifest)
    record = svc.evaluations.create(manifest["id"], body)
    report = svc.run(manifest["id"], bound(body, record))
    assert report["evaluation"]["rows"][0]["state"] == "passed"
    inspect = svc.eligibility.inspect
    monkeypatch.setattr(
        svc.eligibility,
        "inspect",
        lambda *args: {**inspect(*args), "usable": False, "state": "withdrawn"},
    )
    assert svc.report(report["id"])["evaluation"]["rows"][0]["state"] == "incomplete"
    monkeypatch.setattr(svc.eligibility, "inspect", inspect)
    with svc.store.connection() as db:
        raw = db.execute(
            "SELECT body FROM workflow_evaluation_policies WHERE id=?", (record["id"],)
        ).fetchone()["body"]
        tampered = json.loads(raw)
        tampered["criteria"]["min_pass_rate"] = "0"
        db.execute(
            "UPDATE workflow_evaluation_policies SET body=? WHERE id=?",
            (json.dumps(tampered), record["id"]),
        )
    assert svc.report(report["id"])["evaluation"]["state"] == "unavailable"
    assert len(calls) == 4


def test_group_confidence_does_not_treat_repeated_trials_as_independent(final_workflow):
    svc, manifest, _, _ = final_workflow
    body = request(svc, manifest, min_group_confidence="0.5")
    body.comparison.repetitions = 3
    body.approved_plan = svc.plan(manifest["id"], body.comparison)["approval_digest"]
    record = svc.evaluations.create(manifest["id"], body)
    report = svc.run(manifest["id"], bound(body, record))
    row = report["evaluation"]["rows"][0]
    assert len(report["cases"]) == 6 and row["independent_groups"] == 2
    assert row["groups_passing_all_trials"] == 2
    assert row["group_confidence_lower"] == pytest.approx(0.3423802275)
    assert row["state"] == "failed"
    assert group_lower_bound(20, 20) == pytest.approx(0.8388748419)


def test_actual_harbor_final_test_applies_frozen_rules_without_new_read_requests(model_server):
    svc, manifest, state = model_server
    body = request(svc, manifest)
    record = svc.evaluations.create(manifest["id"], body)
    spec = bound(body, record)
    with TestClient(create_app(svc.settings)) as client:
        client.headers["Authorization"] = "Bearer " + svc.settings.token
        plan = client.post(
            f"/v1/environments/{manifest['id']}/benchmark-plan", json=spec.model_dump(mode="json")
        ).json()
        run_id = str(uuid4())
        response = client.post(
            f"/v1/environments/{manifest['id']}/runs",
            headers={"Idempotency-Key": run_id},
            json={
                **spec.model_dump(mode="json"),
                "approved": True,
                "approved_plan": plan["approval_digest"],
            },
        )
        assert response.status_code == 202, response.text
        report = wait_report(client, run_id)
    assert report["plan"]["execution_contract"]["engine"] == "harbor"
    assert all(c["harbor_verified"] for c in report["cases"])
    assert report["evaluation"]["rows"][0]["state"] == "passed"
    assert len(state["calls"]) == 4
    assert svc.report(report["id"])["evaluation"] == report["evaluation"]
    assert len(state["calls"]) == 4 and report["evaluation"]["exploratory"]
