"""An operator reviews exact evidence before a single atomic, workspace-scoped write."""

import csv
import gzip
import io
import json
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from datetime import date, timedelta
from decimal import Decimal
from threading import Barrier

import pytest
from test_base_check import approved as approved
from test_base_check import finish, start
from test_checkpoint_comparison import three_checkpoints as three_checkpoints
from test_checkpoint_comparison import update_record
from test_customer_compute import connect
from test_managed_billing_batch import after_close, payer_reply
from test_managed_sagemaker import ACCOUNT
from test_managed_sagemaker import aws_managed as aws_managed
from test_managed_sagemaker import stopped_model as stopped_model
from typer.testing import CliRunner

from faraday_compute import workspace_budget
from faraday_compute.aws_cur import COLUMNS
from faraday_compute.aws_settlement import settle_aws, settle_export
from faraday_compute.checkpoint_comparison import compare_base
from faraday_compute.cli import app
from faraday_compute.db import workspace_schema
from faraday_compute.managed_aws_billing import billing_review
from faraday_compute.managed_billing_batch import billing_batch
from faraday_compute.managed_models import ManagedProfile
from faraday_compute.managed_store import ManagedStore
from faraday_compute.source_data import encode, sha
from faraday_compute.store import Conflict, Store
from faraday_compute.workspaces import WorkspaceDirectory


@pytest.fixture
def bill(three_checkpoints, tmp_path, monkeypatch):
    runs, cloud, a, b, active = three_checkpoints
    after_close(monkeypatch)
    monkeypatch.setenv("FARADAY_DATA_DIR", str(runs.settings.data_dir))
    monkeypatch.setenv("FARADAY_TENANT", runs.settings.tenant)
    entries = [f"{a}:training", f"{a}:serving", f"{b}:training"]
    request = tmp_path / "request.json"
    response = tmp_path / "response.json"
    query = billing_batch(runs.settings, entries, None, None)
    request.write_bytes(encode(query))
    response.write_bytes(encode(payer_reply(query)))
    cloud.calls.clear()
    return runs, entries, request, response, cloud, active


def ledger(runs, entries):
    return (
        runs.list(),
        [runs.journal.events(e[:32]) for e in entries],
        workspace_budget.read(runs.store),
    )


def test_cli_records_only_the_approved_stages_and_preserves_private_evidence(bill):
    runs, entries, request, response, cloud, _ = bill
    before = ledger(runs, entries)
    args = [
        "managed",
        "settle-aws",
        *entries,
        "--request",
        str(request),
        "--response",
        str(response),
    ]
    runner = CliRunner()
    preview = runner.invoke(app, args)
    assert preview.exit_code == 0, preview.output
    plan = json.loads(preview.output)
    assert plan["status"] == "review" and not plan["ledger_changed"]
    assert plan["charge_usd"] == "0.600000" and plan["unblended_usage_usd"] == "0.6000000003"
    assert "--approve-final-charges" in plan["next_step"]
    assert Decimal(plan["hold_minus_charge_usd"]) == Decimal(plan["held_usd"]) - Decimal("0.6")
    assert plan["charge_usd"] in preview.output and plan["response_sha256"] == sha(
        response.read_bytes()
    )
    assert plan["request_sha256"] == sha(request.read_bytes())
    assert before == ledger(runs, entries)
    digest = plan["approval_sha256"]
    assert len(digest) == 64
    assert runner.invoke(app, args + ["--approve-final-charges", "0" * 64]).exit_code
    assert before == ledger(runs, entries)
    record = args + ["--approve-final-charges", digest]
    result = runner.invoke(app, record)
    assert result.exit_code == 0, result.output
    saved = json.loads(result.output)
    assert saved["ledger_changed"] and saved["status"] == "recorded"
    assert saved["approval_sha256"] == digest
    assert all(ACCOUNT not in x and "arn:" not in x for x in [result.output, preview.output])
    assert sum(Decimal(x["held_usd"]) for x in plan["items"]) == Decimal(plan["held_usd"])
    for index, entry in enumerate(entries):
        rid, stage = entry.split(":")
        stage_row = next(c for c in runs.get(rid)["compute"] if c["stage"] == stage)
        assert stage_row["held_usd"] == "0.000000" and stage_row["revision"] == 1
        assert stage_row["recorded_charge_usd"] == f"0.{index + 1}00000"
        [event] = [
            e
            for e in runs.journal.events(rid)
            if e["action"] == "charge_reconciled" and e["detail"]["stage"] == stage
        ]
        assert (
            digest in event["detail"]["evidence_ref"]
            and plan["response_sha256"] in event["detail"]["evidence_ref"]
        )
        assert ACCOUNT not in str(event["detail"])
    assert (
        Decimal(
            next(c for c in runs.get(entries[-1][:32])["compute"] if c["stage"] == "serving")[
                "held_usd"
            ]
        )
        > 0
    )
    after = ledger(runs, entries)
    assert runner.invoke(app, record).exit_code
    assert ledger(runs, entries) == after
    assert not cloud.calls


