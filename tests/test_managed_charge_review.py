"""Only observed resources can supply an ARN for the operator's charge review."""

import json
from dataclasses import replace
from decimal import Decimal
from uuid import uuid4

import pytest
from test_managed_holds import finish
from test_managed_runs import managed as managed
from test_managed_sagemaker import ACCOUNT, quota_error, staged
from test_managed_sagemaker import aws_managed as aws_managed
from test_managed_sagemaker import stopped_model as stopped_model
from typer.testing import CliRunner

from faraday_compute import compute_holds
from faraday_compute.cli import app
from faraday_compute.compute_policy import CLOUD_REQUIRED, cloud_only
from faraday_compute.db import DatabaseError
from faraday_compute.managed_charge_review import review_holds
from faraday_compute.source_data import encode, sha
from faraday_compute.store import Conflict, Store


def test_operator_can_match_both_stages_without_writes_or_a_provider(stopped_model, monkeypatch):
    runs, cloud, identifier = stopped_model
    monkeypatch.setenv("FARADAY_DATA_DIR", str(runs.settings.data_dir))
    monkeypatch.setenv("FARADAY_TENANT", runs.settings.tenant)
    before = runs.journal.events(identifier)
    args = ["managed", "review-charges", "--profile", runs.profile.name]
    result = CliRunner().invoke(app, args)
    assert result.exit_code == 0, result.output
    report = json.loads(result.output)
    assert report["held_usd"] == report["finished_held_usd"] == "4.000000"
    assert report["active_held_usd"] == "0.000000"
    assert len(report["items"]) == 2
    training, serving = report["items"]
    prefix = f"arn:aws:sagemaker:us-east-1:{ACCOUNT}:"
    for row in (training, serving):
        assert row["run_id"] == identifier
        assert row["project"] == runs.profile.project
        assert row["status"] == "needs_evidence"
        assert row["job_operation"] == "observed"
        assert row["expected_revision"] == 0 and row["held_usd"] == "2.000000"
        assert "charge_usd" not in row
    assert training["stage"] == "training"
    assert training["lookup_arn"] == f"{prefix}training-job/fc-managed-{identifier}-t"
    assert serving["stage"] == "serving"
    assert serving["lookup_arn"] == f"{prefix}endpoint/fc-managed-{identifier}-s"
    assert "RoleArn" not in result.output and "managed-private-test" not in result.output
    assert before == runs.journal.events(identifier)
    assert not cloud.calls

    runs.journal.reconcile(identifier, "training", Decimal("0.291"), "fixture", 0, "operator")
    remaining = review_holds(runs.settings)
    assert remaining["items"] == [serving]
    assert remaining["held_usd"] == "2.000000"
    runs.journal.reconcile(identifier, "serving", Decimal(0), "fixture", 0, "operator")
    assert review_holds(runs.settings)["items"] == []


def test_review_keeps_unlaunched_holds_and_scopes_profiles_and_tenants(aws_managed):
    runs, _, _, request = aws_managed
    prior = runs.profile.name
    first = runs.submit(request, "test")["id"]
    finish(runs, first)
    runs.profile = runs.profile.model_copy(
        update={"name": "later", "max_reserved_usd": Decimal("1000")}
    )
    for _ in range(102):
        finish(runs, runs.submit(request.model_copy(update={"id": uuid4()}), "test")["id"])
    current = runs.submit(request.model_copy(update={"id": uuid4()}), "test")["id"]
    history = runs.journal.list()
    assert len(history) == 100 and first not in {run["id"] for run in history}
    report = review_holds(runs.settings)
    assert len(report["items"]) == 208
    seen = set()
    cursor = 0
    while True:
        page = compute_holds.read(runs.journal, compute_holds.Query(after=cursor, limit=17))
        assert page.total.count == 208 and page.total.held_usd == report["held_usd"]
        assert not any((item.run_id, item.kind) in seen for item in page.items)
        seen.update((item.run_id, item.kind) for item in page.items)
        if page.next_after is None:
            break
        assert page.next_after > cursor
        cursor = page.next_after
    assert seen == {(r["run_id"], r["stage"]) for r in report["items"]}

    assert report["held_usd"] == "416.000000"
    assert report["finished_held_usd"] == "412.000000"
    assert report["active_held_usd"] == "4.000000"
    for row in report["items"]:
        assert row["status"] == ("active" if row["run_id"] == current else "needs_evidence")
        assert row["job_operation"] == "no_intent" and row["lookup_arn"] is None
    old = review_holds(runs.settings, prior)
    assert len(old["items"]) == 2 and {r["run_id"] for r in old["items"]} == {first}
    other = replace(runs.settings, tenant="other")
    assert review_holds(other)["items"] == []
    with pytest.raises(Conflict, match="Unknown compute profile"):
        review_holds(other, prior)


