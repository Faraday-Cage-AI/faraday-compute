"""SQLite-era state imports into Postgres with every row and value verified."""

import json
import sqlite3
from contextlib import closing
from pathlib import Path

import psycopg
import pytest

from faraday_compute.config import Settings
from faraday_compute.db import CONTROL
from faraday_compute.db_import import CONTROL_TABLES, import_sqlite
from faraday_compute.source_data import encode, sha
from faraday_compute.store import Store
from faraday_compute.workspaces import WorkspaceDirectory

SCHEMA = (Path(__file__).parent / "fixtures" / "sqlite_state_schema.sql").read_text()
SPACE = "ws-0123456789abcdef"

pytestmark = pytest.mark.usefixtures("database_url")


def value(kind, table, column, index):
    kind = kind.upper()
    if "INT" in kind:
        return index if index < 3 else 2**62 + index  # Beyond 32 bits, as budgets use.
    if "REAL" in kind:
        return index + 0.1
    if "BLOB" in kind:
        return bytes([index, 0, 255])
    return f"{table}.{column}.{index}-é"


def build(file, *, control):
    with closing(sqlite3.connect(file)) as db:
        db.executescript(SCHEMA)
        tables = [
            r[0]
            for r in db.execute(
                "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'"
            )
        ]
        for table in tables:
            if table in CONTROL_TABLES and not control:
                db.execute(f'DROP TABLE "{table}"')
                continue
            columns = db.execute(f'PRAGMA table_info("{table}")').fetchall()
            for index in (1, 2, 3):
                row = [
                    None
                    if not c[3] and index == 2 and not c[5]
                    else value(c[2], table, c[1], index)
                    for c in columns
                ]
                try:
                    db.execute(f'INSERT INTO "{table}" VALUES ({",".join("?" * len(row))})', row)
                except sqlite3.IntegrityError:
                    pass  # Single-row tables keep one row.
            if table == "workspaces":
                db.execute("DELETE FROM workspaces")
                db.execute("INSERT INTO workspaces VALUES ('home','Home','home')")
                db.execute(f"INSERT INTO workspaces VALUES ('{SPACE}','Two','two')")
        db.execute("DELETE FROM capabilities WHERE rowid=2")  # A gap must survive.
        db.commit()


@pytest.fixture
def installation(tmp_path):
    build(tmp_path / "state.sqlite3", control=True)
    (tmp_path / "workspaces" / SPACE).mkdir(parents=True)
    build(tmp_path / "workspaces" / SPACE / "state.sqlite3", control=False)
    return tmp_path


def migrated(url):
    from faraday_compute.db import database

    database(url)  # Creates the test database from the migrated template.
    return url


def counts(file):
    with closing(sqlite3.connect(file)) as db:
        return {
            r[0]: db.execute(f'SELECT count(*) FROM "{r[0]}"').fetchone()[0]
            for r in db.execute(
                "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'"
            )
        }


def test_import_copies_every_table_and_keeps_order(installation, database_url, tmp_path):
    report = import_sqlite(migrated(database_url), installation)
    home = counts(installation / "state.sqlite3")
    space = counts(installation / "workspaces" / SPACE / "state.sqlite3")
    assert report["control"] == {t: home[t] for t in CONTROL_TABLES}
    assert report["home"] == {t: n for t, n in home.items() if t not in CONTROL_TABLES}
    assert report["ws_0123456789abcdef"] == space
    settings = Settings(data_dir=tmp_path / "check", token="t" * 40)
    store = Store(settings)
    with store.connection() as db:
        rows = db.execute("SELECT rowid, id FROM capabilities ORDER BY rowid").fetchall()
        assert [r[0] for r in rows] == [1, 3]
        # Sequences continue after the imported rows instead of colliding with them.
        db.execute("INSERT INTO plans (id, status, body) VALUES ('new','draft','{}')")
        assert db.execute("SELECT rowid FROM plans WHERE id='new'").fetchone()[0] == 4
    assert WorkspaceDirectory(settings).ids() == [SPACE]
    with Store(settings, schema="ws_0123456789abcdef").connection() as db:
        big = db.execute("SELECT version FROM capabilities WHERE rowid=3").fetchone()[0]
        assert big == 2**62 + 3


def test_import_refuses_a_database_that_already_has_rows(installation, database_url):
    url = migrated(database_url)
    import_sqlite(url, installation)
    with pytest.raises(ValueError, match="already has rows"):
        import_sqlite(url, installation)


