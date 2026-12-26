"""Exercise multi-run billing without a payer or cloud writes."""

import asyncio
import json
from copy import deepcopy
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from uuid import uuid4

import pytest
from botocore.session import Session
from botocore.validate import validate_parameters
from fastapi.testclient import TestClient
from test_checkpoint_comparison import second
from test_checkpoint_comparison import three_checkpoints as three_checkpoints
from test_managed_aws_billing import response
from test_managed_sagemaker import ACCOUNT
from test_managed_sagemaker import aws_managed as aws_managed
from test_managed_sagemaker import stopped_model as stopped_model
from test_workspace_mcp import operator, refused, stdio, tool
from typer.testing import CliRunner

from faraday_compute import managed_billing_batch as batch
from faraday_compute.api import create_app
from faraday_compute.cli import app
from faraday_compute.db import Connection
from faraday_compute.managed_store import ManagedStore
from faraday_compute.source_data import encode, sha
from faraday_compute.store import Conflict

PATH = "/v1/workspace-budget/aws-billing"


def after_close(monkeypatch, days=2):
    today = datetime.now(UTC).date() + timedelta(days=days)
    monkeypatch.setattr(batch, "_today", lambda: today)


def payer_reply(query):
    reply = response(query)
    groups = reply["ResultsByTime"][0]["Groups"]
    template = groups.pop()
    for index, arn in enumerate(query["Filter"]["And"][-1]["Dimensions"]["Values"]):
        group = deepcopy(template)
        group["Keys"][0] = arn
        group["Metrics"]["UnblendedCost"]["Amount"] = f"0.{index + 1}000000001"
        if ":endpoint/" in arn:
            group["Keys"][1] = "USE1-Host:ml.g6.xlarge"
            group["Metrics"]["UsageQuantity"]["Amount"] = "0.0000100000"
        groups.insert(0, group)
    return reply


def test_operator_review_separates_same_day_resources_and_keeps_the_holds(
    three_checkpoints, monkeypatch, tmp_path
):
    runs, cloud, a, b, active = three_checkpoints
    after_close(monkeypatch)
    monkeypatch.setenv("FARADAY_DATA_DIR", str(runs.settings.data_dir))
    monkeypatch.setenv("FARADAY_TENANT", runs.settings.tenant)
    before = runs.list()
    entries = [f"{a}:training", f"{b}:training", f"{a}:serving", f"{b}:serving"]
    args = ["managed", "aws-billing-batch", *entries]
    runner = CliRunner()
    result = runner.invoke(app, args)
    assert result.exit_code == 0, result.output
    query = json.loads(result.output)
    request = tmp_path / "request.json"
    request.write_text(result.output)
    reply = payer_reply(query)
    operation = Session().get_service_model("ce").operation_model("GetCostAndUsageWithResources")
    validate_parameters(query, operation.input_shape)
    validate_parameters(reply, operation.output_shape)
    assert len(query["Filter"]["And"][-1]["Dimensions"]["Values"]) == 4
    saved = tmp_path / "response.json"
    saved.write_bytes(encode(reply))
    review = args + ["--request", str(request), "--response", str(saved)]
    checked = runner.invoke(app, review)
    assert checked.exit_code == 0, checked.output
    assert ACCOUNT not in checked.output and "arn:" not in checked.output
    report = json.loads(checked.output)
    assert report["status"] == "review"
    assert report["unblended_usage_usd"] == "1.0000000004"
    assert [f"{i['run_id']}:{i['stage']}" for i in report["items"]] == entries
    assert [i["unblended_usage_usd"] for i in report["items"]] == [
        f"0.{n}000000001" for n in range(1, 5)
    ]
    assert report["query_sha256"] == sha(encode(query))
    assert report["response_sha256"] == sha(saved.read_bytes())
    assert not report["ledger_changed"] and not report["includes_credits"]
    row = reply["ResultsByTime"][0]
    row["Estimated"] = True
    saved.write_bytes(encode(reply))
    estimate = batch.billing_batch(runs.settings, entries, request, saved)
    assert estimate["status"] == "incomplete" and estimate["unblended_usage_usd"] is None
    row["Estimated"] = False
    row["Groups"].pop()
    saved.write_bytes(encode(reply))
    partial = batch.billing_batch(runs.settings, entries, request, saved)
    assert partial["items"][0]["status"] == "missing"
    assert partial["items"][1]["status"] == "review"
    assert partial["status"] == "incomplete" and partial["unblended_usage_usd"] is None
    row["Groups"][0]["Keys"][0] = f"arn:canary-{active}"
    saved.write_bytes(encode(reply))
    rejected = runner.invoke(app, review)
    assert rejected.exit_code and "mismatched" in rejected.output
    assert "canary" not in rejected.output and ACCOUNT not in rejected.output
    saved.write_bytes(encode(payer_reply(query)))
    request.write_bytes(encode({**query, "Filter": {}}))
    with pytest.raises(Conflict, match="mismatched"):
        batch.billing_batch(runs.settings, entries, request, saved)
    with pytest.raises(Conflict, match="both"):
        batch.billing_batch(runs.settings, entries, None, saved)
    with pytest.raises(Conflict, match="shutdown"):
        batch.billing_batch(runs.settings, [*entries, f"{active}:training"], None, None)
    assert before == runs.list() and not cloud.calls
    runs.journal.reconcile(a, "training", Decimal("0.100001"), "fixture", 0, "operator")
    with pytest.raises(Conflict, match="outstanding"):
        batch.billing_batch(runs.settings, entries, None, None)


