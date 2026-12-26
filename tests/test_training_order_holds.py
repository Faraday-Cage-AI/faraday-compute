"""The two controllers share a ledger, but only one writes managed operations."""

import asyncio
import json
from decimal import Decimal
from uuid import uuid4

import pytest
from test_managed_billing_batch import after_close
from test_managed_sagemaker import aws_managed as aws_managed
from test_managed_sagemaker import stopped_model as stopped_model
from test_workspace_mcp import managed_operator_settings, operator, stdio, tool

from faraday_compute import compute_holds, managed_billing_batch, workspace_budget
from faraday_compute.db import Connection
from faraday_compute.managed_charge_review import review_holds
from faraday_compute.managed_store import ManagedStore
from faraday_compute.source_data import encode, sha
from faraday_compute.store import Conflict


def admit_order(runs, *, finished=False, cleanup=True):
    # Same fields as buildPlan and runs.Admit. No provider is needed for a ledger read.
    identifier = uuid4().hex
    profile = runs.profile
    with runs.store.connection() as db:
        db.execute("BEGIN IMMEDIATE")
        digest = runs.journal.profile(db, profile)
        plan = {
            "profile": profile.name,
            "project": profile.project,
            "target": "sagemaker",
            "deadline_seconds": 600,
            "max_training_usd": "2.9999999",
            "resource": {"kind": "Job", "spec": {"name": "private-job"}},
            "binding": {
                "tenant": runs.journal.tenant,
                "profile_sha256": digest,
                "method": "sft",
                "base_model_sha256": profile.models[0].sha256,
                "dataset_sha256": "f" * 64,
                "max_steps": 4,
            },
        }
        db.execute(
            "INSERT INTO run_orders(id,request_key,plan_digest,plan,project,deadline) "
            "VALUES(?,?,?,?::jsonb,?,now()+interval '600 seconds')",
            (identifier, identifier, sha(encode(plan)), json.dumps(plan), profile.project),
        )
        db.execute(
            "INSERT INTO managed_compute_holds VALUES(?,?,?,?,NULL,0)",
            (identifier, "training", 3_000_000, 3_000_000),
        )
        if finished:
            result = {"cleanup_complete": cleanup, "charge": "pending_billing_evidence"}
            db.execute(
                "UPDATE run_orders SET phase='failed', finished_at=now(), result=?::jsonb "
                "WHERE id=?",
                (json.dumps(result), identifier),
            )
    return identifier


def test_mixed_orders_have_consistent_balances_and_only_python_receipts_are_billable(
    settings, aws_managed, stopped_model, tmp_path, monkeypatch
):
    runs, cloud, python = stopped_model
    first = admit_order(runs, finished=True)
    second = admit_order(runs)
    after_close(monkeypatch)
    current = managed_operator_settings(settings, aws_managed, tmp_path, monkeypatch)
    cloud.calls.clear()
    expected = [python + ":training", python + ":serving"]

    async def exercise(api):
        async with stdio(api, current) as client:
            args = dict(aws_billing=True, group_by_profile=True)
            page = await tool(client, "list_compute_holds", **args)
            assert page["total"] == {"count": 4, "held_usd": "10.000000"}
            assert page["billing_groups"][0]["billing_holds"] == expected
            assert page["billing_groups"][0]["eligible_held_usd"] == "4.000000"
            assert [item["billing_status"] for item in page["items"]] == [
                "ready",
                "ready",
                "check_receipt",
                "pending",
            ]
            assert [i["run_id"] for i in page["items"] if i.get("operator") == "go"] == [
                first,
                second,
            ]
            assert "private-job" not in json.dumps(page)
            assert "profile_sha256" not in json.dumps(page)
            rows = await tool(client, "list_compute_holds", limit=2)
            tail = await tool(client, "list_compute_holds", limit=2, after=rows["next_after"])
            assert [i["run_id"] for i in tail["items"]] == [first, second]
            assert tail["next_after"] is None

    with operator(current) as api:
        money = api.get("/v1/workspace-budget").raise_for_status().json()
        summary = money["compute_profile"]
        assert money["active_compute_held_usd"] == "3.000000"
        assert money["finished_compute_held_usd"] == summary["finished_held_usd"] == "7.000000"
        assert summary["available_usd"] == "0.000000"
        profile = {"profile": runs.profile.name, "project": runs.profile.project}
        page = api.get(
            "/v1/workspace-budget/compute-holds", params={**profile, "status": "active"}
        ).json()
        assert page["total"]["held_usd"] == summary["held_usd"] == "10.000000"
        assert [r["run_id"] for r in page["items"]] == [second]
        asyncio.run(exercise(api))
        assert api.get("/v1/workspace-budget").json() == money
    private = review_holds(current)
    assert private["held_usd"] == summary["held_usd"]
    for row in private["items"][-2:]:
        assert row["lookup_arn"] is None and row["job_operation"] == "go_operator"
    assert not cloud.calls