def test_import_rolls_back_everything_on_a_failure(installation, database_url):
    url = migrated(database_url)
    with closing(sqlite3.connect(installation / "workspaces" / SPACE / "state.sqlite3")) as db:
        db.execute("CREATE TABLE unknown_legacy (id TEXT)")
        db.commit()
    with pytest.raises(ValueError, match="unknown_legacy"):
        import_sqlite(url, installation)
    with psycopg.connect(url) as conn:
        assert conn.execute("SELECT count(*) FROM home.plans").fetchone()[0] == 0
        assert conn.execute("SELECT count(*) FROM control.workspaces").fetchone()[0] == 0


def test_import_indexes_reports_that_predate_dataset_history(installation, database_url):
    payload = {
        "schema_version": 1,
        "kind": "environments",
        "files": {"records.jsonl": "0" * 64},
        "dataset_id": "d" * 64,
    }
    env = sha(encode(payload))
    reports = [
        ("run-1", json.dumps({"plan": {"environment_id": env}})),
        ("run-2", json.dumps({"plan": {"environment_id": "e" * 64}})),  # Its copy is gone.
    ]
    homes = {
        installation / "state.sqlite3": installation / "demo",
        installation / "workspaces" / SPACE / "state.sqlite3": installation
        / "workspaces"
        / SPACE
        / SPACE,
    }
    for file, home in homes.items():
        folder = home / "sources" / "environments" / env
        folder.mkdir(parents=True)
        (folder / "manifest.json").write_bytes(encode({**payload, "id": env}))
        with closing(sqlite3.connect(file)) as db:
            db.execute("DROP TABLE environment_dataset_runs")
            db.execute("DELETE FROM environment_benchmarks")
            db.executemany("INSERT INTO environment_benchmarks VALUES (?,?)", reports)
            db.commit()
    import_sqlite(migrated(database_url), installation, tenant="demo")
    with psycopg.connect(database_url) as conn:
        for schema in ("home", "ws_0123456789abcdef"):
            rows = conn.execute(
                f"SELECT run_id, dataset_id, environment_id FROM {schema}.environment_dataset_runs"
            ).fetchall()
            assert rows == [("run-1", "d" * 64, env)]


def test_import_keeps_budget_email_enrollment_marks_and_handoffs(
    installation, database_url, tmp_path
):
    rows = [
        (
            "local",
            "home",
            "m1",
            1,
            3,
            "2025-12-01",
            '{"workspace": 1}',
            "a" * 32,
            "t",
            "unconfirmed",
            9,
        ),
        ("local", "home", "m2", 0, 2, None, "{}", None, None, "accepted", 0),
    ]
    with closing(sqlite3.connect(installation / "state.sqlite3")) as db:
        db.execute("DELETE FROM budget_emails")
        db.executemany(f"INSERT INTO budget_emails VALUES ({','.join('?' * 11)})", rows)
        db.commit()
    import_sqlite(migrated(database_url), installation)
    settings = Settings(data_dir=tmp_path / "check", token="t" * 40)
    with Store(settings, schema=CONTROL).connection() as db:
        copied = db.execute("SELECT * FROM budget_emails ORDER BY member").fetchall()
    assert [tuple(r) for r in copied] == rows


def test_check_and_import_keep_each_workspaces_compute_holds(
    installation, database_url, monkeypatch
):
    from typer.testing import CliRunner

    from faraday_compute.db_cli import db_app

    files = [installation / "state.sqlite3", installation / "workspaces" / SPACE / "state.sqlite3"]
    for index, file in enumerate(files, 1):
        with closing(sqlite3.connect(file)) as db:
            db.execute("DELETE FROM managed_compute_holds")
            db.executemany(
                "INSERT INTO managed_compute_holds VALUES (?,?,?,?,?,?)",
                [
                    ("private-id", "training", 900000, 100000 * index, None, 1),
                    ("private-id", "serving", 900000, 0, 4500 * index, 2),
                ],
            )
            db.commit()
    with monkeypatch.context() as env:
        env.delenv("FARADAY_DATABASE_URL", raising=False)
        env.delenv("FARADAY_DATABASE_URL_FILE", raising=False)
        result = CliRunner().invoke(db_app, ["check-sqlite", "--data-dir", str(installation)])
    assert result.exit_code == 0, result.output
    assert json.loads(result.output) == {
        "state_files": 2,
        "tables": sum(len(counts(f)) for f in files),
        "open_compute_holds": 2,
    }
    import_sqlite(migrated(database_url), installation)
    with psycopg.connect(database_url) as conn:
        for index, schema in enumerate(("home", "ws_0123456789abcdef"), 1):
            rows = conn.execute(
                f"SELECT stage, held_micro, charge_micro FROM {schema}.managed_compute_holds "
                "ORDER BY stage"
            ).fetchall()
            assert rows == [("serving", 0, 4500 * index), ("training", 100000 * index, None)]


