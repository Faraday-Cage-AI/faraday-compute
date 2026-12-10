"""Actual saved runs/charge corrections, bounded estimates and concurrent edits."""

import copy
import json
from concurrent.futures import ThreadPoolExecutor
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient
from pydantic import ValidationError
from test_environments import benchmark as benchmark
from test_environments import environment as environment
from typer.testing import CliRunner

from faraday_compute.api import create_app
from faraday_compute.cli import app
from faraday_compute.environment_models import EnvironmentBenchmark
from faraday_compute.inference_budget import ReconcileCharge
from faraday_compute.inference_credentials import InferenceCredentialSpec
from faraday_compute.store import Conflict
from faraday_compute.trace_credentials import TraceCredentials, TraceCredentialSpec
from faraday_compute.workflow_cost_models import (
    COST_FIELDS,
    WorkflowCostSpec,
    WorkflowCostSubmission,
    WorkflowModelCosts,
)
from faraday_compute.workflow_costs import WorkflowCosts, project


@pytest.fixture
def cost_run(benchmark):
    service, manifest, calls, behavior = benchmark
    report = service.run(
        manifest["id"],
        EnvironmentBenchmark(
            models=["baseline", "candidate"],
            protocol="json_actions",
            max_cases=2,
            repetitions=2,
            warmup_cases=1,
        ),
    )
    return service, WorkflowCosts(service), report, calls, behavior


def reconcile(service, report):
    for entry in report["request_evidence"]:
        amount = "0.03" if entry["phase"] == "warmup" else "0.01"
        service.inference.budgets.reconcile(
            entry["id"],
            ReconcileCharge(
                charge_usd=amount,
                evidence_ref="Synthetic billing fixture",
                expected_revision=entry["budget"]["revision"],
            ),
        )


def assumptions(view):
    content = copy.deepcopy(view["spec"])
    content.update(monthly_tasks_low=100, monthly_tasks_expected=1000, monthly_tasks_peak=10000)
    for model in content["models"]:
        model.update(
            training_usd="600",
            data_preparation_usd="600",
            hosting_monthly_usd="100",
            storage_monthly_usd="20",
            platform_monthly_usd="30",
            review_per_task_usd="0.05",
            tools_per_task_usd="0.01",
            network_per_task_usd="0.005",
            scoring_fallback_per_task_usd="0.015",
            price_date="2026-12-10",
            reference="Synthetic estimate; shared compute counted in hosting only",
        )
    return content


def submission(view, content=None):
    return WorkflowCostSubmission(
        basis_digest=view["basis"]["digest"],
        expected_revision=view["revision"],
        spec=content or assumptions(view),
    )


def test_monthly_cost_includes_allocated_setup_fixed_and_failed_attempt_expenses(cost_run):
    service, costs, report, calls, _ = cost_run
    reconcile(service, report)
    initial = costs.get(report["id"])
    saved = costs.save(report["id"], submission(initial), "operator@example.test")
    observed = saved["basis"]["models"][0]
    assert observed["measured_charges_usd"] == "0.080000"
    assert observed["all_recorded_charges_usd"] == "0.140000"  # Warm-up remains in the ledger.
    assert observed["independent_tasks"] == 2 and observed["measured_trials"] == 4
    row = saved["projection"]["rows"][0]
    assert row["complete"] and not row["missing"]
    assert [s["monthly_usd"] for s in row["scenarios"]] == [
        "260.000000",
        "350.000000",
        "1250.000000",
    ]
    assert row["scenarios"][1]["usd_per_passing_task"] == "0.350000000000"
    assert saved["projection"]["recommendation"] is None
    assert (
        not saved["projection"]["production_changed"]
        and not saved["projection"]["provider_verified"]
    )
    basis = copy.deepcopy(saved["basis"])
    basis["models"][0]["passed"] = 2  # Same attempted work and expenses, lower quality.
    lower_quality = project(WorkflowCostSpec.model_validate(saved["spec"]), basis)
    assert lower_quality["rows"][0]["scenarios"][1]["usd_per_passing_task"] == "0.700000000000"
    assert len(calls) == 20
    task_input = service.artifacts.tasks(report["plan"]["environment_id"], "dev")[0]["input"]
    assert task_input not in json.dumps(
        saved["record"]
    )  # No examples or prompts in the cost ledger.
    assert WorkflowCosts(service).get(report["id"])["record"] == saved["record"]