def test_exact_files_hold_revision_and_run_must_still_match(bill):
    runs, entries, request, response, cloud, active = bill
    args = runs.settings, entries, request, response
    token = settle_aws(*args)["approval_sha256"]
    before = ledger(runs, entries)
    for part in (request, response):
        body = part.read_bytes()
        part.write_bytes(body + b"\n")
        with pytest.raises(Conflict, match="changed"):
            settle_aws(*args, approve_final_charges=token)
        part.write_bytes(body)
    for bad in (entries[::-1], entries[:-1], entries[:1] * 2, [f"{active}:training"]):
        with pytest.raises(Conflict):
            settle_aws(runs.settings, bad, request, response, approve_final_charges=token)
    assert ledger(runs, entries) == before
    update_record(runs, entries[-1][:32], lambda r: r["result"].update(note="rechecked"))
    changed = ledger(runs, entries)
    with pytest.raises(Conflict, match="changed"):
        settle_aws(*args, approve_final_charges=token)
    assert ledger(runs, entries) == changed
    # An independent operator has now settled one entry with other evidence.
    runs.journal.reconcile(entries[0][:32], "training", Decimal("0.51"), "verified", 0, "admin")
    partial = ledger(runs, entries)
    with pytest.raises(Conflict, match="outstanding"):
        settle_aws(*args, approve_final_charges=token)
    assert ledger(runs, entries) == partial and not cloud.calls


def test_incomplete_estimated_or_malformed_files_keep_every_hold(bill):
    runs, entries, request, response, cloud, _ = bill
    args = runs.settings, entries, request, response
    before = ledger(runs, entries)
    token = settle_aws(*args)["approval_sha256"]
    valid = response.read_bytes()
    for case in (
        "estimated",
        "unattributed",
        "empty",
        "mismatch",
        "paginated",
        "malformed",
        "rounded_zero",
        "over_limit",
    ):
        reply = json.loads(valid)
        day = reply["ResultsByTime"][0]
        group = day["Groups"][0]
        if case == "estimated":
            day["Estimated"] = True
        elif case == "unattributed":
            day["Total"] = group["Metrics"]
        elif case == "empty":
            day["Groups"].pop()
        elif case == "mismatch":
            group["Metrics"]["UsageQuantity"]["Amount"] = "12"
        elif case == "paginated":
            reply["NextPageToken"] = "secret-billing-canary"
        elif case == "malformed":
            group["Keys"][0] = "secret-billing-canary"
        elif case == "rounded_zero":
            group["Metrics"]["UnblendedCost"]["Amount"] = "0.00000025"
        else:
            group["Metrics"]["UnblendedCost"]["Amount"] = "1000000.00000001"
        response.write_bytes(encode(reply))
        for approval in [None, token]:
            with pytest.raises(Conflict) as e:
                settle_aws(*args, approve_final_charges=approval)
            assert "canary" not in str(e.value) and ACCOUNT not in str(e.value)
    assert ledger(runs, entries) == before and not cloud.calls


def test_late_failure_rolls_back_both_the_charges_and_events(bill, monkeypatch):
    runs, entries, request, response, cloud, _ = bill
    args = runs.settings, entries, request, response
    token = settle_aws(*args)["approval_sha256"]
    before = ledger(runs, entries)
    calls = []
    write = ManagedStore.reconcile_in

    def fail(self, db, *values):
        write(self, db, *values)
        calls.append(values[0])
        if len(calls) == len(entries):
            raise RuntimeError("private-database-canary")

    monkeypatch.setattr(ManagedStore, "reconcile_in", fail)
    with pytest.raises(Conflict, match="Cannot confirm settlement") as err:
        settle_aws(*args, approve_final_charges=token)
    assert len(calls) == 3 and "canary" not in str(err.value)
    assert ledger(runs, entries) == before and not cloud.calls