@pytest.mark.parametrize("kind", ["hard_link", "file_link", "directory_link", "unregistered"])
def test_check_and_import_reject_ambiguous_workspace_state(installation, database_url, kind):
    from faraday_compute.sqlite_sources import inspect_sqlite

    home = installation / "state.sqlite3"
    folder = installation / "workspaces" / SPACE
    file = folder / "state.sqlite3"
    if kind == "directory_link":
        folder.rename(installation / "backup")
        folder.symlink_to(installation / "backup", target_is_directory=True)
    elif kind == "unregistered":
        with closing(sqlite3.connect(home)) as db:
            db.execute("DELETE FROM workspaces WHERE id=?", (SPACE,))
            db.commit()
    else:
        file.unlink()
        if kind == "file_link":
            file.symlink_to(home)
        else:
            file.hardlink_to(home)
    url = migrated(database_url)
    for action in (lambda: inspect_sqlite(installation), lambda: import_sqlite(url, installation)):
        with pytest.raises(ValueError, match="regular|same state|symbolic|missing"):
            action()
    with psycopg.connect(url) as conn:
        assert conn.execute("SELECT count(*) FROM home.plans").fetchone()[0] == 0


def test_commit_to_wal_during_copy_aborts_the_entire_import(
    installation, database_url, monkeypatch
):
    from faraday_compute import db_import

    home = installation / "state.sqlite3"
    with closing(sqlite3.connect(home)) as writer:
        assert writer.execute("PRAGMA journal_mode=WAL").fetchone()[0] == "wal"
        copy_table = db_import._copy_table

        def concurrent_change(source, conn, schema, table):
            count = copy_table(source, conn, schema, table)
            if schema == "home" and table == "managed_compute_holds":
                writer.execute("UPDATE managed_compute_holds SET held_micro=0")
                writer.commit()
            return count

        monkeypatch.setattr(db_import, "_copy_table", concurrent_change)
        with pytest.raises(ValueError, match="changed during"):
            import_sqlite(migrated(database_url), installation)
    with psycopg.connect(database_url) as conn:
        assert conn.execute("SELECT count(*) FROM home.managed_compute_holds").fetchone()[0] == 0
        assert conn.execute("SELECT count(*) FROM control.workspaces").fetchone()[0] == 0


@pytest.fixture
def restricted_url(database_url):
    import secrets
    from urllib.parse import urlsplit

    from psycopg import sql

    from faraday_compute.db import migrate

    migrated(database_url)
    role = "cutover_" + secrets.token_hex(8)
    password = secrets.token_hex(16)
    parts = urlsplit(database_url)
    host = parts.netloc.rsplit("@", 1)[-1]
    with psycopg.connect(database_url, autocommit=True) as owner:
        owner.execute(
            sql.SQL("CREATE ROLE {} LOGIN PASSWORD {}").format(
                sql.Identifier(role), sql.Literal(password)
            )
        )
        try:
            migrate(database_url, runtime_login=role)
            yield parts._replace(netloc=f"{role}:{password}@{host}").geturl()
        finally:
            owner.execute(sql.SQL("DROP ROLE {}").format(sql.Identifier(role)))


def test_check_runtime_is_read_only_and_requires_the_restricted_login(
    installation, database_url, restricted_url, monkeypatch
):
    from typer.testing import CliRunner

    from faraday_compute import db, host_recovery
    from faraday_compute.db_cli import db_app

    import_sqlite(database_url, installation)
    runner = CliRunner()
    refused = runner.invoke(db_app, ["check-runtime"])
    assert refused.exit_code == 1 and "restricted Studio runtime login" in refused.output
    before = host_recovery.snapshot(restricted_url)[1]
    monkeypatch.setenv("FARADAY_DATABASE_URL", restricted_url)
    result = runner.invoke(db_app, ["check-runtime"])
    assert result.exit_code == 0, result.output
    assert json.loads(result.output) == {
        "workspaces": 2,
        "control_migrations": len(db._migrations(db.CONTROL)),
        "workspace_migrations": len(db._migrations("workspace")),
    }
    assert host_recovery.snapshot(restricted_url)[1] == before


def test_check_runtime_suppresses_connection_details(monkeypatch):
    from typer.testing import CliRunner

    from faraday_compute.db_cli import db_app

    def unavailable(*args, **kwargs):
        raise psycopg.OperationalError("connection to private-lab failed")

    with monkeypatch.context() as patch:
        patch.setattr(psycopg, "connect", unavailable)
        patch.setenv("FARADAY_DATABASE_URL", "postgresql://private-lab/db")
        result = CliRunner().invoke(db_app, ["check-runtime"])
    assert result.exit_code == 1 and "Could not check the database" in result.output
    assert "private-lab" not in result.output


