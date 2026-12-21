"""Exercise the private two-step operator handoff using a disposable ledger and SDK models."""

import json
from copy import deepcopy
from dataclasses import replace
from datetime import date, datetime, timedelta
from decimal import Decimal

import pytest
from botocore.session import Session
from botocore.validate import validate_parameters
from test_managed_sagemaker import ACCOUNT
from test_managed_sagemaker import aws_managed as aws_managed
from test_managed_sagemaker import stopped_model as stopped_model
from typer.testing import CliRunner

from faraday_compute.cli import app
from faraday_compute.managed_aws_billing import GROUPS, Scope, _review, billing_review
from faraday_compute.source_data import sha
from faraday_compute.store import Conflict


def response(query, usage="USE1-Train:ml.g5.xlarge"):
    arn = query["Filter"]["And"][-1]["Dimensions"]["Values"][0]
    group = {
        "Keys": [arn, usage],
        "Metrics": {
            "UnblendedCost": {"Amount": "0.1408000001", "Unit": "USD"},
            "UsageQuantity": {"Amount": "0.1000000000", "Unit": "Hrs"},
        },
    }
    period = query["TimePeriod"]
    start, end = date.fromisoformat(period["Start"]), date.fromisoformat(period["End"])
    rows = []
    while start < end:
        tomorrow = start + timedelta(days=1)
        rows.append(
            {
                "TimePeriod": {"Start": start.isoformat(), "End": tomorrow.isoformat()},
                "Estimated": False,
                "Groups": [] if rows else [group],
            }
        )
        start = tomorrow
    return {"GroupDefinitions": deepcopy(GROUPS), "ResultsByTime": rows}


def test_cli_checks_two_stages_without_writing_or_contacting_aws(
    stopped_model, tmp_path, monkeypatch
):
    runs, cloud, rid = stopped_model
    monkeypatch.setenv("FARADAY_DATA_DIR", str(runs.settings.data_dir))
    monkeypatch.setenv("FARADAY_TENANT", runs.settings.tenant)
    before = runs.journal.events(rid), runs.get(rid)["compute"]
    operation = Session().get_service_model("ce").operation_model("GetCostAndUsageWithResources")
    runner = CliRunner()
    saved = tmp_path / "private.json"
    for stage, resource, suffix, usage in [
        ("training", "training-job", "t", "USE1-Train:ml.g5.xlarge"),
        ("serving", "endpoint", "s", "USE1-Host:ml.g6.xlarge"),
    ]:
        args = ["managed", "aws-billing", rid, stage]
        result = runner.invoke(app, args)
        assert result.exit_code == 0, result.output
        query = json.loads(result.output)
        validate_parameters(query, operation.input_shape)
        assert query["Granularity"] == "DAILY"
        assert query["Metrics"] == ["UnblendedCost", "UsageQuantity"]
        assert query["GroupBy"] == GROUPS
        assert {
            f["Dimensions"]["Key"]: f["Dimensions"]["Values"] for f in query["Filter"]["And"]
        } == {
            "LINKED_ACCOUNT": [ACCOUNT],
            "SERVICE": ["Amazon SageMaker"],
            "REGION": ["us-east-1"],
            "RESOURCE_ID": [
                f"arn:aws:sagemaker:us-east-1:{ACCOUNT}:{resource}/fc-managed-{rid}-{suffix}"
            ],
            "RECORD_TYPE": ["Usage"],
        }
        assert "RoleArn" not in result.output and "managed-private-test" not in result.output
        reply = response(query, usage)
        if stage == "serving":
            # The synthetic endpoint only lives for a fraction of a second.
            group = reply["ResultsByTime"][0]["Groups"][0]
            group["Metrics"]["UsageQuantity"]["Amount"] = "0.0000100000"
        validate_parameters(reply, operation.output_shape)
        saved.write_text(json.dumps(reply))
        check = runner.invoke(app, args + ["--response", str(saved)])
        assert check.exit_code == 0, check.output
        report = json.loads(check.output)
        assert report["run_id"] == rid and report["stage"] == stage
        assert report["status"] == (
            "partial" if stage == "serving" and len(reply["ResultsByTime"]) > 1 else "estimated"
        )
        assert report["estimated"] and report["expected_revision"] == 0
        assert report["unblended_usage_usd"] == "0.1408000001"
        assert report["response_sha256"] == sha(saved.read_bytes())
        assert report["ledger_changed"] is False and report["includes_credits"] is False
        assert ACCOUNT not in check.output and "arn:" not in check.output
    assert before == (runs.journal.events(rid), runs.get(rid)["compute"])
    assert not cloud.calls
    with pytest.raises(Conflict, match="mismatched"):
        billing_review(runs.settings, rid, "training", saved)
    runs.journal.reconcile(rid, "serving", Decimal("0.1"), "fixture", 0, "operator")
    with pytest.raises(Conflict, match="outstanding"):
        billing_review(runs.settings, rid, "serving", saved)
    with pytest.raises(Conflict):
        billing_review(replace(runs.settings, tenant="elsewhere"), rid, "training", None)


def test_active_and_never_dispatched_runs_get_no_query(aws_managed):
    runs, _, cloud, request = aws_managed
    rid = runs.submit(request, "test")["id"]
    with pytest.raises(Conflict, match="shutdown"):
        billing_review(runs.settings, rid, "training", None)
    runs.stop(rid, "test")
    runs.controller.tick(rid)
    with pytest.raises(Conflict, match="observed"):
        billing_review(runs.settings, rid, "training", None)
    assert not cloud.calls


