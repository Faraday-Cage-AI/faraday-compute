"""Private, expiring funding for an ungraded checkpoint. No AWS requests."""

import asyncio
import json
import time
from decimal import Decimal

import pytest
from test_base_check import cap, failed_endpoint, review
from test_managed_sagemaker import aws_managed as aws_managed
from test_managed_sagemaker import evaluating
from test_workspace_mcp import approval, operator, refused, stdio, tool
from typer.testing import CliRunner

from faraday_compute import api, managed_cli
from faraday_compute import evaluation_funding as funding
from faraday_compute.managed_serving import SavedServing
from faraday_compute.store import Conflict


@pytest.fixture
def limited(aws_managed):
    runs, _, _, _ = aws_managed
    runs.profile.max_reserved_usd = Decimal("4.01")
    runs, cloud, parent = failed_endpoint(aws_managed)
    quote = SavedServing(runs).quote_evaluation(parent, "checkpoint", 900, include_blocked=True)
    assert quote["launch_blocked"]["reason"] == "compute"
    return runs, cloud, parent, int(time.time()) + 900


def issue(runs, parent, expires):
    args = runs.journal, runs.profile, parent, 900, expires
    plan = funding.fund(*args)
    assert not plan["approved"] and not plan["reserved"]
    assert Decimal(plan["additional_usd"]) == Decimal(plan["hold_usd"]) - Decimal("0.01")
    assert Decimal(plan["evaluation_limit_usd"]) == Decimal(plan["hold_usd"]) + 4
    return funding.fund(*args, plan["approval_sha256"])


def test_operator_mcp_and_worker(limited, settings, aws_managed, monkeypatch):
    runs, cloud, parent, expires = limited
    monkeypatch.setattr(managed_cli, "_operator_ledger", lambda: (runs.settings, runs.profile))
    runner = CliRunner()
    args = ["fund-recheck", parent, "--serving-seconds", "900", "--expires-at", str(expires)]
    before = runs.journal.events(parent)
    preview = runner.invoke(managed_cli.managed, args)
    assert preview.exit_code == 0, preview.output
    plan = json.loads(preview.stdout)
    assert not plan["approved"] and not plan["reserved"] and not cloud.calls
    assert runner.invoke(managed_cli.managed, args + ["--approve", "a" * 64]).exit_code != 0
    assert runs.journal.events(parent) == before
    approved = args + ["--approve", plan["approval_sha256"]]
    applied = runner.invoke(managed_cli.managed, approved)
    assert applied.exit_code == 0, applied.output
    assert json.loads(applied.stdout) == {**plan, "approved": True}
    assert runner.invoke(managed_cli.managed, approved).exit_code != 0
    assert not cloud.calls and len(runs.list()["items"]) == 1
    assert runs.journal.events(parent)[-1]["action"] == funding.APPROVED
    pin = runs.profile_sha256()
    monkeypatch.setattr(api, "ManagedRuns", lambda *args: runs)
    monkeypatch.setattr(api, "ManagedController", lambda *args: runs.controller)
    monkeypatch.setattr(runs.controller, "start", lambda: None)
    monkeypatch.setattr(runs.controller, "close", lambda: None)
    with operator(settings) as http:

        async def exercise():
            opts = dict(run_id=parent, target="checkpoint", expected_profile_sha256=pin)
            async with stdio(http, settings, max_hold="0.01") as small:
                no = await tool(small, "quote_recheck", **opts, serving_seconds=900)
                assert no["inspect_only"] and "approval_digest" not in no
            async with stdio(http, settings, max_hold=plan["hold_usd"]) as client:
                for seconds in (899, 901):
                    blocked = await tool(client, "quote_recheck", **opts, serving_seconds=seconds)
                    assert blocked["action"] == "blocked"
                await refused(client, "quote_recheck", run_id=parent, target="base")
                await refused(client, "quote_serving", run_id=parent)
                q = await tool(client, "quote_recheck", **opts, serving_seconds=900)
                assert q["total_hold_usd"] == plan["hold_usd"]
                assert q["action"] == "evaluate_only" and q["serving_requests"] == 0
                await refused(client, "start_recheck", **approval(q, approved=False))
                assert len(runs.list()["items"]) == 1 and not cloud.calls
                child = await tool(client, "start_recheck", **approval(q))
                await refused(client, "start_recheck", **approval(q))
                return child["id"]

        key = asyncio.run(exercise())
    event = runs.journal.events(parent)[-1]
    assert event["action"] == funding.USED and event["detail"]["evaluation_id"] == key
    assert runs.profile_sha256() == pin
    assert runs.journal.get(key)["compute"][0]["held_usd"] == plan["hold_usd"]
    _, endpoint = evaluating(aws_managed, monkeypatch, prepared=(runs.journal.get(key), None))
    runs.controller.tick(key)
    assert runs.get(key)["phase"] == "stopping"
    runs.controller.tick(key)
    cloud.objects.pop(endpoint)
    for _ in range(5):
        runs.controller.tick(key)
    assert runs.get(key)["phase"] == "stopped"
    assert not any(op == "create_training_job" for op, _ in cloud.calls)
    assert runs.catalog()["compute_allowance"]["limit_usd"] == plan["evaluation_limit_usd"]
    runs.journal.reconcile(key, "serving", Decimal("0.10"), "fixture", 0, "admin")
    balance = runs.catalog()["compute_allowance"]
    assert balance["available_usd"] == "0.000000" and balance["limit_usd"] == "4.100000"
    assert runner.invoke(managed_cli.managed, args).exit_code == 0
    with pytest.raises(Conflict):
        review(runs, parent, "checkpoint")
    assert runner.invoke(managed_cli.managed, approved).exit_code != 0
    runs.journal.reconcile(key, "serving", Decimal("0"), "correction", 1, "admin")
    balance = runs.catalog()["compute_allowance"]
    assert balance["limit_usd"] == "4.010000" and balance["available_usd"] == "0.010000"