def test_missing_costs_unreviewed_charges_and_explicit_zero_are_distinct(cost_run):
    service, costs, report, _, _ = cost_run
    view = costs.get(report["id"])
    assert view["revision"] == 0 and view["record"] is None
    for row in view["projection"]["rows"]:
        assert len(row["missing"]) == 10
        assert row["scenarios"][0]["monthly_usd"] is None
        assert row["scenarios"][0]["entered_monthly_subtotal_usd"] is None
    content = assumptions(view)
    content["models"][0]["storage_monthly_usd"] = None
    saved = costs.save(report["id"], submission(view, content))
    assert saved["projection"]["rows"][0]["missing"] == [
        "storage_monthly_usd",
        "reviewed_request_charges",
    ]
    reconcile(service, report)
    refreshed = costs.get(report["id"])
    assert refreshed["stale"]
    assert all(
        s["monthly_usd"] is None
        for row in refreshed["projection"]["rows"]
        for s in row["scenarios"]
    )
    content = assumptions(refreshed)
    for model in content["models"]:
        model.update({key: "0" for key, _, _ in COST_FIELDS})
        model["inference_billing"] = "included_in_hosting"
    zero = costs.save(report["id"], submission(refreshed, content))
    assert zero["projection"]["rows"][0]["scenarios"][0]["monthly_usd"] == "0.000000"
    assert zero["projection"]["rows"][0]["scenarios"][0]["usd_per_passing_task"] == "0.000000000000"


def test_charge_changes_stale_the_plan_and_new_edits_preserve_history(cost_run):
    service, costs, report, calls, _ = cost_run
    reconcile(service, report)
    view = costs.get(report["id"])
    body = submission(view)
    first = costs.save(report["id"], body, "reviewer")
    assert costs.save(report["id"], body, "reviewer")["record"] == first["record"]
    with pytest.raises(Conflict):
        costs.save(report["id"], body, "different-reviewer")
    entry = service.report(report["id"])["request_evidence"][-1]
    service.inference.budgets.reconcile(
        entry["id"],
        ReconcileCharge(
            charge_usd="0.09",
            evidence_ref="Corrected synthetic charge",
            expected_revision=entry["budget"]["revision"],
        ),
    )
    with pytest.raises(Conflict, match="charges changed"):
        costs.save(report["id"], submission(first))
    changed = costs.get(report["id"])
    assert changed["stale"] and changed["record"] == first["record"]
    assert all(
        s["entered_monthly_subtotal_usd"] is None
        for row in changed["projection"]["rows"]
        for s in row["scenarios"]
    )
    second = costs.save(report["id"], submission(changed), "reviewer")
    assert second["revision"] == 2 and not second["stale"]
    assert costs.history(report["id"])["items"] == [second["record"], first["record"]]
    assert len(calls) == 20


def test_concurrent_edits_do_not_overwrite_and_active_reports_cannot_be_saved(cost_run):
    _, costs, report, _, _ = cost_run
    view = costs.get(report["id"])
    body = submission(view)
    changed = body.model_copy(deep=True)
    changed.spec.monthly_tasks_expected = 2000

    def save(value):
        try:
            return costs.save(report["id"], value)["revision"]
        except Conflict:
            return "conflict"

    with ThreadPoolExecutor(max_workers=2) as pool:
        assert set(pool.map(save, [body, changed])) == {1, "conflict"}
    assert len(costs.history(report["id"])["items"]) == 1
    with costs.store.connection() as db:
        legacy = json.loads(
            db.execute(
                "SELECT body FROM environment_benchmarks WHERE id=?", (report["id"],)
            ).fetchone()["body"]
        )
        legacy["status"] = "incomplete"
        db.execute(
            "UPDATE environment_benchmarks SET body=? WHERE id=?",
            (json.dumps(legacy), report["id"]),
        )
    with pytest.raises(Conflict, match="Finish or stop"):
        costs.save(report["id"], submission(costs.get(report["id"])))