def test_simultaneous_approvals_post_each_stage_once(bill):
    runs, entries, request, response, cloud, _ = bill
    args = runs.settings, entries, request, response
    token = settle_aws(*args)["approval_sha256"]
    together = Barrier(2)

    def approve():
        together.wait(timeout=10)
        try:
            return settle_aws(*args, approve_final_charges=token)["status"]
        except Conflict as e:
            assert "outstanding" in str(e)
            return "stale"

    with ThreadPoolExecutor(max_workers=2) as pool:
        workers = [pool.submit(approve) for _ in range(2)]
        assert sorted(t.result(timeout=18) for t in workers) == ["recorded", "stale"]
    events = [
        e
        for rid in {entry[:32] for entry in entries}
        for e in runs.journal.events(rid)
        if e["action"] == "charge_reconciled"
    ]
    assert len(events) == len(entries) and not cloud.calls


def test_single_checkpoint_charge_reaches_comparison_and_budget(approved, tmp_path, monkeypatch):
    runs, cloud, parent = approved
    base = start(runs, parent, "base")
    finish(runs, cloud, base)
    child = start(runs, parent, "checkpoint")
    finish(runs, cloud, child)
    before = compare_base(runs, parent, True)["comparison"]
    assert before["candidate"]["scores"]["serving_charge"]["status"] == "needs_evidence"
    after_close(monkeypatch)
    cloud.calls.clear()
    request = tmp_path / "request.json"
    response = tmp_path / "response.json"
    query = billing_review(runs.settings, child, "serving", None)
    request.write_bytes(encode(query))
    reply = payer_reply(query)
    reply["ResultsByTime"][0]["Groups"][0]["Metrics"]["UnblendedCost"]["Amount"] = "0.1234565"
    response.write_bytes(encode(reply))
    args = runs.settings, [child + ":serving"], request, response
    plan = settle_aws(*args)
    assert plan["charge_usd"] == "0.123457" and plan["unblended_usage_usd"] == "0.1234565"
    settle_aws(*args, approve_final_charges=plan["approval_sha256"])
    after = compare_base(runs, parent, True)["comparison"]
    scores = after["candidate"]["scores"]
    assert scores["serving_charge"]["recorded_charge_usd"] == "0.123457"
    assert Decimal(scores["recorded_usd_per_correct"]) == Decimal("0.123457") / scores["passed"]
    assert after["baseline"] == before["baseline"]
    assert after["difference"]["recorded_usd_per_correct"] is None
    assert workspace_budget.read(runs.store)["usage"]["evaluation"]["recorded_usd"] == "0.123457"
    assert not cloud.calls


