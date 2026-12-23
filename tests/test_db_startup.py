"""Reject an incomplete workspace upgrade before Studio accepts any requests."""

import psycopg
import pytest

from faraday_compute import db


def test_migration_refuses_missing_database_function_before_writes(monkeypatch):
    from unittest.mock import MagicMock

    connection = MagicMock()
    connection.execute.return_value.fetchone.return_value = (False,)
    with monkeypatch.context() as patch:
        patch.setattr(psycopg, "connect", MagicMock())
        psycopg.connect.return_value.__enter__.return_value = connection
        with pytest.raises(ValueError, match="pg_input_is_valid"):
            db.migrate("postgresql://test/db")
    connection.execute.assert_called_once()
    assert connection.execute.call_args.args[0].startswith("SELECT to_regprocedure")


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


@pytest.mark.parametrize(
    "change",
    [
        "ALTER TABLE traces DISABLE TRIGGER remove_ineligible_prompt_reviews",
        "ALTER TABLE traces ENABLE REPLICA TRIGGER remove_ineligible_reply_reviews",
        "DROP TRIGGER remove_ineligible_reply_reviews ON traces",
        "ALTER TABLE prompt_reply_reviews DROP COLUMN criteria",
        "ALTER FUNCTION remove_prompt_reviews() SET search_path TO home, pg_catalog",
        "DROP TRIGGER remove_ineligible_prompt_reviews ON traces; "
        "CREATE TRIGGER remove_ineligible_prompt_reviews AFTER UPDATE OF status "
        "ON traces FOR EACH ROW EXECUTE FUNCTION remove_prompt_reviews()",
    ],
)
def test_current_versions_cannot_mask_broken_review_cleanup(database_url, change):
    db.database(database_url)
    db.close_database(database_url)
    with psycopg.connect(database_url) as conn:
        conn.execute("INSERT INTO control.workspaces VALUES ('ws-1234567890abcdef','Two','two')")
        conn.execute("SELECT control.provision_workspace('ws_1234567890abcdef')")
        conn.execute("SET LOCAL search_path TO ws_1234567890abcdef, pg_catalog")
        conn.execute(change)
    with pytest.raises(RuntimeError, match="Reply review cleanup"):
        db.database(database_url)