def test_projection_retains_small_charges_and_never_divides_by_zero(cost_run):
    service, costs, report, _, _ = cost_run
    reconcile(service, report)
    view = costs.get(report["id"])
    content = assumptions(view)
    for model in content["models"]:
        model.update({key: "0" for key, _, _ in COST_FIELDS})
    content.update(monthly_tasks_low=3, monthly_tasks_expected=30000, monthly_tasks_peak=1000000)
    evidence = view["basis"]["models"][0]
    evidence.update(measured_charges_usd="0.000001", measured_trials=3, passed=1)
    result = project(WorkflowCostSpec.model_validate(content), view["basis"])["rows"][0]
    assert result["scenarios"][0]["monthly_usd"] == "0.000001"
    assert result["scenarios"][1]["monthly_usd"] == "0.010000"
    evidence["passed"] = 0
    result = project(WorkflowCostSpec.model_validate(content), view["basis"])["rows"][0]
    assert result["no_passing_trials"] and all(
        s["usd_per_passing_task"] is None for s in result["scenarios"]
    )


def test_withdrawn_or_missing_source_withholds_projections(cost_run, monkeypatch):
    service, costs, report, _, _ = cost_run
    reconcile(service, report)
    view = costs.get(report["id"])
    saved = costs.save(report["id"], submission(view))
    monkeypatch.setattr(
        service.eligibility,
        "inspect",
        lambda *_: {"state": "blocked", "usable": False, "expires_at": None, "traces": []},
    )
    current = costs.get(report["id"])
    assert current["stale"] and current["record"] == saved["record"]
    blocked = costs.save(report["id"], submission(current))
    assert not blocked["stale"]
    for row in blocked["projection"]["rows"]:
        assert "current_source_approval" in row["missing"]
        assert all(
            s["monthly_usd"] is None and s["projected_passing_tasks"] is None
            for s in row["scenarios"]
        )


@pytest.mark.parametrize("value", ["-0.01", "NaN", "Infinity", "0.0000001", "1000000001", True])
def test_invalid_money_is_rejected(value):
    with pytest.raises(ValidationError):
        WorkflowModelCosts(
            endpoint="model", hosting_monthly_usd=value, reference="test", price_date="2026-12-10"
        )


def test_cost_inputs_need_references_and_consistent_volumes():
    with pytest.raises(ValidationError, match="dated reference"):
        WorkflowModelCosts(endpoint="model", hosting_monthly_usd="0")
    with pytest.raises(ValidationError, match="dated reference"):
        WorkflowModelCosts(endpoint="model", inference_billing="included_in_hosting")
    with pytest.raises(ValidationError):
        WorkflowCostSpec(models=[WorkflowModelCosts(endpoint="model")], monthly_tasks_low=10001)


