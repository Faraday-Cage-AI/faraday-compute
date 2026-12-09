import json
import sqlite3
import time
from concurrent.futures import ThreadPoolExecutor
from threading import Event
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient
from test_traces import capture, review, selection, withdraw
from typer.testing import CliRunner

from faraday_compute.api import create_app
from faraday_compute.cli import app
from faraday_compute.store import Conflict
from faraday_compute.trace_retention import RetentionUnavailable, TraceRetention
from faraday_compute.traces import TraceService


def make_due(service, *records):
    with service.store.connection() as db:
        db.executemany(
            "UPDATE traces SET expires_at='2000-01-01T00:00:00+00:00' WHERE id=?",
            [(record["id"],) for record in records],
        )


def raw(service, identifier):
    with service.store.connection() as db:
        return dict(db.execute("SELECT * FROM traces WHERE id=?", (identifier,)).fetchone())


def eventually(predicate, seconds=4):
    until = time.monotonic() + seconds
    while time.monotonic() < until:
        if predicate():
            return
        Event().wait(0.01)
    pytest.fail("The scheduled cleanup did not reach the expected state")


def test_reading_cleanup_status_does_not_expire_records(settings, monkeypatch):
    service = TraceService(settings)
    record = service.record(capture())
    make_due(service, record)
    status = TraceRetention(service).status()
    assert status["state"] == "stopped" and status["inbox"]["due"] == 1
    assert status["last_cleanup"] is None
    assert raw(service, record["id"])["status"] == "pending"
    assert json.loads(raw(service, record["id"])["body"])["content"]["input"]
    monkeypatch.setenv("FARADAY_DATA_DIR", str(settings.data_dir))
    monkeypatch.setenv("FARADAY_TENANT", settings.tenant)
    result = CliRunner().invoke(app, ["trace", "retention"])
    assert result.exit_code == 0 and json.loads(result.stdout)["inbox"]["due"] == 1
    assert raw(service, record["id"])["status"] == "pending"


def test_cleanup_batches_preserve_live_data_and_audit_once(settings):
    service = TraceService(settings)
    records = [service.record(capture()) for _ in range(205)]
    future = service.record(capture())
    withdrawn = service.record(capture())
    service.revoke(withdrawn["id"], withdraw(withdrawn))
    make_due(service, *records, withdrawn)
    for remaining in (105, 5, 0):
        result = service.purge(limit=100, actor="retention-worker")
        assert result["removed"] == (5 if remaining == 0 else 100)
        assert result["remaining"] == remaining
    assert service.purge(limit=100)["removed"] == 0
    with service.store.connection() as db:
        assert (
            db.execute("SELECT COUNT(*) FROM trace_events WHERE action='expired'").fetchone()[0]
            == 205
        )
        assert (
            db.execute(
                "SELECT COUNT(*) FROM trace_events WHERE action='expired' "
                "AND actor='retention-worker'"
            ).fetchone()[0]
            == 205
        )
    assert json.loads(raw(service, future["id"])["body"])["content"] is not None
    assert raw(service, withdrawn["id"])["status"] == "revoked"
    status = TraceService(settings).retention_status()
    assert status["inbox"] == {
        "total": 207,
        "expired": 205,
        "withdrawn": 1,
        "due": 0,
        "oldest_due_at": None,
    }
    assert status["last_cleanup"]["actor"] == "local-operator"


def test_background_expiry_needs_no_inbox_requests_and_stops_cleanly(settings):
    service = TraceService(settings)
    record = service.record(capture())
    service.review(record["id"], review(record))
    bundle = service.export(selection(record))
    make_due(service, record)
    worker = TraceRetention(service, interval_seconds=0.03, backlog_seconds=0.01)
    try:
        worker.start()
        thread = worker._thread
        worker.start()
        assert worker._thread is thread
        eventually(lambda: raw(service, record["id"])["status"] == "expired")
        row = raw(service, record["id"])
        assert json.loads(row["body"])["content"] is None and row["review"] is None
        assert worker.status()["last_cleanup"]["actor"] == "retention-worker"
        with pytest.raises(Conflict, match="unexpired"):
            service.download(bundle["id"])
        assert service.record(capture(trace_id=record["trace_id"]))["id"] == record["id"]
        assert service.record(capture(trace_id=record["trace_id"]))["status"] == "expired"
    finally:
        assert worker.close()
    assert worker.status()["state"] == "stopped"


def test_worker_retries_real_database_contention(settings):
    service = TraceService(settings)
    record = service.record(capture())
    make_due(service, record)
    worker = TraceRetention(service, interval_seconds=0.03)
    try:
        with service.store.connection() as held:
            held.execute("BEGIN IMMEDIATE")
            worker.start()
            eventually(lambda: worker.status()["last_error"] == "storage_unavailable")
            assert worker.status()["state"] == "attention"
            assert raw(service, record["id"])["status"] == "pending"
        eventually(lambda: raw(service, record["id"])["status"] == "expired")
        eventually(lambda: worker.status()["last_error"] is None)
        assert worker.status()["failed_runs"] >= 1
    finally:
        assert worker.close()


