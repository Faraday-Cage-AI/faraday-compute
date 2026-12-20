"""Check indexed admission against the original receipts, including older operators."""

from concurrent.futures import ThreadPoolExecutor
from datetime import date
from decimal import Decimal

import pytest
from db_faults import add_fault
from test_inference_budget import charge, chat
from test_inference_budget import setup as setup

from faraday_compute import inference_daily, workspace_budget
from faraday_compute.db import DatabaseError
from faraday_compute.inference import InferenceService
from faraday_compute.inference_budget import ledger_totals
from faraday_compute.store import Conflict


def compare(db, monkeypatch):
    def totals():
        return (
            dict(ledger_totals(db, "pilot-budget")),
            [workspace_budget.snapshot(db, at=date(2026, m, 1)) for m in (1, 2, 3)],
        )

    assert inference_daily.ready(db)
    indexed = totals()
    with monkeypatch.context() as patch:
        patch.setattr(inference_daily, "ready", lambda _: False)
        assert totals() == indexed


def test_replay_holds_corrections_and_older_writer_mutations(setup, monkeypatch):
    svc, _, _ = setup
    svc.complete(chat())
    svc.complete(chat("two"))
    first, second = [r["id"] for r in svc.requests()]
    for month, revision in [(1, 0), (3, 1), (2, 2)]:
        monkeypatch.setattr(
            "faraday_compute.inference_budget.now", lambda m=month: f"2026-0{m}-01T00:00:00+00:00"
        )
        svc.budgets.reconcile(first, charge(str(Decimal(".012345") * (revision + 1)), revision))
        with svc.store.connection() as db:
            db.execute("BEGIN")
            compare(db, monkeypatch)
    with svc.store.connection() as db:
        db.execute("BEGIN IMMEDIATE")
        # Exercise mutations in the same transaction before each read, including changes
        # made by writers with no knowledge of the index.
        for statement in (
            "UPDATE inference_budget_events SET at='2026-02-02' WHERE at LIKE '2026-03-%'",
            "DELETE FROM inference_budget_events WHERE at LIKE '2026-02-%'",
            "UPDATE inference_budget_events SET action='annotation' WHERE at LIKE '2026-01-%'",
            "UPDATE inference_requests SET status='pending' WHERE id=?",
            "UPDATE inference_requests SET status='unknown' WHERE id=?",
            "UPDATE inference_budget_reservations SET held_micro=1234567,review_required=1 "
            "WHERE request_id=?",
            "INSERT INTO inference_requests VALUES (?,'one','pending','{}') ON CONFLICT DO NOTHING",
            "DELETE FROM inference_requests WHERE id=?",
            "INSERT INTO inference_requests VALUES (?,'one','pending','{}')",
            "DELETE FROM inference_budget_reservations WHERE request_id=?",
        ):
            db.execute(statement, (second,) if "?" in statement else None)
            compare(db, monkeypatch)
        db.rollback()
        compare(db, monkeypatch)
    assert svc.budgets.get("pilot-budget")["held_usd"] == "0.100000"


# The migration owns the triggers, so the reachable damage is an unbuilt or truncated index.
@pytest.mark.parametrize("damage", ["legacy", "missing_bucket"])
def test_upgrade_or_repair_in_parallel_before_admission(setup, settings, monkeypatch, damage):
    svc, _, _ = setup
    svc.complete(chat())
    first = svc.requests()[0]["id"]
    svc.budgets.reconcile(first, charge(".071234"))
    svc.complete(chat("two"))
    before = svc.budgets.get("pilot-budget")
    monthly = workspace_budget.read(svc.store)
    with svc.store.connection() as db:
        db.execute("BEGIN IMMEDIATE")
        if damage == "missing_bucket":
            db.execute("DELETE FROM inference_budget_days WHERE day=''")
        else:
            db.execute("DELETE FROM inference_budget_days")
        assert not inference_daily.ready(db)
    assert before == svc.budgets.get("pilot-budget")
    assert monthly == workspace_budget.read(svc.store)

    def reopen():
        service = InferenceService(settings)
        try:
            assert before == service.budgets.get("pilot-budget")
            assert monthly == workspace_budget.read(service.store)
        finally:
            service.close()

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = [pool.submit(reopen) for _ in range(2)]
        for result in results:
            result.result()
    with svc.store.connection() as db:
        compare(db, monkeypatch)
    svc.budgets.reconcile(first, charge(".05", 1))
    assert svc.budgets.get("pilot-budget")["recorded_charges_usd"] == "0.050000"