def test_closed_days_and_paged_eligibility_in_the_api_and_mcp(three_checkpoints, monkeypatch):
    runs, cloud, a, b, active = three_checkpoints
    profile = runs.profile.name
    before = runs.list()
    with TestClient(create_app(runs.settings)) as api:
        assert api.get(PATH, params={"profile": profile}).status_code == 401
        api.headers["Authorization"] = f"Bearer {runs.settings.token}"
        assert api.get(PATH).status_code == 422
        assert api.get(PATH, params={"profile": profile, "tenant": "other"}).status_code == 422
        data = api.get(PATH, params={"profile": profile})
        assert "arn:" not in data.text and ACCOUNT not in data.text and "instance" not in data.text
        assert [i["billing_status"] for i in data.json()["items"]] == ["today"] * 4 + [
            "pending"
        ] * 2
        after_close(monkeypatch, 16)
        archived = api.get(PATH, params={"profile": profile}).json()
        assert archived["items"][0]["billing_status"] == "archived"
        with pytest.raises(Conflict, match="archived"):
            batch.billing_batch(runs.settings, [a + ":training", b + ":training"], None, None)

    after_close(monkeypatch)

    async def exercise(api):
        async with stdio(api, runs.settings) as client:
            await refused(client, "list_compute_holds", aws_billing=True)
            args = dict(aws_billing=True, profile=profile, limit=3)
            first = await tool(client, "list_compute_holds", **args)
            assert first["billing_holds"] == [a + ":training", a + ":serving", b + ":training"]
            second = await tool(client, "list_compute_holds", after=first["next_after"], **args)
            assert second["billing_holds"] == [b + ":serving"]
            assert second["items"][-1]["run_id"] == active
            assert "arn:" not in json.dumps(first)
            assert "billing_holds" not in await tool(client, "list_compute_holds", profile=profile)

    with operator(runs.settings) as api:
        asyncio.run(exercise(api))
    assert before == runs.list() and not cloud.calls


def test_review_reads_only_this_page_in_constant_queries(three_checkpoints, monkeypatch):
    runs, cloud, a, b, active = three_checkpoints
    other = ManagedStore(runs.store, "other")
    after_close(monkeypatch)
    queries = []
    execute = Connection.execute

    def capture(db, sql, params=None):
        if sql.lstrip().startswith("SELECT"):
            queries.append((sql, params))
        return execute(db, sql, params)

    monkeypatch.setattr(Connection, "execute", capture)
    first = batch.review_page(runs.journal, batch.Query(group_by_profile=True, limit=1))
    assert [i.entry for i in first.items] == [a + ":training"]
    assert first.next_after and first.total.count == 6
    count = len(queries)
    assert count <= 4
    assert all(b not in params and active not in params for _, params in queries)
    assert [p for sql, p in queries if "managed_operations" in sql] == [
        (runs.journal.tenant, a, "training/Job")
    ]
    queries.clear()
    page = batch.review_page(runs.journal, batch.Query(group_by_profile=True, limit=50))
    assert [i.billing_status for i in page.items] == ["ready"] * 4 + ["pending"] * 2
    assert len(queries) == count
    assert all(active not in p for sql, p in queries if "managed_operations" in sql)
    queries.clear()
    assert not batch.review_page(other, batch.Query(group_by_profile=True)).items
    assert len(queries) == 1 and not cloud.calls


def test_batch_checks_each_binding_and_isolates_an_invalid_job(three_checkpoints, monkeypatch):
    runs, cloud, a, b, _ = three_checkpoints
    after_close(monkeypatch)
    query = batch.Query(group_by_profile=True, status="needs_evidence")
    with runs.store.connection() as db:
        # A valid operation for the wrong run must never qualify its neighbor.
        source = runs.journal.operation(db, a, "candidate/Job")
        db.execute(
            "UPDATE managed_operations SET body=? WHERE run_id=? AND name='candidate/Job'",
            (json.dumps(source), b),
        )
    page = batch.review_page(runs.journal, query)
    assert [i.billing_status for i in page.items] == ["ready"] * 3 + ["check_receipt"]
    assert page.billing_groups()[0]["billing_holds"] == [
        a + ":training",
        a + ":serving",
        b + ":training",
    ]
    with runs.store.connection() as db:
        run, _ = runs.journal._row(db, b)
        run.pop("digest")
        run["profile_digest"] = "0" * 64
        run["digest"] = sha(encode(run))
        db.execute("UPDATE managed_runs SET body=? WHERE id=?", (json.dumps(run), b))
    # A later run using the same profile must still check its own digest.
    first = batch.review_page(runs.journal, query.model_copy(update={"limit": 2}))
    assert [i.run_id for i in first.items] == [a, a]
    with pytest.raises(Conflict, match="Cannot check AWS billing"):
        batch.review_page(runs.journal, query)
    assert not cloud.calls