class TestNamedOperator:
    @pytest.fixture
    def settings(self, settings):
        self.home = settings
        space = WorkspaceDirectory(settings).create(None, "Customer account")["id"]
        return replace(
            settings,
            tenant=space,
            database_schema=workspace_schema(space),
            data_dir=settings.data_dir / "workspaces" / space,
        )

    @pytest.mark.parametrize("child_settings", [False, True])
    def test_billing_uses_connected_workspace_and_leaves_home_alone(
        self, aws_managed, monkeypatch, tmp_path, request, child_settings
    ):
        runs, _, cloud, _ = aws_managed
        space = runs.settings.tenant
        profile, result = connect(runs, cloud, monkeypatch, tmp_path, space=space)
        assert result.exit_code == 0, result.output
        runs.profile.customer_cloud = ManagedProfile.model_validate_json(
            profile.read_bytes()
        ).customer_cloud
        _, _, rid = request.getfixturevalue("stopped_model")
        after_close(monkeypatch)
        home = Store(self.home)
        before = workspace_budget.read(home)
        cfg = runs.settings if child_settings else self.home
        monkeypatch.setenv("FARADAY_TENANT", cfg.tenant)
        monkeypatch.setenv("FARADAY_DATABASE_SCHEMA", cfg.database_schema)
        monkeypatch.setenv("FARADAY_MANAGED_PROFILE", str(profile))
        monkeypatch.setenv("FARADAY_DATA_DIR", str(cfg.data_dir))
        cli = CliRunner()

        def call(*args):
            res = cli.invoke(app, ["managed", *args])
            assert res.exit_code == 0, res.output
            return json.loads(res.output)

        assert call("review-charges")["tenant"] == space
        query = call("aws-billing", rid, "both")
        entries = [rid + ":training", rid + ":serving"]
        assert query == call("aws-billing-batch", *entries)
        q, r = tmp_path / "request.json", tmp_path / "response.json"
        q.write_bytes(encode(query))
        r.write_bytes(encode(payer_reply(query)))
        preview = ["settle-aws", *entries, "--request", str(q), "--response", str(r)]
        plan = call(*preview)
        assert plan["tenant"] == space
        assert plan["customer_compute"] == runs.profile.customer_cloud.summary()
        assert ACCOUNT not in str(plan)
        approve = [*preview, "--approve-final-charges", plan["approval_sha256"]]
        with monkeypatch.context() as wrong:
            wrong.setenv("FARADAY_DATABASE_SCHEMA", "ws_abababababababab")
            assert cli.invoke(app, ["managed", *approve]).exit_code
        if child_settings:
            with monkeypatch.context() as wrong:
                wrong.setenv("FARADAY_TENANT", self.home.tenant)
                assert cli.invoke(app, ["managed", *approve]).exit_code
        else:
            with monkeypatch.context() as redirected:
                alias = tmp_path / "other"
                alias.mkdir()
                (alias / "workspaces").symlink_to(self.home.data_dir / "workspaces")
                redirected.setenv("FARADAY_DATA_DIR", str(alias))
                assert cli.invoke(app, ["managed", *approve]).exit_code
            with monkeypatch.context() as unbound:
                unbound.delenv("FARADAY_MANAGED_PROFILE")
                assert cli.invoke(app, ["managed", *approve]).exit_code
        assert call(*preview) == plan
        assert call(*approve)["status"] == "recorded"
        assert call("review-charges")["held_usd"] == "0.000000"
        assert workspace_budget.read(home) == before
        assert not (runs.settings.data_dir / "workspaces").exists()
        assert not cloud.calls


@pytest.fixture
def export_files(bill, monkeypatch, tmp_path):
    _, _, _, response, _, _ = bill
    reply = json.loads(response.read_bytes())
    day = reply["ResultsByTime"][0]
    first = date.fromisoformat(day["TimePeriod"]["Start"]).replace(day=1)
    following = (first + timedelta(days=32)).replace(day=1)
    after_close(monkeypatch, 40)
    rows = []
    for index, group in enumerate(day["Groups"]):
        arn, usage = group["Keys"]
        row = dict(
            bill_invoice_id="final-1234",
            bill_bill_type="Anniversary",
            bill_billing_period_start_date=f"{first}T00:00:00Z",
            bill_billing_period_end_date=f"{following}T00:00:00Z",
            line_item_usage_account_id=ACCOUNT,
            line_item_line_item_type="Usage",
            line_item_usage_start_date=day["TimePeriod"]["Start"] + " 00:00:00.000",
            line_item_usage_end_date=day["TimePeriod"]["End"] + " 00:00:00.000",
            line_item_product_code="AmazonSageMaker",
            line_item_usage_type=usage,
            line_item_operation="RunInstance",
            line_item_resource_id=arn,
            line_item_usage_amount=group["Metrics"]["UsageQuantity"]["Amount"],
            line_item_currency_code="USD",
            line_item_unblended_cost=group["Metrics"]["UnblendedCost"]["Amount"],
            pricing_unit="Hrs",
            product_region_code="us-east-1",
            identity_line_item_id=f"line-{index}",
        )
        rows.append(row)
    parts = [tmp_path / f"billing-{n:05}.csv.gz" for n in (1, 2)]
    manifest = tmp_path / "billing-Manifest.json"
    folder = f"s3://billing-bucket/private/billing/data/BILLING_PERIOD={first:%Y-%m}"
    meta = dict(
        executionId="delivery-1",
        exportArn=f"arn:aws:bcm-data-exports:us-east-1:{ACCOUNT}:export/test",
        columns=[{"name": k, "type": "string"} for k in COLUMNS],
        dataFiles=[f"{folder}/{p.name}" for p in parts],
        additionalInfo=dict(rowCount=len(rows)),
    )

    def write():
        manifest.write_bytes(encode(meta))
        for path, group in zip(parts, [rows[:1], rows[1:]], strict=True):
            buf = io.StringIO()
            writer = csv.DictWriter(buf, COLUMNS)
            writer.writeheader()
            writer.writerows(group)
            path.write_bytes(gzip.compress(buf.getvalue().encode(), mtime=0))
        return manifest, parts

    return rows, meta, write


