"""Check indexed admission against the original receipts, including older operators."""

import sqlite3
from concurrent.futures import ThreadPoolExecutor
from datetime import date
from decimal import Decimal

import pytest
from test_inference_budget import charge, chat
from test_inference_budget import setup as setup

from faraday_compute import inference_daily, workspace_budget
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
            "UPDATE inference_requests SET status='pending' WHERE id=:second",
            "UPDATE inference_requests SET status='unknown' WHERE id=:second",
            "UPDATE inference_budget_reservations SET held_micro=1234567,review_required=1 "
            "WHERE request_id=:second",
            "INSERT OR IGNORE INTO inference_requests VALUES (:second,'one','pending','{}')",
            "DELETE FROM inference_requests WHERE id=:second",
            "INSERT INTO inference_requests VALUES (:second,'one','pending','{}')",
            "DELETE FROM inference_budget_reservations WHERE request_id=:second",
        ):
            db.execute(statement, {"second": second})
            compare(db, monkeypatch)
        db.rollback()
        compare(db, monkeypatch)
    assert svc.budgets.get("pilot-budget")["held_usd"] == "0.100000"


@pytest.mark.parametrize("damage", ["legacy", "missing_trigger", "missing_bucket"])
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
            db.execute("DROP TRIGGER daily_inference_budget_events_insert_after")
            if damage == "legacy":
                for name in inference_daily._TRIGGERS:
                    db.execute(f"DROP TRIGGER IF EXISTS {name}")
                db.execute("DROP VIEW inference_receipt_values")
                db.execute("DROP TABLE inference_previous_values")
                db.execute("DROP TABLE inference_budget_days")
                db.execute("DROP INDEX inference_charge_by_request")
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
        db.execute("""CREATE TRIGGER interrupted BEFORE INSERT ON inference_budget_events
                      WHEN NEW.action='charge_reconciled'
                      BEGIN SELECT RAISE(ABORT,'interrupted'); END""")
    with pytest.raises(sqlite3.IntegrityError, match="interrupted"):
        svc.budgets.reconcile(svc.requests()[0]["id"], charge("0"))
    assert before == workspace_budget.read(svc.store)
    assert svc.budgets.get("pilot-budget")["held_usd"] == "0.100000"


def test_work_per_budget_read_depends_on_days_not_receipt_count(setup):
    """A wall-clock benchmark is flaky. Count VM instructions in a fixed snapshot."""
    svc, _, _ = setup
    with svc.store.connection() as db:
        db.execute("BEGIN IMMEDIATE")

        def work():
            steps = []
            db.set_progress_handler(lambda: steps.append(1), 25)
            try:
                counts = ledger_totals(db, "pilot-budget")
                monthly = workspace_budget.snapshot(db)
                assert counts["held"] == counts["requests"] * 100
                assert Decimal(monthly["held_usd"]) * 1_000_000 == counts["held"]
            finally:
                db.set_progress_handler(None, 0)
            return len(steps)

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
        assert work() <= small * 2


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


@pytest.mark.parametrize("damage", ["missing_bucket", "missing_trigger"])
def test_live_reconciliation_repairs_under_write_lock_without_restart(setup, monkeypatch, damage):
    svc, calls, _ = setup
    svc.complete(chat())
    svc.complete(chat("two"))
    first, second = [r["id"] for r in svc.requests()]
    with svc.store.connection() as db:
        if damage == "missing_bucket":
            db.execute("DELETE FROM inference_budget_days WHERE day=''")
        else:
            db.execute("DROP TRIGGER daily_inference_budget_events_insert_after")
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
