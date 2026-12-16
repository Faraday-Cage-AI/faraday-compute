"""Saved pairs must preserve dependence, charges, source permission and evidence limits."""

import copy
import json
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient
from test_environments import benchmark as benchmark
from test_environments import environment as environment
from test_harbor_rollouts import model_server as model_server
from test_workflow_costs import reconcile
from test_workflow_costs import submission as cost_submission
from typer.testing import CliRunner

from faraday_compute.api import create_app
from faraday_compute.cli import app
from faraday_compute.environment_metrics import measurements
from faraday_compute.environment_models import EnvironmentBenchmark
from faraday_compute.inference_budget import ReconcileCharge
from faraday_compute.inference_credentials import InferenceCredentialSpec
from faraday_compute.workflow_comparisons import WorkflowComparisons, paired_summary, trial_charges
from faraday_compute.workflow_costs import WorkflowCosts, cost_basis


def groups(count=20):
    # Half the business groups improve from failure to success; half pass both.
    return {
        f"g{i:02d}": {
            "baseline": [(int(i >= count // 2), 100 + i * 10, 0.20 + i / 100)],
            "candidate": [(1, 60 + i * 4, 0.08 + i / 1000)],
        }
        for i in range(count)
    }


def test_paired_group_intervals_and_failure_denominators():
    result = paired_summary(groups(), "baseline", {"baseline": 0.1, "candidate": 0.05})
    quality, latency, cost = result["rows"][0]["metrics"]
    assert quality["baseline"] == 0.5 and quality["candidate"] == 1
    # Analytic Binomial(20, .5) percentile range for alpha=.05/3 (with simulation error).
    assert quality["difference"] == 0.5
    assert quality["interval"] == {"low": 0.25, "high": 0.75}
    assert quality["direction"] == "higher"
    assert latency["baseline"] == 280 and latency["candidate"] == 132
    assert latency["direction"] == cost["direction"] == "lower"
    # Failed attempts are charged; cost is divided by successes, not attempts.
    assert cost["baseline"] == pytest.approx(0.79)
    assert cost["candidate"] == pytest.approx(0.1395)
    assert result["method"]["comparisons"] == 3
    assert result["groups"] == result["trials_per_model"] == 20


def test_repeated_trials_and_row_order_do_not_manufacture_independence():
    original = groups()
    repeated = {
        g: {m: rows * 5 for m, rows in models.items()} for g, models in reversed(original.items())
    }
    costs = {"baseline": 0.1, "candidate": 0.05}
    first = paired_summary(original, "baseline", costs)
    again = paired_summary(repeated, "baseline", costs)
    assert first["groups"] == again["groups"] == 20
    assert again["trials_per_model"] == 100
    for a, b in zip(first["rows"][0]["metrics"], again["rows"][0]["metrics"], strict=True):
        assert a["difference"] == pytest.approx(b["difference"])
        assert a["interval"] == pytest.approx(b["interval"])
    reverse = paired_summary(original, "candidate", costs)
    for a, b in zip(first["rows"][0]["metrics"], reverse["rows"][0]["metrics"], strict=True):
        assert a["difference"] == -b["difference"]
        assert a["interval"]["low"] == -b["interval"]["high"]


def test_small_identical_and_undefined_samples_stay_inconclusive():
    small = paired_summary(groups(2), "baseline", {"baseline": None, "candidate": None})
    assert small["method"]["resamples"] == 0
    assert small["rows"][0]["metrics"][0]["reason"] == "too_few_groups"
    same = {g: {m: [(1, 10, 0.1)] for m in models} for g, models in groups().items()}
    identical = paired_summary(same, "baseline", {"baseline": 0, "candidate": 0})
    assert all(m["interval"] is None for m in identical["rows"][0]["metrics"])
    assert all(m["reason"] == "insufficient_variation" for m in identical["rows"][0]["metrics"])
    # Only one passing group: many resamples have undefined cost per success.
    scarce = groups()
    for i, models in enumerate(scarce.values()):
        models["baseline"][0] = (int(i == 0), models["baseline"][0][1], 0.1)
    result = paired_summary(scarce, "baseline", {"baseline": 0, "candidate": 0})
    cost = result["rows"][0]["metrics"][2]
    assert cost["difference"] is not None and cost["interval"] is None
    assert cost["reason"] == "undefined_resamples"


def test_all_candidate_pairs_are_counted_even_with_missing_costs():
    data = groups(2)
    for models in data.values():
        models["third"] = models["candidate"]
        models["fourth"] = models["candidate"]
    result = paired_summary(data, "baseline", dict.fromkeys(next(iter(data.values()))))
    assert len(result["rows"]) == 3
    assert result["method"]["comparisons"] == 18
    assert result["method"]["individual_confidence"] == 1 - 0.05 / 18


def run_pair(service, manifest):
    return service.run(
        manifest["id"],
        EnvironmentBenchmark(
            models=["baseline", "candidate"], protocol="json_actions", max_cases=2
        ),
    )


def test_api_cli_read_saved_results_and_never_dispatch(benchmark, monkeypatch):
    service, manifest, calls, _ = benchmark
    report = run_pair(service, manifest)
    before = len(calls)
    client = TestClient(create_app(service.settings))
    path = f"/v1/environments/reports/{report['id']}/paired-comparison"
    assert client.get(path).status_code == 401
    client.headers["Authorization"] = "Bearer " + service.settings.token
    response = client.get(path)
    assert response.status_code == 200
    result = response.json()
    assert result["state"] == "analysed" and result["baseline"] == "baseline"
    assert result["groups"] == 2 and result["method"]["resamples"] == 0
    assert result["rows"][0]["metrics"][2]["difference"] is None
    assert result["exploratory"] and result["recommendation"] is None
    assert not result["production_changed"] and result["model_requests_made"] == 0
    assert client.get(path + "?baseline=missing").status_code == 422
    assert client.get(path + "?baseline=" + "x" * 300).status_code == 422
    assert client.get(path + "?baseline=candidate").json()["baseline"] == "candidate"
    schema = client.get("/openapi.json").json()
    assert "/v1/environments/reports/{run_id}/paired-comparison" in schema["paths"]
    endpoint = service.inference.endpoint("baseline")
    key = service.inference.credentials.issue(
        InferenceCredentialSpec(
            request_id=uuid4(),
            name="comparison-cannot-read",
            project="workflow",
            models=[
                {
                    "endpoint": "baseline",
                    "digest": endpoint["digest"],
                    "budget_digest": endpoint["budget"]["digest"],
                }
            ],
            approval_ref="Synthetic scoped read test",
            max_usd="1",
        ),
        "operator",
    )
    assert client.get(path, headers={"Authorization": "Bearer " + key["token"]}).status_code == 403
    monkeypatch.setenv("FARADAY_DATA_DIR", str(service.settings.data_dir))
    cli = CliRunner().invoke(
        app, ["env", "compare-results", report["id"], "--baseline", "baseline"]
    )
    assert cli.exit_code == 0, cli.output
    assert json.loads(cli.output)["basis_digest"] == result["basis_digest"]
    assert len(calls) == before == 8


def test_withdrawn_source_hides_saved_differences(benchmark, monkeypatch):
    service, manifest, calls, _ = benchmark
    report = run_pair(service, manifest)
    source = service.eligibility.inspect(manifest)
    monkeypatch.setattr(service.eligibility, "inspect", lambda *a: {**source, "usable": False})
    result = WorkflowComparisons(service).get(report["id"])
    assert result["reason"] == "source_unavailable" and not result["rows"]
    assert len(calls) == 8


def test_costs_refresh_after_review_without_hiding_charge_corrections(benchmark):
    service, manifest, calls, _ = benchmark
    report = run_pair(service, manifest)
    reconcile(service, report)
    planner = WorkflowCosts(service)
    saved = planner.save(report["id"], cost_submission(planner.get(report["id"])))
    comparison = WorkflowComparisons(service)
    result = comparison.get(report["id"])
    assert result["cost_assumptions"]["revision"] == 1
    assert result["rows"][0]["metrics"][2]["baseline"] == pytest.approx(0.35)
    request = service.report(report["id"])["request_evidence"][0]
    service.inference.budgets.reconcile(
        request["id"],
        ReconcileCharge(
            charge_usd="0.10",
            expected_revision=request["budget"]["revision"],
            evidence_ref="Corrected synthetic invoice",
        ),
    )
    stale = comparison.get(report["id"])
    assert stale["cost_assumptions"]["state"] == "stale"
    assert stale["rows"][0]["metrics"][2]["difference"] is None
    current = planner.get(report["id"])
    planner.save(report["id"], cost_submission(current, saved["spec"]))
    refreshed = comparison.get(report["id"])
    assert refreshed["cost_assumptions"]["revision"] == 2
    assert refreshed["basis_digest"] != result["basis_digest"]
    assert (
        refreshed["rows"][0]["metrics"][2]["baseline"] > result["rows"][0]["metrics"][2]["baseline"]
    )
    assert len(calls) == 8


@pytest.mark.parametrize(
    "change", ["duplicate", "missing", "unverified", "group", "source", "status"]
)
def test_changed_source_or_incomplete_pairs_never_publish_intervals(benchmark, change):
    service, manifest, _, _ = benchmark
    report = run_pair(service, manifest)
    if change == "duplicate":
        report["cases"][1] = copy.deepcopy(report["cases"][0])
    elif change == "missing":
        report["cases"].pop()
    elif change == "unverified":
        report["cases"][0]["harbor_verified"] = False
    elif change == "group":
        report["plan"]["spec"]["max_cases"] = 1
    elif change == "status":
        report["cases"][0]["passed"] = False
    else:
        folder = service.artifacts._folder("environments", manifest["id"])
        (folder / "dev.tasks.jsonl").write_text("changed")
    service._save(report)
    result = WorkflowComparisons(service).get(report["id"])
    assert result["state"] == "unavailable" and not result["rows"]


def test_legacy_missing_attribution_and_blocked_attempt_are_not_fake_charges(benchmark):
    service, manifest, _, _ = benchmark
    report = run_pair(service, manifest)
    reconcile(service, report)
    report = service.report(report["id"])
    charges = trial_charges(report)
    assert len(charges) == 4 and set(charges.values()) == {0.02}
    bad = copy.deepcopy(report)
    bad["request_evidence"][0]["task_id"] = "unmatched"
    assert trial_charges(bad) == {}
    entry = report["request_evidence"][0]
    entry.update(status="blocked", ledger_recorded=False, budget=None)
    assert trial_charges(report)[(entry["endpoint"], entry["batch_id"], entry["task_id"])] == 0.01
    report["comparison_metrics"] = measurements(report)
    basis = cost_basis(report, service.eligibility.inspect(manifest))
    row = next(m for m in basis["models"] if m["endpoint"] == entry["endpoint"])
    assert row["measured_charges_usd"] == "0.030000"


def test_actual_harbor_pairs_keep_repetitions_and_warmup_out_of_group_count(model_server):
    service, manifest, state = model_server
    report = service.run(
        manifest["id"],
        EnvironmentBenchmark(
            models=["baseline", "candidate"], max_cases=2, repetitions=2, warmup_cases=1
        ),
    )
    assert report["status"] == "completed" and all(c["harbor_verified"] for c in report["cases"])
    result = WorkflowComparisons(service).get(report["id"])
    assert result["state"] == "analysed" and result["groups"] == 2
    assert result["trials_per_model"] == 4
    assert result["rows"][0]["metrics"][0]["difference"] == -1
    cost = WorkflowComparisons(service).get(report["id"], deadline_ms=600_000)
    assert cost["trials_per_model"] == 4
    assert cost["rows"][0]["correct_on_time"] == 4
    assert cost["rows"][1]["lost"] == 4 and cost["rows"][1]["correct_on_time"] == 0
    assert result["warmup_excluded"] and result["model_requests_made"] == 0
    assert len(state["calls"]) == 20
    report["cases"][0].pop("harbor_verified")
    service._save(report)
    assert WorkflowComparisons(service).get(report["id"])["state"] == "unavailable"
    assert WorkflowComparisons(service).get(report["id"], deadline_ms=100)["state"] == "unavailable"