@pytest.mark.parametrize("change", ["expired", "month", "project", "ledger", "stop"])
def test_approval_stays_bound_to_scope(limited, monkeypatch, change):
    runs, cloud, parent, expires = limited
    issue(runs, parent, expires)
    saved = SavedServing(runs)
    body = review(runs, parent, "checkpoint")
    if change == "expired":
        monkeypatch.setattr(funding, "time", type("Clock", (), {"time": lambda: expires}))
    elif change == "ledger":
        runs.journal.reconcile(parent, "training", Decimal("1.99"), "fixture", 0, "admin")
    elif change == "month":
        cap(runs, Decimal("0.01"))
    elif change == "project":
        cap(runs, Decimal("5"), Decimal("0.01"))
    else:
        from test_checkpoint_comparison import update_record

        update_record(runs, parent, lambda r: r.update(stop_requested=True))
    with pytest.raises(Conflict):
        saved.submit(parent, body, "test")
    assert not cloud.calls and len(runs.list()["items"]) == 1
    assert all(e["action"] != funding.USED for e in runs.journal.events(parent))
    if change == "ledger":
        fresh = funding.fund(runs.journal, runs.profile, parent, 900, expires)
        assert fresh["available_usd"] == "0.020000"
        funding.fund(runs.journal, runs.profile, parent, 900, expires, fresh["approval_sha256"])
        with pytest.raises(Conflict):
            saved.submit(parent, body, "test")
        assert review(runs, parent, "checkpoint").quote_sha256 != body.quote_sha256


def test_expiry_and_rollback(limited, monkeypatch):
    runs, cloud, parent, expires = limited
    with pytest.raises(ValueError):
        issue(runs, parent, expires + 3600)
    quote = issue(runs, parent, expires)
    body = review(runs, parent, "checkpoint")
    event = runs.journal.event

    def interrupt(db, identifier, action, actor, detail):
        if action == "submitted":
            raise RuntimeError("simulate failed transaction")
        event(db, identifier, action, actor, detail)

    monkeypatch.setattr(runs.journal, "event", interrupt)
    with pytest.raises(RuntimeError, match="simulate failed"):
        SavedServing(runs).submit(parent, body, "test")
    assert runs.journal.events(parent)[-1]["action"] == funding.APPROVED
    assert runs.journal.events(parent)[-1]["detail"]["approval_sha256"] == quote["approval_sha256"]
    assert review(runs, parent, "checkpoint").quote_sha256 == body.quote_sha256
    assert len(runs.list()["items"]) == 1 and not cloud.calls
