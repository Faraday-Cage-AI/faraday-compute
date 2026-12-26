"""Canceled SageMaker stages must not be priced from missing receipts or timed guesses."""

import asyncio
import json
from dataclasses import replace

import pytest
from fastapi.testclient import TestClient
from test_managed_holds import finish
from test_managed_sagemaker import ACCOUNT, error, staged
from test_managed_sagemaker import aws_managed as aws_managed
from test_managed_sagemaker import stopped_model as stopped_model
from test_workspace_mcp import operator, refused, stdio, tool
from typer.testing import CliRunner

from faraday_compute import managed_billing_batch as batch
from faraday_compute.api import create_app
from faraday_compute.cli import app
from faraday_compute.managed_cancellation import review_cancellation
from faraday_compute.store import Conflict


def cancel_allocating(fixture):
    runs, _, cloud, _ = fixture
    identifier = staged(fixture)["id"]
    runs.controller.tick(identifier)
    assert runs.get(identifier)["progress"]["provider_status"] == "allocating"
    runs.stop(identifier, "tester")
    for _ in range(5):
        runs.controller.tick(identifier)
    assert runs.get(identifier)["phase"] == "stopped"
    cloud.calls.clear()
    return identifier


def checks(runs):
    result = batch.review_page(
        runs.journal, batch.Query(profile=runs.profile.name, review_stops=True)
    )
    return {i.kind: i.receipt_check for i in result.items}


def test_early_stop_cli_requires_evidence_bound_to_stage_and_journal(aws_managed, monkeypatch):
    runs, _, cloud, req = aws_managed
    run = runs.submit(req, "test")["id"]
    with pytest.raises(Conflict):
        review_cancellation(runs.settings, run, "training")
    finish(runs, run)
    cloud.calls.clear()
    events = runs.journal.events(run)
    assert checks(runs) == dict(training="before_dispatch", serving="before_dispatch")
    assert all(
        "receipt_check" not in item.model_dump()
        for item in batch.review_page(runs.journal, batch.Query(profile=runs.profile.name)).items
    )
    monkeypatch.setenv("FARADAY_DATA_DIR", str(runs.settings.data_dir))
    monkeypatch.setenv("FARADAY_TENANT", runs.settings.tenant)
    cmd = ["managed", "review-cancellation", run, "serving"]
    cli = CliRunner()
    result = cli.invoke(app, cmd)
    assert result.exit_code == 0, result.output
    preview = json.loads(result.output)
    assert not preview["ledger_changed"] and "approval_sha256" not in preview
    assert preview["held_usd"] == "2.000000"
    assert preview["expected_resource_name"].endswith(run + "-s")
    assert ACCOUNT not in result.output
    evidence = ["--evidence-ref", "payer/review-34"]
    plan = json.loads(cli.invoke(app, cmd + evidence).output)
    approval = ["--confirm-no-charge", plan["approval_sha256"]]
    assert cli.invoke(app, cmd + approval).exit_code != 0
    assert cli.invoke(app, cmd + ["--evidence-ref", "other"] + approval).exit_code != 0
    assert cli.invoke(app, cmd[:-1] + ["training"] + evidence + approval).exit_code != 0
    assert runs.journal.events(run) == events and not cloud.calls
    result = cli.invoke(app, cmd + evidence + approval)
    assert result.exit_code == 0, result.output
    assert json.loads(result.output)["ledger_changed"]
    assert cli.invoke(app, cmd + evidence + approval).exit_code != 0
    assert checks(runs) == {"training": "before_dispatch"}
    assert runs.catalog()["compute_allowance"]["held_usd"] == "2.000000"
    receipt = runs.journal.events(run)[-1]
    assert receipt["action"] == "charge_reconciled" and receipt["detail"]["stage"] == "serving"
    assert plan["approval_sha256"] in receipt["detail"]["evidence_ref"]
    assert not cloud.calls


def test_allocating_stop_never_releases_the_job_or_starts_compute(aws_managed):
    runs, _, cloud, _ = aws_managed
    run = cancel_allocating(aws_managed)
    before = runs.journal.get(run)
    assert checks(runs) == dict(training="missing_training_meter", serving="before_dispatch")
    with pytest.raises(Conflict):
        review_cancellation(runs.settings, run, "training", evidence="payer/verified")
    with pytest.raises(Conflict):
        review_cancellation(replace(runs.settings, tenant="other"), run, "serving")
    with TestClient(create_app(runs.settings)) as client:
        path = "/v1/workspace-budget/aws-billing?review_stops=true&group_by_profile=true"
        assert client.get(path).status_code == 401
        client.headers["Authorization"] = f"Bearer {runs.settings.token}"
        result = client.get(path)
        assert result.status_code == 200
        assert ACCOUNT not in result.text and "TrainingJob" not in result.text
        assert [i["receipt_check"] for i in result.json()["items"]] == [
            "missing_training_meter",
            "before_dispatch",
        ]

    async def exercise(api):
        async with stdio(api, runs.settings) as client:
            args = dict(profile=runs.profile.name, review_stops=True)
            await refused(client, "list_compute_holds", **args)
            result = await tool(client, "list_compute_holds", aws_billing=True, **args)
            assert not result["billing_holds"] and ACCOUNT not in str(result)
            assert [i["receipt_check"] for i in result["items"]] == [
                "missing_training_meter",
                "before_dispatch",
            ]

    with operator(runs.settings) as api:
        asyncio.run(exercise(api))
    assert before == runs.journal.get(run) and not cloud.calls