def test_go_active_finished_and_settled_stages_use_the_same_profile_cap(aws_managed):
    runs, _, cloud, _ = aws_managed
    active = admit_order(runs)
    finished = admit_order(runs, finished=True, cleanup="true")
    summary = runs.catalog()
    assert summary["compute_allowance"]["active_runs"] == 1
    assert summary["compute_allowance"]["available_usd"] == "4.000000"
    assert summary["compute_holds"]["finished"]["items"] == [
        {"run_id": finished, "held_usd": "3.000000", "operator": "go"}
    ]
    journal = runs.journal
    query = compute_holds.Query(status="needs_cleanup")
    assert [i.run_id for i in compute_holds.read(journal, query).items] == [finished]
    assert not compute_holds.read(journal, compute_holds.Query(profile="other")).items
    assert not compute_holds.read(ManagedStore(runs.store, "other"), query).total.count
    with runs.store.connection() as db:
        db.execute("BEGIN")
        with pytest.raises(Conflict, match="concurrent"):
            journal.check_capacity(db, runs.profile, Decimal("0.01"))
        db.execute("UPDATE run_orders SET phase='failed', finished_at=now() WHERE id=?", (active,))
        with pytest.raises(Conflict, match="insufficient"):
            journal.check_capacity(db, runs.profile, Decimal("4.01"))
        db.execute(
            "UPDATE managed_compute_holds SET held_micro=0,charge_micro=1500000,revision=1 "
            "WHERE run_id=?",
            (active,),
        )
        journal.event(db, active, "charge_reconciled", "fixture", {"stage": "training"})
        cap = journal.capacity(db, runs.profile)
        assert cap["active_runs"] == 0 and cap["available_usd"] == "5.500000"
        assert (
            cap["recorded_charges_usd"]
            == workspace_budget.snapshot(db)["recorded_usd"]
            == "1.500000"
        )
    assert compute_holds.read(journal, query).total.held_usd == "3.000000"
    assert not cloud.calls


def test_go_orders_never_read_managed_operations_or_enter_an_aws_query(aws_managed, monkeypatch):
    runs, _, cloud, _ = aws_managed
    first = admit_order(runs, finished=True)
    second = admit_order(runs, finished=True)
    execute = Connection.execute
    reads = []

    def capture(db, sql, params=None):
        if sql.lstrip().startswith("SELECT"):
            reads.append((sql, params))
        return execute(db, sql, params)

    monkeypatch.setattr(Connection, "execute", capture)
    page = managed_billing_batch.review_page(
        runs.journal, managed_billing_batch.Query(group_by_profile=True, limit=1)
    )
    assert page.total.count == 2 and page.items[0].run_id == first and page.next_after
    assert page.billing_groups()[0]["billing_holds"] == []
    assert len(reads) == 2 and all(second not in params for _, params in reads)
    assert all("managed_operations" not in sql for sql, _ in reads)
    with pytest.raises(Conflict):
        managed_billing_batch.billing_batch(
            runs.settings, [first + ":training", second + ":training"], None, None
        )
    assert not cloud.calls


@pytest.mark.parametrize(
    "change",
    [
        "UPDATE run_orders SET plan_digest=repeat('a',64)",
        "UPDATE run_orders SET plan=plan-'binding'",
        "DELETE FROM run_orders",
        "UPDATE run_orders SET project='wrong'",
        "UPDATE managed_profiles SET digest=repeat('a',64)",
        "UPDATE managed_compute_holds SET stage='serving'",
        "UPDATE managed_compute_holds SET held_micro=1, reserved_micro=1",
    ],
)
def test_invalid_training_orders_never_supply_evidence(aws_managed, change):
    runs, _, cloud, _ = aws_managed
    admit_order(runs)
    with runs.store.connection() as db:
        db.execute(change)
    with pytest.raises(Conflict, match="Cannot confirm compute holds"):
        compute_holds.read(runs.journal, compute_holds.Query())
    with pytest.raises(Conflict, match="Cannot check AWS billing"):
        managed_billing_batch.review_page(
            runs.journal, managed_billing_batch.Query(group_by_profile=True)
        )
    assert not cloud.calls
