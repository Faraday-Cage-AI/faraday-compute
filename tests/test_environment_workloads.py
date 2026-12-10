"""Governed workload trials: bounded parallel dispatch, repeat identity and warm-up."""

import copy
import time
from dataclasses import replace
from uuid import uuid4

import pytest
from test_environments import benchmark as benchmark
from test_environments import environment as environment
from test_harbor_rollouts import model_server as model_server

from faraday_compute.environment_checks import ComparisonBlocked
from faraday_compute.environment_metrics import measurements
from faraday_compute.environment_models import EnvironmentBenchmark
from faraday_compute.environment_runs import ComparisonRuns
from faraday_compute.inference_budget import InferenceBudget, ReconcileCharge
from faraday_compute.inference_models import InferenceEndpoint


def until(predicate, timeout=25):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if value := predicate():
            return value
        time.sleep(0.01)
    raise AssertionError("Workflow did not reach the expected state")


def test_plan_binds_every_load_choice_and_counts_warmup_and_repeats(benchmark):
    service, manifest, calls, _ = benchmark
    spec = EnvironmentBenchmark(
        models=["baseline", "candidate"],
        protocol="json_actions",
        max_cases=2,
        repetitions=2,
        concurrency=2,
        warmup_cases=1,
    )
    plan = service.plan(manifest["id"], spec)
    assert plan["maximum_model_requests"] == 20
    assert plan["cases_per_model"] == 5 and plan["measured_cases_per_model"] == 4
    assert plan["unique_tasks_per_model"] == 2
    assert len(plan["batches"]) == 6
    assert plan["budgets"]["workflow"]["reserved_usd"] == "2.00"
    assert any(issue["code"] == "comparison_concurrency" for issue in plan["issues"])
    too_few = service.plan(manifest["id"], spec.model_copy(update={"max_cases": 1}))
    assert any(issue["code"] == "comparison_tasks" for issue in too_few["issues"])
    assert service.plan(manifest["id"], spec)["approval_digest"] == plan["approval_digest"]
    for key, value in {
        "concurrency": 3,
        "repetitions": 1,
        "warmup_cases": 0,
        "seed": 1,
        "deadline_seconds": 10,
    }.items():
        changed = service.plan(manifest["id"], spec.model_copy(update={key: value}))
        assert changed["approval_digest"] != plan["approval_digest"]
    with pytest.raises(ComparisonBlocked):
        service.plan(manifest["id"], spec.model_copy(update={"max_requests": 19}))
    larger = service.plan(
        manifest["id"], spec.model_copy(update={"repetitions": 3, "max_requests": 40})
    )
    assert any(issue["code"] == "budget_allowance" for issue in larger["issues"])
    assert not calls


def test_shared_budget_concurrency_blocks_before_any_request(benchmark):
    service, manifest, calls, _ = benchmark
    service.inference.budgets.create(
        InferenceBudget(
            name="serial",
            project="workflow",
            max_usd="2",
            reserve_per_request_usd="0.1",
            max_concurrency=1,
            approval_ref="Synthetic test allowance",
        )
    )
    endpoint = service.inference.endpoint("baseline")["config"]
    endpoint.update(name="serial", budget="serial")
    endpoint["limits"]["max_concurrency"] = 2
    service.inference.register(InferenceEndpoint.model_validate(endpoint))
    spec = EnvironmentBenchmark(
        models=["serial"], protocol="json_actions", max_cases=2, concurrency=2
    )
    with pytest.raises(ComparisonBlocked) as error:
        service.run(manifest["id"], spec)
    assert error.value.issues[0]["code"] == "comparison_budget_concurrency"
    assert not calls and not service.reports()


def test_harbor_sends_the_approved_seeded_task_and_model_order(model_server):
    service, manifest, state = model_server
    spec = EnvironmentBenchmark(
        models=["baseline", "candidate"], max_cases=2, repetitions=2, seed=1
    )
    tasks = service.artifacts.tasks(manifest["id"], spec.split)[: spec.max_cases]
    by_id = {task["id"]: task for task in tasks}
    plan = service.plan(manifest["id"], spec)
    assert any(batch["task_ids"] != list(by_id) for batch in plan["batches"])
    expected = [
        (batch["model"], task_id)
        for batch in plan["batches"]
        for task_id in batch["task_ids"]
        for _ in range(len(by_id[task_id]["calls"]) + 1)
    ]
    report = service.run(manifest["id"], spec)
    assert report["status"] == "completed"
    actual = [
        (
            call["model"],
            next(task["id"] for task in tasks if task["input"] in call["messages"][0]["content"]),
        )
        for call in state["calls"]
    ]
    assert actual == expected
    assert all(case["harbor_verified"] for case in report["cases"])