def example():
    rid = "a" * 32
    arn = f"arn:aws:sagemaker:us-east-1:{ACCOUNT}:training-job/fc-managed-{rid}-t"
    return Scope(
        rid, "training", arn, "ml.g5.xlarge", date(2026, 12, 10), date(2026, 12, 11), 360, 0
    )


def inspect(scope, result):
    return _review(scope, json.dumps(result).encode(), date(2026, 12, 16))


def test_usage_and_cost_across_utc_midnight_preserve_precision():
    scope = example()
    reply = response(scope.query())
    first = reply["ResultsByTime"][0]
    second = deepcopy(first)
    second["TimePeriod"] = {"Start": "2026-12-11", "End": "2026-12-12"}
    reply["ResultsByTime"].append(second)
    scope = replace(scope, end=date(2026, 12, 12), training_seconds=720)
    report = inspect(scope, reply)
    assert report["status"] == "review"
    assert report["usage_hours"] == "0.2000000000"
    assert report["unblended_usage_usd"] == "0.2816000002"
    first["Estimated"] = True
    assert inspect(scope, reply)["status"] == "estimated"
    first["Estimated"] = False
    second["Groups"] = []
    assert inspect(scope, reply)["status"] == "usage_mismatch"
    first["Groups"] = []
    missing = inspect(scope, reply)
    assert missing["status"] == "missing" and missing["unblended_usage_usd"] is None


@pytest.mark.parametrize(
    "change",
    [
        lambda v, r, g: v.update(NextPageToken="more"),
        lambda v, r, g: v.update(NextToken="more"),
        lambda v, r, g: v.update(NextPageToken=""),
        lambda v, r, g: g.update(Keys=dict.fromkeys(g["Keys"])),
        lambda v, r, g: g["Keys"].__setitem__(1, "USW2-Train:ml.g5.xlarge"),
        lambda v, r, g: v["GroupDefinitions"].reverse(),
        lambda v, r, g: r.update(Estimated="false"),
        lambda v, r, g: r["TimePeriod"].update(End="2026-12-12"),
        lambda v, r, g: r["Groups"].append(g),
        lambda v, r, g: g["Keys"].__setitem__(0, ""),
        lambda v, r, g: g["Keys"].__setitem__(0, g["Keys"][0].replace(ACCOUNT, "999999999999")),
        lambda v, r, g: g["Keys"].__setitem__(1, "USE1-Host:ml.g5.xlarge"),
        lambda v, r, g: g["Keys"].__setitem__(1, "USE1-Train:ml.g6.xlarge"),
        lambda v, r, g: g["Metrics"]["UnblendedCost"].update(Unit="EUR"),
        lambda v, r, g: g["Metrics"]["UsageQuantity"].update(Unit="Seconds"),
        lambda v, r, g: g["Metrics"]["UnblendedCost"].update(Amount="-0.1"),
        lambda v, r, g: g["Metrics"]["UnblendedCost"].update(Amount="0"),
        lambda v, r, g: g["Metrics"]["UsageQuantity"].update(Amount="NaN"),
    ],
)
def test_ambiguous_or_unrelated_billing_data_rejected(change):
    scope = example()
    reply = response(scope.query())
    row = reply["ResultsByTime"][0]
    change(reply, row, row["Groups"][0])
    with pytest.raises(ValueError):
        inspect(scope, reply)


def test_older_holds_require_archived_files_and_bad_files_never_echo(monkeypatch, tmp_path):
    from faraday_compute import managed_aws_billing as billing

    class Clock(datetime):
        @classmethod
        def now(cls, tz):
            return cls(2026, 12, 25, tzinfo=tz)

    monkeypatch.setattr(billing, "datetime", Clock)
    scope = example()
    monkeypatch.setattr(billing, "_scope", lambda *_: scope)
    with pytest.raises(Conflict, match="archived"):
        billing_review(None, scope.run_id, scope.stage, None)
    path = tmp_path / "private.json"
    path.write_text(json.dumps(response(scope.query())))
    assert billing_review(None, scope.run_id, scope.stage, path)["status"] == "review"
    link = tmp_path / "private-link.json"
    link.symlink_to(path)
    with pytest.raises(Conflict):
        billing_review(None, scope.run_id, scope.stage, link)
    for raw in [b'{"secret":"private","secret":"again"}', b"x" * 1048577, b"null"]:
        path.write_bytes(raw)
        with pytest.raises(Conflict, match="Keep the hold") as failure:
            billing_review(None, scope.run_id, scope.stage, path)
        assert "secret" not in str(failure.value)
    scope = replace(scope, end=date(2026, 12, 27))
    with pytest.raises(Conflict, match="Invalid billing window"):
        billing_review(None, scope.run_id, scope.stage, path)


def test_serving_requires_evidence_over_full_window():
    scope = example()
    scope = replace(
        scope,
        stage="serving",
        arn=scope.arn.replace("training-job/", "endpoint/").replace("-t", "-s"),
        training_seconds=None,
        serving_window_seconds=360,
        end=date(2026, 12, 12),
    )
    result = response(scope.query(), "USE1-Host:ml.g5.xlarge")
    report = inspect(scope, result)
    assert report["status"] == "partial"
    assert report["days_without_usage"] == ["2026-12-11"]
    assert inspect(replace(scope, serving_window_seconds=60), result)["status"] == "usage_mismatch"
    a, b = result["ResultsByTime"]
    b["Groups"] = deepcopy(a["Groups"])
    assert inspect(replace(scope, serving_window_seconds=720), result)["status"] == "review"