def test_grouped_review_keeps_retired_profiles_separate(aws_managed, stopped_model, monkeypatch):
    runs, cloud, a = stopped_model
    prior = runs.profile
    runs.profile = prior.model_copy(update={"name": "newer"})
    b = second(aws_managed, monkeypatch)
    runs.stop(b, "tester")
    runs.controller.tick(b)
    # The serving reservation stays pending until the simulated endpoint disappears.
    pending = batch.review_page(runs.journal, batch.Query(group_by_profile=True))
    assert [i.billing_status for i in pending.items if i.run_id == b] == ["pending"] * 2
    cloud.objects.pop(next(k for k in cloud.objects if isinstance(k, tuple) and k[0] == "endpoint"))
    for _ in range(5):
        runs.controller.tick(b)
    assert runs.get(b)["phase"] == "stopped"
    runs.profile = prior.model_copy(update={"name": "empty"})
    cloud.calls.clear()
    after_close(monkeypatch)
    before = runs.list()
    params = {"group_by_profile": "true"}
    with TestClient(create_app(runs.settings)) as api:
        assert api.get(PATH, params=params).status_code == 401
        api.headers["Authorization"] = f"Bearer {runs.settings.token}"
        assert api.get(PATH, params={**params, "profile": prior.name}).status_code == 422
        assert api.get(PATH, params={"group_by_profile": "false"}).status_code == 422
        assert api.get(PATH, params={**params, "project": "missing"}).json()["items"] == []
        data = api.get(PATH, params={**params, "project": prior.project})
        assert data.status_code == 200
        assert "arn:" not in data.text and ACCOUNT not in data.text
        assert data.json()["profile"] is None
        assert [i["profile"] for i in data.json()["items"]] == [prior.name] * 2 + ["newer"] * 2
        assert data.json()["total"] == {"count": 4, "held_usd": "8.000000"}
        partial = data.json()
        partial["items"].pop()
        assert not batch.Page.model_validate(partial).matches_window(0)
        assert batch.Page.model_validate(partial).matches_window(1)
        partial["items"][0]["held_usd"] = "8.000001"
        assert not batch.Page.model_validate(partial).matches_window(1)
        for change in ({"profile": "other"}, {"project": "other"}, {"kind": "training"}):
            broken = data.json()
            broken["items"][1].update(change)
            with pytest.raises(ValueError):
                batch.Page.model_validate(broken)

    async def exercise(api):
        async with stdio(api, runs.settings) as client:
            args = dict(group_by_profile=True, aws_billing=True, limit=3, status="needs_evidence")
            await refused(client, "list_compute_holds", group_by_profile=True)
            await refused(client, "list_compute_holds", **args, profile=prior.name)
            page = await tool(client, "list_compute_holds", **args)
            assert "billing_holds" not in page
            assert page["billing_groups"] == [
                dict(
                    profile=prior.name,
                    project=prior.project,
                    stages=2,
                    eligible_held_usd="4.000000",
                    billing_holds=[a + ":training", a + ":serving"],
                ),
                dict(
                    profile="newer",
                    project=prior.project,
                    stages=1,
                    eligible_held_usd="2.000000",
                    billing_holds=[b + ":training"],
                ),
            ]
            tail = await tool(client, "list_compute_holds", **args, after=page["next_after"])
            assert tail["next_after"] is None
            assert tail["billing_groups"] == [
                dict(
                    profile="newer",
                    project=prior.project,
                    stages=1,
                    eligible_held_usd="2.000000",
                    billing_holds=[b + ":serving"],
                )
            ]
            assert "arn:" not in json.dumps(page)

    with operator(runs.settings) as api:
        asyncio.run(exercise(api))
    assert before == runs.list() and not cloud.calls


def test_batch_rejects_ambiguous_entries_and_cross_profile_selection(
    aws_managed, stopped_model, monkeypatch
):
    runs, cloud, rid = stopped_model
    after_close(monkeypatch)
    good = [rid + ":training", rid + ":serving"]
    for entries in [
        good[:1],
        [good[0]] * 2,
        [*good, rid + ":both"],
        [*good, "bad:training"],
        good * 26,
    ]:
        with pytest.raises(Conflict, match="distinct"):
            batch.billing_batch(runs.settings, entries, None, None)
    with pytest.raises(Conflict):
        batch.billing_batch(replace(runs.settings, tenant="another"), good, None, None)
    runs.profile = runs.profile.model_copy(update={"name": "another"})
    other = runs.submit(aws_managed[3].model_copy(update={"id": uuid4()}), "test")["id"]
    runs.stop(other, "test")
    runs.controller.tick(other)
    page = batch.review_page(runs.journal, batch.Query(profile="another"))
    assert [i.billing_status for i in page.items] == ["check_receipt"] * 2
    with pytest.raises(Conflict, match="same saved"):
        batch.billing_batch(runs.settings, [good[0], other + ":training"], None, None)
    assert not cloud.calls
