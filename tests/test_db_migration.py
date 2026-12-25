"""An interrupted release must leave all workspaces on the previous schema."""

import psycopg
import pytest
from typer.testing import CliRunner

from faraday_compute import db
from faraday_compute.db_cli import db_app


@pytest.fixture
def upgrade(database_url, monkeypatch):
    db.database(database_url)
    db.close_database(database_url)
    with psycopg.connect(database_url) as conn:
        conn.execute("INSERT INTO control.workspaces VALUES ('ws-1234567890abcdef','Two','two')")
        conn.execute("SELECT control.provision_workspace('ws_1234567890abcdef')")
    original = db._migrations
    changes = {
        "control": ("9999_control", "CREATE TABLE upgrade_control (id integer PRIMARY KEY)"),
        "workspace": ("9999_workspace", "CREATE TABLE upgrade_workspace (id integer PRIMARY KEY)"),
    }
    monkeypatch.setattr(db, "_migrations", lambda kind: [*original(kind), changes[kind]])
    return database_url


def status(url):
    with psycopg.connect(url) as conn:
        return conn.execute("""
            SELECT
                to_regclass('control.upgrade_control') IS NOT NULL,
                to_regclass('home.upgrade_workspace') IS NOT NULL,
                to_regclass('ws_1234567890abcdef.upgrade_workspace') IS NOT NULL,
                (SELECT count(*) FROM control.schema_migrations WHERE version='9999_control'),
                (SELECT count(*) FROM control.workspace_migrations WHERE version='9999_workspace'),
                (SELECT count(*) FROM control.workspace_schema_versions
                 WHERE version='9999_workspace')
        """).fetchone()


ORIGINAL = (False, False, False, 0, 0, 0)
COMPLETE = (True, True, True, 1, 1, 2)


def test_rehearsal_runs_the_upgrade_without_publishing_it(upgrade):
    assert status(upgrade) == ORIGINAL
    run = CliRunner()
    result = run.invoke(db_app, ["migrate", "--rehearse"])
    assert result.exit_code == 0, result.output
    assert "Rehearsal rolled back" in result.output
    assert "Control migrations: 1" in result.output
    assert "Workspaces requiring upgrades: 2" in result.output
    assert "ws_1234567890abcdef" not in result.output and upgrade not in result.output
    assert status(upgrade) == ORIGINAL
    result = run.invoke(db_app, ["migrate"])
    assert result.exit_code == 0, result.output
    assert status(upgrade) == COMPLETE
    assert db.migrate(upgrade, rehearse=True) == []
    assert db.migrate(upgrade) == []
    assert status(upgrade) == COMPLETE


@pytest.mark.parametrize("rehearse", [True, False])
def test_second_workspace_failure_rolls_back_control_catalog_and_home(upgrade, rehearse):
    with psycopg.connect(upgrade) as conn:
        conn.execute("CREATE TABLE ws_1234567890abcdef.upgrade_workspace (id text)")
        conn.execute("INSERT INTO ws_1234567890abcdef.upgrade_workspace VALUES ('private row')")
    before = status(upgrade)
    assert before == (False, False, True, 0, 0, 0)
    result = CliRunner().invoke(db_app, ["migrate", *(["--rehearse"] if rehearse else [])])
    assert result.exit_code == 1 and "could not confirm" in result.output
    assert "private" not in result.output and upgrade not in result.output
    assert status(upgrade) == before
    with psycopg.connect(upgrade) as conn:
        assert conn.execute("SELECT id FROM ws_1234567890abcdef.upgrade_workspace").fetchall() == [
            ("private row",)
        ]
        conn.execute("DROP TABLE ws_1234567890abcdef.upgrade_workspace")
    assert len(db.migrate(upgrade)) == 3
    assert status(upgrade) == COMPLETE


def test_rehearsal_does_not_wait_for_another_release(upgrade):
    with psycopg.connect(upgrade) as conn:
        conn.execute("SELECT pg_advisory_xact_lock(%s)", (db._MIGRATION_LOCK,))
        with pytest.raises(ValueError, match="Another migration"):
            db.migrate(upgrade, rehearse=True)
    assert status(upgrade) == ORIGINAL


@pytest.mark.parametrize("target", ["control", "workspace"])
def test_upgrade_refuses_unknown_sql_without_executing_it(upgrade, target):
    with psycopg.connect(upgrade) as conn:
        if target == "control":
            conn.execute("INSERT INTO control.schema_migrations(version) VALUES ('unknown')")
        else:
            conn.execute("INSERT INTO control.workspace_migrations VALUES ('unknown','bad SQL')")
    with pytest.raises(ValueError, match="outside this release"):
        db.migrate(upgrade)
    assert status(upgrade) == ORIGINAL


def test_missing_workspace_ledger_entry_aborts_the_upgrade(upgrade):
    with psycopg.connect(upgrade) as conn:
        conn.execute("""
            CREATE FUNCTION control.skip_record() RETURNS trigger LANGUAGE plpgsql AS $$
            BEGIN RETURN NULL; END $$;
            CREATE TRIGGER missing_entry BEFORE INSERT ON control.workspace_schema_versions
            FOR EACH ROW WHEN (NEW.schema_name = 'ws_1234567890abcdef')
            EXECUTE FUNCTION control.skip_record();
        """)
    with pytest.raises(ValueError, match="Incomplete workspace"):
        db.migrate(upgrade)
    assert status(upgrade) == ORIGINAL


def test_rehearsal_does_not_leave_the_login_in_the_runtime_group(upgrade):
    import secrets

    from psycopg import sql

    login = "rehearsal_" + secrets.token_hex(8)
    with psycopg.connect(upgrade, autocommit=True) as owner:
        owner.execute(
            sql.SQL("CREATE ROLE {} LOGIN CONNECTION LIMIT 0 PASSWORD NULL").format(
                sql.Identifier(login)
            )
        )
        try:
            member = "SELECT pg_has_role(%s, %s, 'MEMBER')"
            args = (login, db.RUNTIME_ROLE)
            assert not owner.execute(member, args).fetchone()[0]
            assert len(db.migrate(upgrade, runtime_login=login, rehearse=True)) == 3
            assert not owner.execute(member, args).fetchone()[0]
            assert status(upgrade) == ORIGINAL
            assert len(db.migrate(upgrade, runtime_login=login)) == 3
            assert owner.execute(member, args).fetchone()[0]
        finally:
            owner.execute(sql.SQL("DROP ROLE {}").format(sql.Identifier(login)))