def test_lost_or_changed_evidence_keeps_the_reservation(aws_managed):
    runs, _, cloud, _ = aws_managed
    run = cancel_allocating(aws_managed)
    preview = review_cancellation(runs.settings, run, "serving", evidence="evidence")
    with runs.store.connection() as db:
        db.execute("DELETE FROM managed_events WHERE action='stop_requested' AND run_id=?", (run,))
    assert checks(runs)["serving"] is None
    with pytest.raises(Conflict):
        review_cancellation(
            runs.settings, run, "serving", evidence="evidence", approval=preview["approval_sha256"]
        )
    assert runs.catalog()["compute_allowance"]["held_usd"] == "4.000000"
    assert not cloud.calls


def test_dispatched_worker_remains_ineligible_even_after_deletion(stopped_model):
    runs, cloud, run = stopped_model
    with pytest.raises(Conflict):
        review_cancellation(runs.settings, run, "serving")
    assert checks(runs) == dict(training=None, serving=None)
    assert not cloud.calls


def stopped_job(fixture, *, denied_stops=None):
    runs, _, cloud, _ = fixture
    identifier = staged(fixture)["id"]
    runs.controller.tick(identifier)
    job = next(
        v for k, v in cloud.objects.items() if isinstance(k, tuple) and k[0] == "training_job"
    )
    runs.stop(identifier, "tester")
    if denied_stops is not None:

        def denied(**kwargs):
            raise error("AccessDenied")

        with denied_stops.context() as patch:
            patch.setattr(cloud, "stop_training_job", denied)
            for _ in range(2):
                runs.controller.tick(identifier)
                assert runs.journal.get(identifier)["phase"] == "attention"
    runs.controller.tick(identifier)
    assert job["TrainingJobStatus"] == "Stopped"
    job["SecondaryStatus"] = "Stopped"
    return identifier, job


def finish_stop(fixture, identifier):
    runs, _, cloud, _ = fixture
    for _ in range(4):
        runs.controller.tick(identifier)
    cloud.calls.clear()
    run = runs.journal.get(identifier)
    assert run["phase"] == "stopped" and run["result"]["cleanup_complete"]
    return run


def test_cleanup_keeps_positive_usage_and_rechecks_only_the_observed_job(aws_managed):
    from faraday_compute.managed_meter import verify_training_meter

    runs, _, cloud, _ = aws_managed
    identifier, job = stopped_job(aws_managed)
    job["ResourceConfig"].update(SelectedInstanceType="ml.g5.xlarge", SelectedInstanceCount=1)
    job["BillableTimeInSeconds"] = 38
    run = finish_stop(aws_managed, identifier)
    assert run["result"]["training_usage"] == dict(instance="ml.g5.xlarge", seconds=38)
    assert runs.get(identifier)["compute_estimates"]["training"]["seconds"] == 38
    assert checks(runs) == dict(training=None, serving="before_dispatch")
    check = verify_training_meter(runs, identifier, run["revision"])
    assert check.status == "usage_verified" and check.billable_seconds == 38
    job["BillableTimeInSeconds"] = 37
    with pytest.raises(Conflict):
        verify_training_meter(runs, identifier, run["revision"])
    assert runs.journal.get(identifier) == run
    assert not any(c[0].startswith(("create_", "delete_", "stop_")) for c in cloud.calls)


def pending_timeline(job):
    from datetime import timedelta

    start = job["CreationTime"]
    pending = start + timedelta(milliseconds=400)
    end = pending + timedelta(milliseconds=25183)
    job["TrainingEndTime"] = end
    job["SecondaryStatusTransitions"] = [
        {"Status": "Starting", "StartTime": start, "EndTime": pending},
        {"Status": "Pending", "StartTime": pending, "EndTime": end},
        {"Status": "Stopped", "StartTime": end, "EndTime": end},
    ]