def test_review_cur_delivery_before_posting(bill, export_files):
    runs, entries, _, _, cloud, _ = bill
    rows, meta, write = export_files
    manifest, parts = write()
    before = ledger(runs, entries)
    runner = CliRunner()
    args = [
        "managed",
        "settle-aws-export",
        *entries,
        "--manifest",
        str(manifest),
        "--part",
        str(parts[1]),
        "--part",
        str(parts[0]),
    ]
    check = runner.invoke(app, args)
    assert check.exit_code == 0, check.output
    plan = json.loads(check.output)
    assert not plan["ledger_changed"] and plan["source"] == "aws-cur-2.0"
    assert plan["charge_usd"] == "0.600000" and plan["request_sha256"] == sha(manifest.read_bytes())
    assert (
        ACCOUNT not in check.output
        and "arn:" not in check.output
        and "final-1234" not in check.output
    )
    assert ledger(runs, entries) == before
    approve = [*args, "--approve-final-charges", plan["approval_sha256"]]
    meta["executionId"] = "another"
    write()
    assert runner.invoke(app, approve).exit_code
    meta["executionId"] = "delivery-1"
    rows[0]["identity_line_item_id"] = "changed"
    write()
    assert runner.invoke(app, approve).exit_code
    assert before == ledger(runs, entries)
    rows[0]["identity_line_item_id"] = "line-0"
    write()
    applied = runner.invoke(app, approve)
    assert applied.exit_code == 0, applied.output
    assert json.loads(applied.output)["ledger_changed"]
    assert runner.invoke(app, approve).exit_code
    assert not cloud.calls


def test_cur_refuses_unverified_rows_without_moving_money(bill, export_files):
    runs, entries, _, _, cloud, _ = bill
    rows, meta, write = export_files
    before = ledger(runs, entries)
    original = dict(rows[0])
    for change in (
        {"bill_invoice_id": ""},
        {"bill_invoice_id": "-"},
        {"bill_bill_type": "Refund"},
        {"line_item_usage_account_id": "000000000000"},
        {"product_region_code": "eu-west-1"},
        {"line_item_usage_amount": "900"},
        {"line_item_currency_code": "CAD"},
        {"line_item_unblended_cost": "NaN"},
        {"line_item_line_item_type": "Credit"},
        {"line_item_usage_type": "USE1-Train:ml.g5.48xlarge"},
        {"identity_line_item_id": rows[1]["identity_line_item_id"]},
        {"line_item_resource_id": rows[1]["line_item_resource_id"]},
        {"line_item_usage_end_date": original["line_item_usage_start_date"]},
        {"bill_billing_period_end_date": "2030-02-01T00:00:00Z"},
    ):
        rows[0] = dict(original, **change)
        with pytest.raises(Conflict):
            settle_export(runs.settings, entries, *write())
    rows[0] = original
    manifest, parts = write()
    for selected in ([], parts[:1], [parts[0], parts[0]]):
        with pytest.raises(Conflict):
            settle_export(runs.settings, entries, manifest, selected)
    parts[1].write_bytes(parts[1].read_bytes()[:-8])
    with pytest.raises(Conflict):
        settle_export(runs.settings, entries, manifest, parts)
    meta["additionalInfo"]["rowCount"] += 1
    with pytest.raises(Conflict):
        settle_export(runs.settings, entries, *write())
    assert ledger(runs, entries) == before and not cloud.calls


def test_export_new_delivery_and_decimal_precision(bill, export_files):
    runs, entries, _, _, _, _ = bill
    rows, meta, write = export_files
    prefix = "20261212T050000Z-" + meta["executionId"]
    meta["dataFiles"] = [
        f"{name.rpartition('/')[0]}/{prefix}/{name.rpartition('/')[2]}"
        for name in meta["dataFiles"]
    ]
    for row in rows:
        if ":training-job/" in row["line_item_resource_id"]:
            row["line_item_usage_amount"] = "1.0000000000000000E-1"
        row["line_item_unblended_cost"] = "1.6666666666666666E-2"
    plan = settle_export(runs.settings, entries, *write())
    assert plan["charge_usd"] == "0.050001"
    assert Decimal(plan["unblended_usage_usd"]) == Decimal("0.049999999999999998")
    meta["executionId"] = "unrelated"
    with pytest.raises(Conflict):
        settle_export(runs.settings, entries, *write())