@pytest.mark.parametrize("engine", ["recorded", "harbor"])
def test_real_http_repeats_keep_warmup_separate_and_all_charges(model_server, engine):
    service, manifest, state = model_server
    service.settings = replace(service.settings, workflow_engine=engine)
    spec = EnvironmentBenchmark(
        models=["baseline", "candidate"], max_cases=2, repetitions=2, concurrency=2, warmup_cases=1
    )
    report = service.run(manifest["id"], spec)
    assert report["status"] == "completed", report.get("stop_reason")
    assert len(state["calls"]) == len(set(report["request_ids"])) == 20
    assert len(report["cases"]) == 10 and len(report["batches"]) == 6
    assert len({(c["model"], c["batch_id"], c["task_id"]) for c in report["cases"]}) == 10
    assert (
        all(c.get("harbor_verified") is True for c in report["cases"])
        if engine == "harbor"
        else True
    )
    assert sum(e["phase"] == "warmup" for e in report["request_evidence"]) == 4
    before = report["comparison_metrics"]["rows"]
    assert [row["passed"] for row in before] == [4, 0]
    assert all(row["unique_tasks"] == 2 and row["warmup_trials"] == 1 for row in before)
    assert all(row["planned_cases"] == row["rollout_ms"]["samples"] == 4 for row in before)
    assert all(
        row["throughput"]["complete"] and row["throughput"]["trials_per_second"] > 0
        for row in before
    )
    assert all(row["model_cost"]["usd_per_passed_task"] is None for row in before)
    for entry in report["request_evidence"]:
        service.inference.budgets.reconcile(
            entry["id"],
            ReconcileCharge(
                charge_usd="0.01", expected_revision=0, evidence_ref="Synthetic invoice fixture"
            ),
        )
    report = service.report(report["id"])
    rows = report["comparison_metrics"]["rows"]
    assert rows[0]["model_cost"]["usd_per_passed_task"] == "0.025000"  # Warm-up also costs money.
    assert rows[1]["model_cost"]["recorded_charges_usd"] == "0.100000"
    assert rows[1]["model_cost"]["usd_per_passed_task"] is None  # No passing measured trials.
    assert len(state["calls"]) == 20
    with service.store.connection() as db:
        assert db.execute("SELECT COUNT(*) FROM comparison_trace_sources").fetchone()[0] == 20
    corrupt = copy.deepcopy(report)
    measured = [
        c for c in corrupt["cases"] if c["model"] == "baseline" and c["phase"] == "measured"
    ]
    measured[2].update(batch_id=measured[0]["batch_id"], task_id=measured[0]["task_id"])
    assert not measurements(corrupt)["rows"][0]["complete"]
    assert measurements(corrupt)["rows"][0]["model_cost"]["usd_per_passed_task"] is None
    corrupt = copy.deepcopy(report)
    next(b for b in corrupt["batches"] if b["phase"] == "measured")["elapsed_ms"] = None
    assert not all(row["throughput"]["complete"] for row in measurements(corrupt)["rows"])


@pytest.mark.parametrize("engine", ["recorded", "harbor"])
def test_stop_allows_only_the_two_already_authorized_http_calls(model_server, engine):
    service, manifest, state = model_server
    service.settings = replace(service.settings, workflow_engine=engine)
    state["behavior"] = "pause"
    spec = EnvironmentBenchmark(
        models=["baseline"], max_cases=3, concurrency=2, repetitions=2, max_requests=12
    )
    worker = ComparisonRuns(service)
    worker.start()
    try:
        plan = service.plan(manifest["id"], spec)
        run_id = str(uuid4())
        worker.submit(manifest["id"], spec, plan["approval_digest"], run_id, "test-operator")
        until(lambda: len(state["calls"]) == 2)
        assert service.report(run_id)["request_accounting"]["pending"] == 2
        worker.stop(run_id)
        state["release"].set()
        report = until(
            lambda: (
                r if (r := service.report(run_id))["execution"]["state"] == "cancelled" else None
            )
        )
        assert len(state["calls"]) == report["responses_received"] == 2
        assert report["request_accounting"]["completed"] == 2
        assert report["request_costs"]["held_usd"] == "0.200000"
        row = report["comparison_metrics"]["rows"][0]
        assert not row["complete"] and row["pass_rate"] is None
        assert (
            not row["throughput"]["complete"] and row["model_cost"]["usd_per_passed_task"] is None
        )
    finally:
        state["release"].set()
        assert worker.close(timeout=10)


def test_deadline_stops_later_steps_but_retains_inflight_charges(model_server):
    service, manifest, state = model_server
    service.settings = replace(service.settings, workflow_engine="recorded")
    state["behavior"] = "pause"
    spec = EnvironmentBenchmark(models=["baseline"], max_cases=3, concurrency=2, deadline_seconds=1)
    worker = ComparisonRuns(service)
    worker.start()
    try:
        plan = service.plan(manifest["id"], spec)
        run_id = str(uuid4())
        worker.submit(manifest["id"], spec, plan["approval_digest"], run_id, "test-operator")
        until(lambda: len(state["calls"]) == 2)
        time.sleep(1.05)
        state["release"].set()
        report = until(
            lambda: (
                r
                if (r := service.report(run_id))["execution"]["state"]
                not in {"running", "queued", "stopping"}
                else None
            )
        )
        assert report["stop_reason"] == "run_deadline"
        assert len(state["calls"]) == 2 and report["request_costs"]["held_usd"] == "0.200000"
        assert not report["comparison_metrics"]["rows"][0]["throughput"]["complete"]
    finally:
        state["release"].set()
        assert worker.close(timeout=10)
