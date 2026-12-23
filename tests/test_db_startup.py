"""Reject an incomplete workspace upgrade before Studio accepts any requests."""

import psycopg
import pytest

from faraday_compute import db


def test_startup_requires_workspace_migrations_even_if_control_is_current(
    database_url, monkeypatch
):
    db.database(database_url)
    db.close_database(database_url)
    with psycopg.connect(database_url) as conn:
        conn.execute("INSERT INTO control.workspaces VALUES ('ws-1234567890abcdef','Two','two')")
        conn.execute("SELECT control.provision_workspace('ws_1234567890abcdef')")
        conn.execute("SELECT control.provision_workspace('tmp_1234567890abcdef')")

    # Simulate a release with one new workspace migration and unchanged control tables.
    original = db._migrations
    migration = ("9999_test", "CREATE TABLE upgrade_check (id text PRIMARY KEY)")
    monkeypatch.setattr(
        db,
        "_migrations",
        lambda kind: original(kind) + ([migration] if kind == "workspace" else []),
    )
    with pytest.raises(RuntimeError, match="faraday db migrate"):
        db.database(database_url)
    # An interrupted upgrade could have finished home but missed a named workspace.
    with psycopg.connect(database_url) as conn:
        conn.execute("INSERT INTO control.workspace_migrations VALUES (%s, %s)", migration)
        conn.execute("SELECT control.provision_workspace('home')")
    with pytest.raises(RuntimeError, match="faraday db migrate"):
        db.database(database_url)

    db.migrate(database_url)
    # Disposable scratch schemas do not need migration to open the operator.
    with db.database(database_url).connect("ws_1234567890abcdef") as conn:
        assert conn.execute("SELECT count(*) FROM upgrade_check").fetchone()[0] == 0


def test_startup_checks_for_gaps_before_the_last_workspace_migration(database_url):
    db.database(database_url)
    db.close_database(database_url)
    with psycopg.connect(database_url) as conn:
        conn.execute(
            "DELETE FROM control.workspace_schema_versions WHERE schema_name = 'home' "
            "AND version = (SELECT min(version) FROM control.workspace_migrations)"
        )
    with pytest.raises(RuntimeError, match="faraday db migrate"):
        db.database(database_url)
