"""Incomplete or unreconciled work must never look like a cheaper successful run."""

import copy

import pytest
from test_environments import benchmark as benchmark
from test_environments import environment as environment

from faraday_compute.environment_metrics import measurements
from faraday_compute.environment_models import EnvironmentBenchmark
from faraday_compute.inference_budget import ReconcileCharge


@pytest.fixture
def report():
    return {
        "status": "completed",
        "execution": None,
        "plan": {"cases_per_model": 3, "spec": {"models": ["baseline"]}},
        "summary": [
            dict(model="baseline", planned_cases=3, completed_cases=3, passed=2, coverage_gaps=1)
        ],
        "cases": [
            dict(
                model="baseline",
                task_id=str(i),
                status="passed" if i < 2 else "out_of_coverage",
                passed=i < 2,
                requests=1,
                elapsed_ms=t,
            )
            for i, t in enumerate([10, 50, 200])
        ],
        "request_ids": ["r0", "r1", "r2"],
        "request_evidence": [
            dict(
                id=f"r{i}",
                endpoint="baseline",
                status="completed",
                ledger_recorded=True,
                budget={"held_usd": "0", "recorded_charge_usd": "0.01"},
            )
            for i in range(3)
        ],
    }


def test_failed_tasks_stay_in_denominator_and_cost_and_timing(report):
    before = copy.deepcopy(report)
    metric = measurements(report)
    row = metric["rows"][0]
    assert row["pass_rate"] == 2 / 3
    assert row["rollout_ms"] == dict(samples=3, complete=True, p50=50, p95=200)
    assert row["model_cost"]["usd_per_passed_task"] == "0.015000"
    assert not metric["provider_verified"] and not metric["includes_full_operating_cost"]
    assert report == before  # Projection never rewrites saved results or charges.


def test_provider_access_failure_is_not_a_zero_quality_score(report):
    for case in report["cases"]:
        case.update(status="model_request_failed_or_blocked", passed=False)
    report["summary"][0]["passed"] = 0
    row = measurements(report)["rows"][0]
    assert row["request_failures"] == 3
    assert not row["complete"] and row["pass_rate"] is None
    assert row["rollout_ms"]["p95"] is None
    assert row["model_cost"]["recorded_charges_usd"] == "0.030000"
    assert row["model_cost"]["usd_per_passed_task"] is None


@pytest.mark.parametrize("state", ["incomplete", "stopped", "interrupted", "queued", "running"])
def test_partial_run_never_publishes_comparable_rates_or_costs(report, state):
    report["status"] = state
    row = measurements(report)["rows"][0]
    assert not row["complete"] and row["pass_rate"] is None
    assert row["rollout_ms"]["samples"] == 3 and row["rollout_ms"]["p95"] is None
    assert row["model_cost"]["recorded_charges_usd"] == "0.030000"
    assert row["model_cost"]["usd_per_passed_task"] is None


@pytest.mark.parametrize("timing", [None, -1, float("nan"), float("inf"), True, "10"])
def test_missing_or_invalid_legacy_timing_is_unknown_not_zero(report, timing):
    report["cases"][0]["elapsed_ms"] = timing
    timing = measurements(report)["rows"][0]["rollout_ms"]
    assert timing == dict(samples=2, complete=False, p50=None, p95=None)


@pytest.mark.parametrize(
    "change", ["hold", "charge", "unknown", "missing", "attribution", "duplicate"]
)
def test_unresolved_or_unattributable_cost_is_never_a_saving(report, change):
    entry = report["request_evidence"][0]
    if change == "hold":
        entry["budget"]["held_usd"] = "0.1"
    elif change == "charge":
        entry["budget"]["recorded_charge_usd"] = None
    elif change == "unknown":
        entry["status"] = "unknown"
    elif change == "missing":
        entry["budget"] = None
        entry["ledger_recorded"] = False
    elif change == "attribution":
        entry["endpoint"] = None
    else:
        report["request_evidence"].append(copy.deepcopy(entry))
    row = measurements(report)["rows"][0]
    assert not row["model_cost"]["complete"]
    assert row["model_cost"]["usd_per_passed_task"] is None


def test_harbor_verification_and_duplicate_tasks_cannot_manufacture_completion(report):
    report["cases"][0]["harbor_verified"] = False
    assert not measurements(report)["rows"][0]["complete"]
    report["cases"][0]["harbor_verified"] = True
    report["cases"][1]["task_id"] = report["cases"][0]["task_id"]
    assert not measurements(report)["rows"][0]["complete"]
    report["cases"][1]["task_id"] = "1"
    report["execution"] = {"state": "running"}
    assert not measurements(report)["rows"][0]["complete"]


def test_zero_success_and_explicit_zero_charges_are_distinct(report):
    report["summary"][0]["passed"] = 0
    assert measurements(report)["rows"][0]["model_cost"]["usd_per_passed_task"] is None
    report["summary"][0]["passed"] = 2
    for entry in report["request_evidence"]:
        entry["budget"]["recorded_charge_usd"] = "0"
    assert measurements(report)["rows"][0]["model_cost"]["usd_per_passed_task"] == "0.000000"


def test_comparison_uses_each_models_current_charge_ledger_without_more_requests(benchmark):
    service, manifest, calls, _ = benchmark
    saved = service.run(
        manifest["id"],
        EnvironmentBenchmark(
            models=["baseline", "candidate"], protocol="json_actions", max_cases=2
        ),
    )
    before_calls = len(calls)
    rows = saved["comparison_metrics"]["rows"]
    assert all(row["pass_rate"] == 1 and row["rollout_ms"]["complete"] for row in rows)
    assert all(row["model_cost"]["usd_per_passed_task"] is None for row in rows)
    for entry in saved["request_evidence"]:
        service.inference.budgets.reconcile(
            entry["id"],
            ReconcileCharge(
                charge_usd="0.01" if entry["endpoint"] == "baseline" else "0.02",
                expected_revision=0,
                evidence_ref="Synthetic reviewed charges",
            ),
        )
    rows = service.report(saved["id"])["comparison_metrics"]["rows"]
    assert [r["model_cost"]["usd_per_passed_task"] for r in rows] == ["0.020000", "0.040000"]
    assert all(r["model_cost"]["held_usd"] == "0.000000" for r in rows)
    assert len(calls) == before_calls == 8


def test_recorded_charge_per_pass_does_not_round_down_to_free(report):
    for i, entry in enumerate(report["request_evidence"]):
        entry["budget"]["recorded_charge_usd"] = "0.000001" if i == 0 else "0"
    cost = measurements(report)["rows"][0]["model_cost"]
    assert cost["recorded_charges_usd"] == "0.000001"
    assert cost["usd_per_passed_task"] == "0.000000500000"