@pytest.mark.parametrize("rejected", [True, False])
def test_ambiguous_or_rejected_job_never_gets_a_lookup_arn(aws_managed, rejected):
    runs, _, cloud, _ = aws_managed
    run = staged(aws_managed)
    if rejected:
        cloud.create_error = quota_error()
    else:
        cloud.accept_then_timeout = cloud.hidden = True
    runs.controller.tick(run["id"])
    item = review_holds(runs.settings)["items"][0]
    assert item["job_operation"] == ("rejected" if rejected else "intent")
    assert item["lookup_arn"] is None and item["held_usd"] == "2.000000"


def test_changed_receipt_fails_closed_even_with_a_new_operation_digest(stopped_model):
    runs, _, identifier = stopped_model
    with runs.store.connection() as db:
        name = "candidate/Job"
        op = runs.journal.operation(db, identifier, name)
        op.pop("digest")
        op["receipt"]["name"] = "another-endpoint"
        op["digest"] = sha(encode(op))
        db.execute(
            "UPDATE managed_operations SET body=? WHERE run_id=? AND name=?",
            (json.dumps(op), identifier, name),
        )
    with pytest.raises(Conflict, match="receipt"):
        review_holds(runs.settings)


def test_unconfirmed_cleanup_and_non_aws_hold_require_review(managed):
    runs, request = managed
    if cloud_only():
        with pytest.raises(Conflict, match=CLOUD_REQUIRED):
            runs.submit(request, "test")
        assert review_holds(runs.settings)["items"] == []
        return
    check_unconfirmed(runs, request, "2.000000")


def test_unconfirmed_cleanup_without_an_aws_job_requires_review(aws_managed):
    runs, _, cloud, request = aws_managed
    check_unconfirmed(runs, request, "4.000000")
    assert not cloud.calls


def check_unconfirmed(runs, request, amount):
    identifier = runs.submit(request, "test")["id"]
    finish(runs, identifier)
    with runs.store.connection() as db:
        run, _ = runs.journal._row(db, identifier)
        del run["digest"], run["result"]["cleanup_complete"]
        run["digest"] = sha(encode(run))
        db.execute("UPDATE managed_runs SET body=? WHERE id=?", (json.dumps(run), identifier))
    report = review_holds(runs.settings)
    assert report["finished_held_usd"] == report["held_usd"] == amount
    assert {r["status"] for r in report["items"]} == {"needs_cleanup"}
    assert all(r["lookup_arn"] is None for r in report["items"])


def test_read_only_store_cannot_write_or_bootstrap_a_mistyped_directory(settings):
    with pytest.raises(Conflict, match="FARADAY_DATABASE_URL"):
        review_holds(replace(settings, database_url=""))
    missing = settings.data_dir / "missing"
    assert review_holds(replace(settings, data_dir=missing))["items"] == []
    assert not missing.exists()
    with Store(settings, read_only=True).connection() as db:
        with pytest.raises(DatabaseError, match="read-only"):
            db.execute("CREATE TABLE accidental_write (id TEXT)")
        # Postgres itself refuses writes that bypass the connection's own check.
        with pytest.raises(DatabaseError, match="read-only"):
            db.raw.execute("TRUNCATE plans")
    with Store(settings).connection() as db:
        db.execute("INSERT INTO plans VALUES ('writable','draft','{}')")
