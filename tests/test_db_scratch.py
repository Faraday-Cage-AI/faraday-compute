"""Dataset checks reuse emptied scratch schemas, which never outlive their database handle."""

import secrets

import psycopg
import pytest
from psycopg import sql
from psycopg.conninfo import make_conninfo

from faraday_compute.db import close_database, database, migrate, scratch_schema

REPORT = "INSERT INTO learning_reports(id, capability_id, body) VALUES (?, 'c', '{}')"


def scratch(url):
    with psycopg.connect(url) as conn:
        rows = conn.execute(
            "SELECT schema_name FROM control.workspace_schema_versions "
            "WHERE schema_name LIKE 'tmp\\_%' UNION "
            "SELECT nspname FROM pg_namespace WHERE nspname LIKE 'tmp\\_%'"
        )
        return {name for (name,) in rows}


def test_a_reused_scratch_schema_starts_empty_and_close_drops_it(database_url):
    db = database(database_url)
    with scratch_schema(database_url) as first:
        with db.connect(first) as conn:
            conn.execute(REPORT, ("a",))
        with scratch_schema(database_url) as other:
            assert other != first
    assert scratch(database_url) == {first, other}
    with scratch_schema(database_url) as second:
        assert second in {first, other}
        with db.connect(second) as conn:
            assert conn.execute("SELECT count(*) FROM learning_reports").fetchone()[0] == 0
            conn.execute(REPORT, ("b",))
            assert conn.execute("SELECT rowid FROM learning_reports").fetchone()[0] == 1
    close_database(database_url)
    assert scratch(database_url) == set()


def test_the_runtime_role_can_use_scratch_schemas_but_not_drop_workspaces(database_url):
    database(database_url)
    role, password = "faraday_test_" + secrets.token_hex(4), secrets.token_hex(16)
    scratch_name = "tmp_" + secrets.token_hex(8)
    with psycopg.connect(database_url, autocommit=True) as conn:
        conn.execute(
            sql.SQL("CREATE ROLE {} LOGIN PASSWORD {}").format(
                sql.Identifier(role), sql.Literal(password)
            )
        )
    try:
        migrate(database_url, runtime_login=role)
        login = make_conninfo(database_url, user=role, password=password)
        with psycopg.connect(login, autocommit=True) as conn:
            reports = sql.SQL("{}.learning_reports").format(sql.Identifier(scratch_name))
            conn.execute("SELECT control.provision_workspace(%s)", (scratch_name,))
            conn.execute(sql.SQL("INSERT INTO {} VALUES ('a', 'c', '{{}}')").format(reports))
            conn.execute("SELECT control.reset_scratch(%s)", (scratch_name,))
            assert not conn.execute(sql.SQL("SELECT * FROM {}").format(reports)).fetchall()
            conn.execute("SELECT control.drop_scratch(%s)", (scratch_name,))
            for refused in (
                "SELECT control.reset_scratch('home')",
                "SELECT control.drop_scratch('home')",
                "DROP SCHEMA home CASCADE",
                "CREATE TABLE home.extra (id TEXT)",
            ):
                with pytest.raises(psycopg.Error):
                    conn.execute(refused)
    finally:
        with psycopg.connect(database_url, autocommit=True) as conn:
            conn.execute(sql.SQL("DROP ROLE {}").format(sql.Identifier(role)))