def test_partial_failure_rolls_back_content_audit_and_checkpoint(settings, caplog):
    service = TraceService(settings)
    records = [service.record(capture()) for _ in range(2)]
    make_due(service, *records)
    with service.store.connection() as db:
        db.execute("""CREATE TRIGGER fail_cleanup BEFORE INSERT ON trace_events
            WHEN NEW.action='expired'
            BEGIN SELECT RAISE(ABORT,'private-failure-canary'); END""")
    worker = TraceRetention(service)
    with pytest.raises(RetentionUnavailable) as error:
        worker.sweep()
    assert "private-failure-canary" not in str(error.value) + caplog.text
    for record in records:
        assert raw(service, record["id"])["status"] == "pending"
        assert json.loads(raw(service, record["id"])["body"])["content"]
    assert service.retention_status()["last_cleanup"] is None
    with service.store.connection() as db:
        assert (
            db.execute("SELECT COUNT(*) FROM trace_events WHERE action='expired'").fetchone()[0]
            == 0
        )
        db.execute("DROP TRIGGER fail_cleanup")
    assert worker.sweep()["removed"] == 2


def test_overlapping_manual_check_never_starts_a_second_sweep(settings, monkeypatch):
    service = TraceService(settings)
    entered, release = Event(), Event()
    real_purge = service.purge

    def held_purge(**kwargs):
        entered.set()
        assert release.wait(2)
        return real_purge(**kwargs)

    monkeypatch.setattr(service, "purge", held_purge)
    worker = TraceRetention(service)
    with ThreadPoolExecutor(max_workers=1) as pool:
        first = pool.submit(worker.sweep)
        assert entered.wait(1)
        try:
            with pytest.raises(Conflict, match="already running"):
                worker.sweep("operator@example.com")
        finally:
            release.set()
        assert first.result()["remaining"] == 0


def test_api_lifespan_starts_cleanup_and_manual_checks_are_authenticated(settings, monkeypatch):
    service = TraceService(settings)
    record = service.record(capture())
    make_due(service, record)
    worker = TraceRetention(service, interval_seconds=60)
    monkeypatch.setattr("faraday_compute.api.TraceRetention", lambda _: worker)
    with TestClient(create_app(settings)) as client:
        eventually(lambda: raw(service, record["id"])["status"] == "expired")
        assert client.get("/v1/traces/retention").status_code == 401
        assert client.post("/v1/traces/retention/check").status_code == 401
        client.headers["Authorization"] = f"Bearer {settings.token}"
        status = client.get("/v1/traces/retention")
        assert status.headers["cache-control"] == "no-store"
        assert status.json()["running"] and status.json()["inbox"]["due"] == 0
        assert client.post("/v1/traces/retention/check").status_code == 200
        assert (
            client.get("/v1/traces/retention").json()["last_cleanup"]["actor"] == "operator-token"
        )

        def unavailable(**kwargs):
            raise sqlite3.OperationalError("private-failure-canary")

        monkeypatch.setattr(service, "purge", unavailable)
        failure = client.post("/v1/traces/retention/check")
        assert failure.status_code == 503 and failure.headers["retry-after"] == "60"
        assert "private-failure-canary" not in failure.text
        assert client.get("/v1/traces/retention").json()["state"] == "attention"
        assert client.get("/healthz").status_code == 200
    assert not worker._thread.is_alive()


def test_corrupt_body_does_not_block_expiry(settings):
    service = TraceService(settings)
    record = service.record(capture())
    make_due(service, record)
    with service.store.connection() as db:
        db.execute(
            "UPDATE traces SET body=? WHERE id=?", ("[" * 2000 + "0" + "]" * 2000, record["id"])
        )
    assert TraceRetention(service).sweep()["removed"] == 1
    assert json.loads(raw(service, record["id"])["body"]) == {"content": None, "consent": None}


def test_a_stalled_live_worker_needs_attention_then_recovers(settings, monkeypatch):
    service = TraceService(settings)
    entered, release = Event(), Event()
    real_purge = service.purge
    clock = [10.0]
    monkeypatch.setattr(
        "faraday_compute.trace_retention.time", SimpleNamespace(monotonic=lambda: clock[0])
    )

    def stalled(**kwargs):
        entered.set()
        assert release.wait(2)
        return real_purge(**kwargs)

    monkeypatch.setattr(service, "purge", stalled)
    worker = TraceRetention(service, interval_seconds=1)
    try:
        worker.start()
        assert entered.wait(1)
        assert worker.status()["state"] == "checking"
        clock[0] = 18.0
        assert worker.status()["state"] == "attention"
        release.set()
        eventually(lambda: worker.status()["state"] == "waiting")
    finally:
        release.set()
        assert worker.close()