def test_authenticated_api_and_cli_use_the_same_cost_snapshot(cost_run, monkeypatch, tmp_path):
    service, costs, report, calls, _ = cost_run
    reconcile(service, report)
    client = TestClient(create_app(service.settings))
    path = f"/v1/environments/reports/{report['id']}/cost-plan"
    assert client.get(path).status_code == 401
    client.headers["Authorization"] = "Bearer " + service.settings.token
    response = client.get(path)
    assert response.status_code == 200 and response.headers["Cache-Control"] == "no-store"
    body = submission(response.json()).model_dump(mode="json")
    saved = client.post(path, json=body)
    assert saved.status_code == 201
    assert client.get(path + "/history").json()["items"][0] == saved.json()["record"]
    invalid = copy.deepcopy(body)
    invalid["spec"]["models"][0]["reference"] = "PRIVATE-ERROR-CANARY"
    invalid["spec"]["models"][0]["hosting_monthly_usd"] = "NaN"
    invalid_response = client.post(path, json=invalid)
    assert (
        invalid_response.status_code == 422 and "PRIVATE-ERROR-CANARY" not in invalid_response.text
    )
    assert client.post(path, content=b" " * 65537).status_code == 413
    schema = client.get("/openapi.json").json()
    assert "WorkflowCostSubmission" in schema["components"]["schemas"]
    monkeypatch.setenv("FARADAY_DATA_DIR", str(service.settings.data_dir))
    monkeypatch.setenv("FARADAY_TENANT", service.settings.tenant)
    runner = CliRunner()
    template = runner.invoke(app, ["env", "costs", report["id"], "--template"])
    assert template.exit_code == 0, template.output
    payload = json.loads(template.output)
    payload["spec"]["monthly_tasks_expected"] = 2000
    source = tmp_path / "costs.json"
    source.write_text(json.dumps(payload))
    result = runner.invoke(app, ["env", "costs", report["id"], "--save", str(source)])
    assert result.exit_code == 0, result.output
    assert json.loads(result.output)["revision"] == 2
    assert costs.get(report["id"])["spec"]["monthly_tasks_expected"] == 2000
    assert len(calls) == 20


def test_application_keys_cannot_read_or_change_cost_assumptions(cost_run):
    service, costs, report, calls, _ = cost_run
    reconcile(service, report)
    endpoint = service.inference.endpoint("baseline")
    inference_key = service.inference.credentials.issue(
        InferenceCredentialSpec(
            request_id=uuid4(),
            name="synthetic-app",
            project="workflow",
            models=[
                {
                    "endpoint": "baseline",
                    "digest": endpoint["digest"],
                    "budget_digest": endpoint["budget"]["digest"],
                }
            ],
            approval_ref="Synthetic key for authorization regression",
            max_usd="1",
        ),
        "operator",
    )
    trace_key = TraceCredentials(service.settings).issue(
        TraceCredentialSpec(
            request_id=uuid4(),
            name="synthetic-telemetry",
            capture={
                "project": "workflow",
                "workflow": "example",
                "evidence_kind": "synthetic",
                "source_kind": "code",
                "source_ref": "synthetic:cost-authorization",
            },
        ),
        "operator",
    )
    path = f"/v1/environments/reports/{report['id']}/cost-plan"
    with TestClient(create_app(service.settings)) as client:
        for key in (inference_key, trace_key):
            headers = {"Authorization": "Bearer " + key["token"]}
            assert client.get(path, headers=headers).status_code == 403
            assert client.get(path + "/history", headers=headers).status_code == 403
            # Authorization precedes parsing even for an oversized or invalid body.
            assert client.post(path, headers=headers, content=b"x" * 65537).status_code == 403
    assert costs.history(report["id"])["items"] == [] and len(calls) == 20


def test_endpoint_coverage_and_saved_snapshot_integrity_are_checked(cost_run):
    _, costs, report, _, _ = cost_run
    view = costs.get(report["id"])
    body = submission(view)
    body.spec.models.pop()
    with pytest.raises(ValueError, match="exactly this comparison"):
        costs.save(report["id"], body)
    saved = costs.save(report["id"], submission(view))["record"]
    saved["spec"]["monthly_tasks_expected"] += 1
    with costs.store.connection() as db:
        db.execute(
            "UPDATE workflow_cost_plans SET body=? WHERE run_id=?",
            (json.dumps(saved), report["id"]),
        )
    with pytest.raises(ValueError, match="integrity check"):
        costs.get(report["id"])
    with pytest.raises(ValueError, match="integrity check"):
        costs.history(report["id"])