def test_aborted_reconciliation_rolls_back_daily_totals(setup):
    svc, _, _ = setup
    svc.complete(chat())
    before = workspace_budget.read(svc.store)
    with svc.store.connection() as db:
        add_fault(db, "interrupted", "inference_budget_events", "interrupted", "charge_reconciled")
    with pytest.raises(DatabaseError, match="interrupted"):
        svc.budgets.reconcile(svc.requests()[0]["id"], charge("0"))
    assert before == workspace_budget.read(svc.store)
    assert svc.budgets.get("pilot-budget")["held_usd"] == "0.100000"


def test_work_per_budget_read_depends_on_days_not_receipt_count(setup):
    """A wall-clock benchmark is flaky. Count rows read from the per-receipt join tables."""
    svc, _, _ = setup
    # The readiness check counts reservations; the indexed read must not join receipts.
    joined = "('inference_requests','inference_budget_events')"

    def rows_read(db):
        return db.execute(
            "SELECT COALESCE(SUM(COALESCE(seq_tup_read,0) + COALESCE(idx_tup_fetch,0)),0) "
            "FROM pg_stat_xact_user_tables "
            f"WHERE schemaname=current_schema() AND relname IN {joined}"
        ).fetchone()[0]

    with svc.store.connection() as db:
        db.execute("BEGIN IMMEDIATE")

        def work():
            before = rows_read(db)
            counts = ledger_totals(db, "pilot-budget")
            monthly = workspace_budget.snapshot(db)
            assert counts["held"] == counts["requests"] * 100
            assert Decimal(monthly["held_usd"]) * 1_000_000 == counts["held"]
            return rows_read(db) - before

        for n in (10, 2000):
            ids = [(f"{n}-{i}",) for i in range(n)]
            db.executemany("INSERT INTO inference_requests VALUES (?,'one','completed','{}')", ids)
            db.executemany(
                "INSERT INTO inference_budget_reservations "
                "(request_id,budget,reserved_micro,held_micro) VALUES (?,'pilot-budget',100,100)",
                ids,
            )
            if n == 10:
                small = work()
        assert work() <= small * 2 + 10


def test_malformed_subtotal_cannot_authorize_new_work(setup):
    svc, calls, _ = setup
    with svc.store.connection() as db:
        db.execute("INSERT INTO inference_requests VALUES ('prior','one','completed','{}')")
        db.execute(
            "INSERT INTO inference_budget_reservations "
            "(request_id,budget,reserved_micro,held_micro) "
            "VALUES ('prior','pilot-budget',100,-5)"
        )
    with pytest.raises(Conflict, match="Incomplete"):
        svc.complete(chat())
    assert not calls


@pytest.mark.parametrize("damage", ["missing_bucket", "legacy"])
def test_live_reconciliation_repairs_under_write_lock_without_restart(setup, monkeypatch, damage):
    svc, calls, _ = setup
    svc.complete(chat())
    svc.complete(chat("two"))
    first, second = [r["id"] for r in svc.requests()]
    with svc.store.connection() as db:
        if damage == "missing_bucket":
            db.execute("DELETE FROM inference_budget_days WHERE day=''")
        else:
            db.execute("DELETE FROM inference_budget_days")
        assert not inference_daily.ready(db)
    assert svc.budgets.get("pilot-budget")["held_usd"] == "0.200000"

    svc.budgets.reconcile(first, charge(".07"))
    svc.budgets.reconcile(second, charge(".08"))
    assert svc.budgets.get("pilot-budget")["recorded_charges_usd"] == "0.150000"
    with svc.store.connection() as db:
        compare(db, monkeypatch)
    svc.complete(chat())
    assert svc.budgets.get("pilot-budget")["available_usd"] == "0.050000"
    assert len(calls) == 3
