import json
import uuid

import pytest
from test_environment_runs import choices, finished, submit
from test_environment_runs import paused as paused
from test_environments import benchmark as benchmark
from test_environments import environment as environment
from test_inference_budget import chat, endpoint
from test_inference_budget import setup as setup

from faraday_compute.aws_inference import AwsFailure
from faraday_compute.environment_checks import MESSAGES
from faraday_compute.inference_budget import BudgetState, ReconcileCharge
from faraday_compute.inference_models import InferenceError


@pytest.mark.parametrize(
    "gate,code", [("budget", "budget_paused"), ("endpoint", "endpoint_paused")]
)
def test_active_gate_change_records_rejection_and_retains_prior_hold(paused, gate, code):
    worker, manifest, calls, _, entered, release = paused
    run = submit(worker, manifest)
    assert entered.wait(3)
    if gate == "budget":
        worker.service.inference.budgets.set_state(
            "workflow", BudgetState(enabled=False, reason="Synthetic active-run check")
        )
    else:
        worker.service.inference.set_enabled("baseline", False)
    release.set()
    report = finished(worker.service, run["id"])
    assert report["status"] == "stopped" and len(calls) == 1
    assert len(report["request_ids"]) == 2
    first, rejected = report["request_evidence"]
    assert first["status"] == "completed" and first["budget"]["held_usd"] == "0.100000"
    assert rejected["status"] == "blocked" and not rejected["ledger_recorded"]
    assert rejected["failure"]["code"] == code and rejected["review_budget"] == "workflow"
    assert rejected["task_id"] == first["task_id"] and rejected["step"] == 2
    assert report["request_issues"][0]["code"] == code
    assert report["request_costs"] == dict(
        held_usd="0.100000",
        recorded_charges_usd="0.000000",
        awaiting_charge_review=1,
        unrecorded_accounting=0,
        provider_verified=False,
    )
    assert report["request_accounting"]["reserved_attempts"] == 1
    assert report["request_accounting"]["not_reserved"] == 1
    assert len(worker.service.inference.requests()) == 1


@pytest.mark.parametrize("kind", ["failure", "aws"])
def test_provider_failure_keeps_safe_diagnostics_and_hold(benchmark, monkeypatch, kind):
    service, manifest, calls, behavior = benchmark
    behavior["kind"] = "failure"
    if kind == "aws":
        from faraday_compute.inference import HTTPCompleter

        class Failed(HTTPCompleter):
            def __call__(self, target, messages):
                calls.append(target.name)
                raise AwsFailure("account")

        monkeypatch.setattr("faraday_compute.inference.HTTPCompleter", Failed)
    report = service.run(manifest["id"], choices())
    record = report["request_evidence"][0]
    code = "aws_account" if kind == "aws" else "response_failed"
    assert len(calls) == 1 and record["status"] == "failed" and record["ledger_recorded"]
    assert record["failure"]["code"] == code
    assert record["failure"]["next_step"] == MESSAGES[code][1]
    assert record["budget"]["held_usd"] == "0.100000"
    assert "provider-secret-canary" not in json.dumps(report)
    assert service.inference.request(record["id"])["failure_code"] == code
    with service.store.connection() as db:
        stored = db.execute(
            "SELECT body FROM environment_benchmarks WHERE id=?", (report["id"],)
        ).fetchone()[0]
    assert "provider-secret-canary" not in stored
    assert not report["request_attempts"][0]["before_reservation"]


def test_crash_unknown_acknowledgement_and_explicit_charge_refresh_evidence(benchmark):
    service, manifest, calls, behavior = benchmark
    behavior["kind"] = "crash"
    with pytest.raises(SystemExit):
        service.run(manifest["id"], choices())
    report = service.reports()[0]
    request = report["request_evidence"][0]
    assert request["status"] == "pending" and request["ledger_recorded"]
    assert report["request_costs"]["held_usd"] == "0.100000"
    service.inference.acknowledge_unknown(request["id"])
    acknowledged = service.report(report["id"])
    assert acknowledged["request_evidence"][0]["status"] == "unknown"
    assert acknowledged["request_costs"]["held_usd"] == "0.100000"
    service.inference.budgets.reconcile(
        request["id"],
        ReconcileCharge(
            charge_usd="0.03",
            expected_revision=0,
            evidence_ref="Synthetic billing evidence",
        ),
    )
    reconciled = service.report(report["id"])
    assert reconciled["request_evidence"][0]["status"] == "unknown"
    assert reconciled["request_costs"]["held_usd"] == "0.000000"
    assert reconciled["request_costs"]["recorded_charges_usd"] == "0.030000"
    assert reconciled["request_costs"]["awaiting_charge_review"] == 0
    assert not reconciled["request_costs"]["provider_verified"]
    assert len(calls) == 1  # Reading and reconciling never retry the model.


