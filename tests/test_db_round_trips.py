"""Pooled connections skip round trips that a remote database makes expensive."""

import psycopg

from faraday_compute import db as db_module
from faraday_compute.db import database, scratch_schema

REPORT = "INSERT INTO learning_reports(id, capability_id, body) VALUES (?, 'c', '{}')"
COUNT = "SELECT count(*) FROM learning_reports"


def queries(monkeypatch, connection):
    seen = []
    original = psycopg.Cursor.execute

    def execute(self, query, params=None, **kwargs):
        # The test database fixture provisions spare databases on another connection.
        if self.connection is connection:
            seen.append(query if isinstance(query, str) else query.as_string(connection))
        return original(self, query, params, **kwargs)

    monkeypatch.setattr(psycopg.Cursor, "execute", execute)
    return seen


def test_a_warm_connection_reads_in_one_round_trip_and_writes_in_three(database_url, monkeypatch):
    # Pool reset runs in the background. A second session could still be cold
    # even after several sequential checkouts under load.
    monkeypatch.setenv("FARADAY_DATABASE_POOL_SIZE", "1")
    monkeypatch.setattr(db_module, "_FRESH_SECONDS", 3600.0)
    db = database(database_url)
    with db.connect("home") as conn:
        warm = conn.raw
        conn.execute(COUNT).fetchone()
    seen = queries(monkeypatch, warm)
    with db.connect("home") as conn:
        assert conn.raw is warm
        assert conn.execute(COUNT).fetchone()[0] == 0
    assert seen == [COUNT]
    seen.clear()
    with db.connect("home") as conn:
        assert conn.raw is warm
        conn.execute(REPORT, ("a",))
    assert len(seen) == 3
    assert seen[0].startswith("BEGIN ISOLATION LEVEL READ COMMITTED; SELECT pg_advisory_xact_lock")
    assert seen[-1] == "COMMIT"


def test_a_reused_connection_follows_the_schema_and_timeout_it_was_asked_for(database_url):
    db = database(database_url)
    with db.connect("home") as conn:
        conn.execute(REPORT, ("a",))
    with scratch_schema(database_url) as scratch:
        with db.connect(scratch, timeout=2) as conn:
            assert conn.execute(COUNT).fetchone()[0] == 0
            assert conn.execute("SHOW lock_timeout").fetchone()[0] == "2s"
    with db.connect("home") as conn:
        assert conn.execute(COUNT).fetchone()[0] == 1
        assert conn.execute("SHOW lock_timeout").fetchone()[0] == "10s"


def test_an_idle_connection_the_server_closed_is_replaced(database_url, monkeypatch):
    monkeypatch.setattr(db_module, "_FRESH_SECONDS", 0.0)
    db = database(database_url)
    with db.connect("home") as conn:
        conn.execute(REPORT, ("a",))
        backend = conn.raw.info.backend_pid
    with psycopg.connect(database_url, autocommit=True) as admin:
        admin.execute("SELECT pg_terminate_backend(%s)", (backend,))
    with db.connect("home") as conn:
        assert conn.raw.info.backend_pid != backend
        assert conn.execute(COUNT).fetchone()[0] == 1