@pytest.mark.parametrize(
    ("trigger", "table", "change"),
    [
        ("remove_ineligible_prompt_reviews", "prompt_reply_reviews", "status='revoked'"),
        ("remove_ineligible_reply_reviews", "environment_reply_reviews", "redactions=1"),
    ],
)
def test_check_runtime_finds_stale_reviews_after_trigger_repair(
    database_url, restricted_url, trigger, table, change
):
    from faraday_compute.db_verify import check_runtime

    with psycopg.connect(database_url) as owner:
        owner.execute("SET LOCAL search_path TO home, pg_catalog")
        owner.execute("""
            INSERT INTO traces
                (id,project,trace_id,digest,status,created_at,expires_at,body,redactions)
            SELECT id,'test',id,'digest','pending','2026-01-01','2030-01-01','{}',0
            FROM (VALUES ('a'),('b')) AS pair(id)
        """)
        owner.execute("INSERT INTO environment_benchmarks (id,body) VALUES ('run','{}')")
        owner.execute(
            "INSERT INTO prompt_comparisons (id,body,created_at) VALUES ('run','{}','2026-01-01')"
        )
        owner.execute(
            f"INSERT INTO {table} (id,run_id,pair_digest,reviewer,first_trace,second_trace,swapped,"
            "decision,revision,reviewed_at) VALUES ('r','run','pair','reviewer','a','b',0,"
            "'neither','Edited','2026-01-02')"
        )
    assert check_runtime(restricted_url)["workspaces"] == 1
    with psycopg.connect(database_url) as owner:
        owner.execute(f"ALTER TABLE home.traces DISABLE TRIGGER {trigger}")
        owner.execute(f"UPDATE home.traces SET {change} WHERE id='b'")
        owner.execute(f"ALTER TABLE home.traces ENABLE TRIGGER {trigger}")
    with pytest.raises(ValueError, match="ineligible traces"):
        check_runtime(restricted_url)


def test_verify_import_uses_runtime_login_before_first_write(
    installation, database_url, restricted_url, monkeypatch
):
    from typer.testing import CliRunner

    from faraday_compute.db_cli import db_app
    from faraday_compute.sqlite_sources import inspect_sqlite

    report = import_sqlite(database_url, installation)
    arguments = ["verify-import", "--data-dir", str(installation)]
    refused = CliRunner().invoke(db_app, arguments)
    assert refused.exit_code == 1 and "restricted Studio runtime login" in refused.output
    monkeypatch.setenv("FARADAY_DATABASE_URL", restricted_url)
    result = CliRunner().invoke(db_app, arguments)
    assert result.exit_code == 0, result.output
    assert json.loads(result.output) == {
        "workspaces": 2,
        "tables": sum(len(counts) for counts in report.values()),
        "rows": sum(sum(counts.values()) for counts in report.values()),
        "open_compute_holds": inspect_sqlite(installation)["open_compute_holds"],
    }


@pytest.mark.parametrize(
    ("change", "failure"),
    [
        ("UPDATE ws_0123456789abcdef.managed_compute_holds SET held_micro=0", "checksum"),
        ("UPDATE home.traces SET body='changed'", "checksum"),
        ("UPDATE control.workspace_members SET role='operator'", "checksum"),
        ("UPDATE home.inference_budget_days SET held_fraction=held_fraction+1", "totals"),
        ("ALTER TABLE home.inference_requests DISABLE TRIGGER daily_requests_apply", "triggers"),
        (
            "ALTER TABLE ws_0123456789abcdef.traces "
            "DISABLE TRIGGER remove_ineligible_prompt_reviews",
            "Reply review cleanup",
        ),
        (
            "REVOKE DELETE ON home.environment_reply_reviews FROM faraday_runtime",
            "Reply review cleanup",
        ),
        ("REVOKE UPDATE ON home.managed_compute_holds FROM faraday_runtime", "write privileges"),
        ("REVOKE USAGE ON SEQUENCE home.plans_rowid_seq FROM faraday_runtime", "sequence grants"),
        ("GRANT CREATE ON SCHEMA home TO faraday_runtime", "schema privileges"),
        ("DELETE FROM control.workspace_schema_versions WHERE schema_name='home'", "migrations"),
        ("CREATE SCHEMA ws_aaaaaaaaaaaaaaaa", "schemas"),
    ],
)
def test_verify_import_rejects_drift(installation, database_url, restricted_url, change, failure):
    from faraday_compute.db_verify import verify_import

    import_sqlite(database_url, installation)
    with psycopg.connect(database_url) as owner:
        owner.execute(change)
    with pytest.raises(ValueError, match=failure):
        verify_import(restricted_url, installation)