def test_missing_historical_ledger_is_not_a_confirmed_rejection(benchmark):
    service, manifest, calls, _ = benchmark
    report = service.new_report(service.plan(manifest["id"], choices()))
    report.pop("request_attempts")  # Historical format.
    report["request_ids"] = [str(uuid.uuid4())]
    service._save(report)
    saved = service.report(report["id"])
    record = saved["request_evidence"][0]
    assert record["status"] == "not_recorded" and record["failure"] is None
    assert saved["request_costs"]["unrecorded_accounting"] == 1
    assert not calls


def test_existing_reservation_wins_over_repeated_attempt_rejection(benchmark):
    service, manifest, calls, _ = benchmark
    report = service.run(manifest["id"], choices(max_cases=1))
    request_id = report["request_ids"][0]
    duplicate = service.new_report(report["plan"])
    duplicate["request_ids"] = [request_id]
    duplicate["request_attempts"] = [{"id": request_id, "before_reservation": True}]
    service._save(duplicate)
    saved = service.report(duplicate["id"])
    assert saved["request_evidence"][0]["status"] == "completed"
    assert saved["request_evidence"][0]["ledger_recorded"]
    assert saved["request_costs"]["held_usd"] == "0.100000"
    assert len(calls) == 2


def test_comparison_costs_use_one_consistent_ledger_snapshot(benchmark, monkeypatch):
    service, manifest, _, _ = benchmark
    report = service.run(manifest["id"], choices(max_cases=1))
    original = service.inference.request
    reads = []

    def read(request_id, db=None):
        value = original(request_id, db)
        reads.append(db)
        if len(reads) == 1:
            service.inference.budgets.reconcile(
                report["request_ids"][1],
                ReconcileCharge(
                    charge_usd="0.02",
                    expected_revision=0,
                    evidence_ref="Concurrent synthetic review",
                ),
            )
        return value

    monkeypatch.setattr(service.inference, "request", read)
    first = service.report(report["id"])
    assert all(db is reads[0] and db is not None for db in reads)
    assert first["request_costs"]["held_usd"] == "0.200000"
    later = service.report(report["id"])
    assert later["request_costs"]["held_usd"] == "0.100000"
    assert later["request_costs"]["recorded_charges_usd"] == "0.020000"


@pytest.mark.parametrize("gate", ["funds", "concurrency"])
def test_budget_gates_have_distinct_codes_without_new_holds(setup, gate):
    service, calls, _ = setup
    if gate == "funds":
        for _ in range(3):
            service.complete(chat())
    else:
        for _ in range(2):
            service._reserve(endpoint(), str(uuid.uuid4()), 10)
    before = service.budgets.get("pilot-budget")
    with pytest.raises(InferenceError) as caught:
        service.complete(chat("two"))
    assert caught.value.code == ("budget_request_allowance" if gate == "funds" else "budget_busy")
    assert caught.value.before_reservation
    assert service.budgets.get("pilot-budget")["held_usd"] == before["held_usd"]
    assert len(calls) == (3 if gate == "funds" else 0)


def test_unknown_exception_details_and_codes_are_not_saved(benchmark, monkeypatch):
    service, manifest, calls, _ = benchmark

    def fail(*args, **kwargs):
        raise InferenceError(500, "body-secret-canary", code="code-secret-canary")

    monkeypatch.setattr(service.inference, "complete", fail)
    report = service.run(manifest["id"], choices())
    assert report["request_evidence"][0]["status"] == "not_recorded"
    assert report["request_issues"][0]["code"] == "request_failed"
    assert "secret-canary" not in json.dumps(report) and not calls
