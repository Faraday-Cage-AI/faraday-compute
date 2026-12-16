"""Use saved runs and reconciled charges. Re-scoring never invokes a model."""

from decimal import Decimal

import pytest
from fastapi.testclient import TestClient
from test_environments import benchmark as benchmark
from test_environments import environment as environment
from test_workflow_costs import assumptions, reconcile, submission
from test_workflow_costs import cost_run as cost_run

from faraday_compute.api import create_app
from faraday_compute.environment_models import EnvironmentBenchmark
from faraday_compute.inference_budget import ReconcileCharge
from faraday_compute.workflow_comparisons import WorkflowComparisons


def test_api_scores_joint_outcomes_without_new_model_calls(benchmark):
    service, manifest, calls, _ = benchmark
    spec = EnvironmentBenchmark(
        models=["baseline", "candidate"], protocol="json_actions", max_cases=2, task_deadline_ms=100
    )
    report = service.run(manifest["id"], spec)
    plan = report["plan"]
    legacy = service.plan(manifest["id"], spec.model_copy(update={"task_deadline_ms": None}))
    assert "task_deadline_ms" not in legacy["spec"]
    assert legacy["approval_digest"] != plan["approval_digest"]
    # Give each model one timely pass, on different tasks. Never infer this from p95.
    for c in report["cases"]:
        first = c["task_id"] == plan["batches"][0]["task_ids"][0]
        c["elapsed_ms"] = 100 if first else 101
        if c["model"] == "candidate":
            c["elapsed_ms"] = 99
            if first:
                c.update(status="incorrect", passed=False)
    service._save(report)
    client = TestClient(create_app(service.settings))
    path = f"/v1/environments/reports/{report['id']}/task-economics"
    assert client.get(path + "?deadline_ms=100").status_code == 401
    client.headers["Authorization"] = "Bearer " + service.settings.token
    for invalid in ("", "?deadline_ms=-1", "?deadline_ms=600001", "?deadline_ms=100&baseline=x"):
        assert client.get(path + invalid).status_code == 422
    data = client.get(path + "?deadline_ms=100").json()
    assert data["matches_plan"] and data["groups"] == 2
    assert data["model_requests_made"] == 0 and not data["production_changed"]
    base, candidate = data["rows"]
    assert base["correct"] == 2 and base["correct_late"] == base["correct_on_time"] == 1
    assert candidate["correct"] == candidate["lost"] == candidate["gained"] == 1
    assert candidate["regressions"][0]["reason"] == "incorrect"
    assert base["prices"]["recorded"]["usd_per_success"] is None
    assert Decimal(candidate["prices"]["tokens"]["usd_per_success"]) == Decimal("0.00008")
    changed = client.get(path + "?deadline_ms=101&baseline=candidate").json()
    assert changed["rows"][0]["model"] == "candidate" and not changed["matches_plan"]
    assert changed["rows"][1]["correct_on_time"] == 2
    assert changed["rows"][1]["prices"]["tokens"]["savings_pct"] == 50
    assert changed["basis_digest"] != data["basis_digest"]
    missed = client.get(path + "?deadline_ms=1").json()
    assert all(r["prices"]["tokens"]["usd_per_success"] is None for r in missed["rows"])
    assert len(calls) == 8


def test_repeated_warmup_and_revised_receipts(cost_run):
    service, planner, report, calls, _ = cost_run
    compare = WorkflowComparisons(service)
    run = report["id"]
    reconcile(service, report)
    view = planner.get(run)
    planner.save(run, submission(view))
    data = compare.get(run, deadline_ms=600000)
    assert data["trials_per_model"] == 4 and data["tasks_per_model"] == data["groups"] == 2
    row = data["rows"][0]
    assert row["correct_on_time"] == 4
    recorded = row["prices"]["recorded"]
    assert Decimal(recorded["warmup_usd"]) == Decimal("0.06")
    assert Decimal(recorded["total_usd"]) == Decimal("0.08")
    assert Decimal(recorded["usd_per_success"]) == Decimal("0.02")
    assert Decimal(row["prices"]["plan"]["usd_per_success"]) == Decimal("0.35")
    entry = next(
        e
        for e in service.report(run)["request_evidence"]
        if e["phase"] == "measured" and e["endpoint"] == "candidate"
    )
    service.inference.budgets.reconcile(
        entry["id"],
        ReconcileCharge(
            charge_usd="0.05",
            evidence_ref="Correction",
            expected_revision=entry["budget"]["revision"],
        ),
    )
    revised = compare.get(run, deadline_ms=600000)
    assert revised["cost_assumptions"]["state"] == "stale"
    assert revised["rows"][1]["prices"]["plan"]["usd_per_success"] is None
    assert revised["rows"][1]["prices"]["recorded"]["savings_pct"] == -50
    assert revised["basis_digest"] != data["basis_digest"]
    assert len(calls) == 20


def test_hosting_only_crossover_counts_idle_once_and_requires_strict_savings(cost_run):
    service, planner, report, _, _ = cost_run
    run = report["id"]
    reconcile(service, report)
    view = planner.get(run)
    spec = assumptions(view)
    # Candidate has $10/month more fixed cost and saves $0.02/request.
    spec["models"][1].update(inference_billing="included_in_hosting", hosting_monthly_usd="110")
    planner.save(run, submission(view, spec))
    data = WorkflowComparisons(service).get(run, deadline_ms=600000)
    candidate = data["rows"][1]
    assert candidate["cheaper_from_monthly_attempts"] == 501
    assert Decimal(candidate["prices"]["plan"]["usd_per_success"]) == Decimal("0.34")
    assert candidate["prices"]["plan"]["savings_pct"] == pytest.approx(100 / 35)


@pytest.mark.parametrize(
    "change", ["missing_time", "unpaired", "withdrawn", "untracked", "altered", "partial"]
)
def test_unsafe_comparisons_publish_no_differences(cost_run, monkeypatch, change):
    service, _, report, _, _ = cost_run
    if change == "missing_time":
        report["cases"][-1].pop("elapsed_ms")
    elif change == "unpaired":
        report["cases"].pop()
    elif change == "withdrawn":
        monkeypatch.setattr(service.eligibility, "inspect", lambda *_: {"usable": False})
    elif change == "untracked":
        report["request_attempts"][0]["task_id"] = "no-match"
    elif change == "altered":
        report["plan"]["spec"]["task_deadline_ms"] = 10
    else:
        report["status"] = "stopped"
    service._save(report)
    data = WorkflowComparisons(service).get(report["id"], deadline_ms=600000)
    assert data["state"] == "unavailable" and data["rows"] == []