def test_pending_wait_is_never_a_billable_time_or_a_zero_charge(aws_managed, monkeypatch, tmp_path):
    from test_workspace_mcp import managed_operator_settings

    from faraday_compute.managed_meter import verify_training_meter

    runs, backend, cloud, _ = aws_managed
    identifier, job = stopped_job(aws_managed, denied_stops=monkeypatch)
    pending_timeline(job)
    run = finish_stop(aws_managed, identifier)
    assert checks(runs) == dict(training="missing_training_meter", serving="before_dispatch")
    assert review_cancellation(runs.settings, identifier, "serving")["ledger_changed"] is False
    assert runs.get(identifier)["progress"]["check_interrupted_training"] is True
    assert "training_usage" not in run["result"]
    key = (runs, identifier, run["revision"])
    wait = verify_training_meter(*key)
    assert wait.status == "stopped_pending" and wait.pending_ms == 25183
    assert "billable_seconds" not in wait.model_dump()
    assert "charge" not in str(wait)
    for field, value in (
        ("TrainingTimeInSeconds", 0),
        ("BillableTimeInSeconds", 0),
        ("TrainingStartTime", job["CreationTime"]),
        ("TrainingJobStatus", "Failed"),
        ("SecondaryStatusTransitions", job["SecondaryStatusTransitions"][1:]),
        ("ResourceConfig", {**job["ResourceConfig"], "SelectedInstanceCount": 1}),
        ("WarmPoolStatus", {"Status": "Available"}),
        ("Tags", []),
    ):
        with monkeypatch.context() as update:
            update.setitem(job, field, value)
            with pytest.raises(Conflict):
                verify_training_meter(*key)

    async def exercise(api):
        async with stdio(api, settings) as client:
            item = await tool(client, "training_status", run_id=identifier, verify_aws_usage=True)
            meter = item["training_meter"]
            assert meter["status"] == "stopped_pending" and meter["pending_ms"] == 25183
            assert "billable_seconds" not in meter and ACCOUNT not in str(meter)

    settings = managed_operator_settings(runs.settings, aws_managed, tmp_path, monkeypatch)
    instance = create_app(settings)
    monkeypatch.setattr(backend, "runs", instance.state.managed_runs)
    with operator(settings, active_app=instance) as api:
        asyncio.run(exercise(api))
    assert runs.journal.get(identifier) == run
    assert not any(c[0].startswith(("create_", "delete_", "stop_")) for c in cloud.calls)


@pytest.mark.parametrize("changed", ["intent", "rejection", "history", "cleanup", "usage"])
def test_uncertainty_after_preview_blocks_a_release(aws_managed, changed):
    runs, _, cloud, req = aws_managed
    identifier = runs.submit(req, "test")["id"]
    finish(runs, identifier)
    cloud.calls.clear()
    args = (runs.settings, identifier, "training")
    preview = review_cancellation(*args, evidence="payer/fixture")
    with runs.store.connection() as db:
        if changed in {"intent", "rejection"}:
            name = "training/Job"
            db.execute(
                "INSERT INTO managed_operations VALUES (?,?,?)",
                (identifier, name, json.dumps({"state": changed})),
            )
        elif changed == "history":
            runs.journal.event(
                db, identifier, "operation_intent", "controller", {"name": "training/Job"}
            )
        else:
            from faraday_compute.source_data import encode, sha

            run, _ = runs.journal._row(db, identifier)
            run.pop("digest")
            run["result"].update(
                {"cleanup_complete": False}
                if changed == "cleanup"
                else {"training_usage": {"seconds": 1}}
            )
            run["digest"] = sha(encode(run))
            db.execute("UPDATE managed_runs SET body=? WHERE id=?", (json.dumps(run), identifier))
    with pytest.raises(Conflict):
        review_cancellation(*args, evidence="payer/fixture", approval=preview["approval_sha256"])
    assert runs.catalog()["compute_allowance"]["held_usd"] == "4.000000"
    assert not cloud.calls


def test_missing_meter_on_historical_stop_can_only_read_back_verified_usage(aws_managed):
    from faraday_compute.managed_meter import verify_training_meter

    runs, _, cloud, _ = aws_managed
    identifier, job = stopped_job(aws_managed)
    run = finish_stop(aws_managed, identifier)
    with pytest.raises(Conflict):
        verify_training_meter(runs, identifier, run["revision"])
    job["BillableTimeInSeconds"] = 23
    job["ResourceConfig"].update(SelectedInstanceType="ml.g6.xlarge", SelectedInstanceCount=1)
    meter = verify_training_meter(runs, identifier, run["revision"])
    assert meter.billable_seconds == 23 and meter.instance == "ml.g6.xlarge"
    assert runs.journal.get(identifier) == run
    assert not any(c[0].startswith(("create_", "delete_", "stop_")) for c in cloud.calls)