@pytest.mark.parametrize("function", ["provision_workspace", "reset_scratch", "drop_scratch"])
def test_verify_import_checks_workspace_functions(
    installation, database_url, restricted_url, function
):
    from psycopg import sql

    from faraday_compute.db_verify import verify_import

    import_sqlite(database_url, installation)
    with psycopg.connect(database_url) as owner:
        owner.execute(
            sql.SQL("REVOKE EXECUTE ON FUNCTION {}(text) FROM faraday_runtime").format(
                sql.Identifier("control", function)
            )
        )
    with pytest.raises(ValueError, match="function grants"):
        verify_import(restricted_url, installation)


def test_verify_import_rejects_read_only_target(installation, database_url, restricted_url):
    from faraday_compute.db_verify import verify_import

    import_sqlite(database_url, installation)
    separator = "&" if "?" in restricted_url else "?"
    read_only = restricted_url + separator + "options=-c%20default_transaction_read_only%3Don"
    with pytest.raises(ValueError, match="writable Postgres primary"):
        verify_import(read_only, installation)


def test_verify_import_checks_workspaces_without_a_legacy_file(
    installation, database_url, restricted_url
):
    from faraday_compute.db_verify import verify_import

    with closing(sqlite3.connect(installation / "state.sqlite3")) as source:
        source.execute("INSERT INTO workspaces VALUES ('ws-aaaaaaaaaaaaaaaa','New','new')")
        source.commit()
    import_sqlite(database_url, installation)
    assert verify_import(restricted_url, installation)["workspaces"] == 3
    with psycopg.connect(database_url) as owner:
        owner.execute(
            "INSERT INTO ws_aaaaaaaaaaaaaaaa.managed_compute_holds "
            "VALUES ('unrelated', 'training', 100, 100, NULL, 0)"
        )
    with pytest.raises(ValueError, match="extra records"):
        verify_import(restricted_url, installation)


def test_paired_restore_checks_workspace_rows_before_copying(
    installation, database_url, restricted_url, tmp_path, monkeypatch
):
    from typer.testing import CliRunner

    from faraday_compute.hosting import hosting

    import_sqlite(database_url, installation)
    data = tmp_path / "artifacts"
    data.mkdir()
    (data / "verified").write_bytes(b"fixture")
    dest = tmp_path / "recovery"
    monkeypatch.setenv("FARADAY_DATABASE_URL", restricted_url)
    monkeypatch.setenv("FARADAY_DATA_DIR", str(data))
    run = CliRunner()
    result = run.invoke(hosting, ["backup", str(dest), "--pair-postgres"])
    assert result.exit_code == 0, result.output
    content = (dest / "faraday-backup.json").read_text()
    assert restricted_url not in content and "managed_compute_holds" not in content
    manifest = json.loads(content)
    assert manifest["postgres"]["state"]["tables"] > 100
    assert manifest["postgres"]["state"]["rows"] > 0
    assert manifest["postgres"]["restore_at"].endswith("+00:00")
    assert run.invoke(hosting, ["verify-backup", str(dest)]).exit_code == 0
    current = ["verify-backup", str(dest), "--current"]
    result = run.invoke(hosting, current)
    assert result.exit_code == 0, result.output
    (data / "verified").write_bytes(b"updated")
    result = run.invoke(hosting, current)
    assert result.exit_code == 1 and "artifact files" in result.output
    assert "PostgreSQL records" not in result.output
    (data / "verified").unlink()
    restore = ["restore", str(dest), "--require-postgres"]
    result = run.invoke(hosting, restore)
    assert result.exit_code == 0, result.output
    assert (data / "verified").read_bytes() == b"fixture"
    with psycopg.connect(database_url) as conn:
        conn.execute("UPDATE ws_0123456789abcdef.managed_compute_holds SET held_micro=0")
    result = run.invoke(hosting, current)
    assert result.exit_code == 1 and "PostgreSQL records" in result.output
    assert "artifact files" not in result.output and restricted_url not in result.output
    (data / "verified").unlink()
    result = run.invoke(hosting, restore)
    assert result.exit_code == 1 and "records differ" in result.output
    assert not (data / "verified").exists() and not (data / ".restore-in-progress").exists()
    assert restricted_url not in result.output
