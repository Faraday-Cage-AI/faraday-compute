"""One-time copy of SQLite-era operator state into Postgres.

Reads ``state.sqlite3`` and ``workspaces/*/state.sqlite3`` read-only, copies every row
into the matching schema with its original ``rowid``, and verifies row counts and
content checksums before committing. Nothing is written when any check fails.
"""

from __future__ import annotations

import hashlib
import json
import re
import sqlite3
from contextlib import closing
from pathlib import Path

import psycopg
from psycopg import sql

from . import comparison_traces, dataset_history, inference_daily
from .db import CONTROL, HOME_SCHEMA, Connection, _check_url, _configure, workspace_schema
from .environment_data import EnvironmentStore

CONTROL_TABLES = {
    "workspaces",
    "workspace_members",
    "workspace_events",
    "billing_contacts",
    "billing_accounts",
    "billing_event_receipts",
    "budget_emails",
}
# Derived from the receipts and rebuilt after the copy, never copied.
DERIVED_TABLES = {"inference_budget_days", "inference_previous_values"}
BATCH = 1000


def sources(data_dir: Path) -> list[tuple[str, Path]]:
    """The SQLite files of one installation, each with the workspace it belongs to."""
    home = data_dir / "state.sqlite3"
    if not home.is_file():
        raise ValueError(f"No state.sqlite3 in {data_dir}")
    found = [("home", home)]
    folder = data_dir / "workspaces"
    if folder.is_dir():
        for item in sorted(folder.iterdir()):
            file = item / "state.sqlite3"
            if re.fullmatch(r"ws-[0-9a-f]{16}", item.name) and file.is_file():
                found.append((item.name, file))
    return found


def _open(file: Path):
    # immutable=1 would skip an uncheckpointed WAL; mode=ro still reads it.
    db = sqlite3.connect(file.resolve().as_uri() + "?mode=ro", uri=True)
    if db.execute("PRAGMA integrity_check").fetchall() != [("ok",)]:
        db.close()
        raise ValueError(f"{file} did not pass its integrity check")
    return db


def _normal(value):
    if isinstance(value, bytes | bytearray | memoryview):
        return {"bytes": bytes(value).hex()}
    if isinstance(value, float):
        return {"float": repr(value)}
    return value


def _digest(rows) -> tuple[int, str]:
    count, hasher = 0, hashlib.sha256()
    for row in rows:
        count += 1
        hasher.update(json.dumps([_normal(v) for v in row], separators=(",", ":")).encode())
        hasher.update(b"\n")
    return count, hasher.hexdigest()


def _target_columns(conn, schema, table):
    rows = conn.execute(
        "SELECT column_name FROM information_schema.columns "
        "WHERE table_schema=%s AND table_name=%s",
        (schema, table),
    ).fetchall()
    return {r[0] for r in rows}


def _copy_table(source, conn, schema, table):
    columns = [r[1] for r in source.execute(f'PRAGMA table_info("{table}")')]
    target = _target_columns(conn, schema, table)
    if not target:
        raise ValueError(f"Table {table} has no Postgres counterpart in {schema}")
    missing = [c for c in columns if c not in target]
    if missing:
        raise ValueError(f"{schema}.{table} lacks columns {missing}")
    if conn.execute(
        sql.SQL("SELECT EXISTS (SELECT 1 FROM {})").format(sql.Identifier(schema, table))
    ).fetchone()[0]:
        raise ValueError(f"{schema}.{table} already has rows; import into an empty database")
    keep_rowid = "rowid" in target and "rowid" not in columns
    names = columns + (["rowid"] if keep_rowid else [])
    select = ", ".join(f'"{c}"' for c in columns) + (", rowid" if keep_rowid else "")
    insert = sql.SQL("INSERT INTO {} ({}) VALUES ({})").format(
        sql.Identifier(schema, table),
        sql.SQL(", ").join(map(sql.Identifier, names)),
        sql.SQL(", ").join(sql.Placeholder() * len(names)),
    )
    order = "rowid" if keep_rowid else "1"
    cursor = source.execute(f'SELECT {select} FROM "{table}" ORDER BY {order}')
    with conn.cursor() as out:
        while batch := cursor.fetchmany(BATCH):
            out.executemany(insert, batch)
    expected = _digest(source.execute(f'SELECT {select} FROM "{table}" ORDER BY {order}'))
    readback = conn.execute(
        sql.SQL("SELECT {} FROM {} ORDER BY {}").format(
            sql.SQL(", ").join(map(sql.Identifier, names)),
            sql.Identifier(schema, table),
            sql.Identifier("rowid") if keep_rowid else sql.SQL("1"),
        )
    )
    actual = _digest(readback)
    if actual != expected:
        raise ValueError(
            f"{schema}.{table}: copied {actual[0]} rows, expected {expected[0]}, "
            "or the content checksum differs"
        )
    return expected[0]


def _reset_sequences(conn, schema):
    identities = conn.execute(
        "SELECT table_name, column_name FROM information_schema.columns "
        "WHERE table_schema=%s AND is_identity='YES'",
        (schema,),
    ).fetchall()
    for table, column in identities:
        conn.execute(
            sql.SQL(
                "SELECT setval(pg_get_serial_sequence({}, {}), max({col})) FROM {tbl} "
                "HAVING max({col}) IS NOT NULL"
            ).format(
                sql.Literal(f'"{schema}"."{table}"'),
                sql.Literal(column),
                col=sql.Identifier(column),
                tbl=sql.Identifier(schema, table),
            )
        )


def _daily_triggers(conn, schema, *, enable):
    action = sql.SQL("ENABLE" if enable else "DISABLE")
    for table in inference_daily.TABLES:
        conn.execute(
            sql.SQL("ALTER TABLE {} {} TRIGGER USER").format(sql.Identifier(schema, table), action)
        )


def import_sqlite(url: str, data_dir: Path, *, tenant: str = "demo") -> dict[str, dict[str, int]]:
    """Copy an installation into an empty, migrated database. Returns rows per table."""
    _check_url(url)
    files = sources(data_dir)
    report: dict[str, dict[str, int]] = {}
    with psycopg.connect(url, prepare_threshold=None) as conn:
        _configure(conn)
        if conn.execute("SELECT to_regclass('control.schema_migrations')").fetchone()[0] is None:
            raise ValueError("Run `faraday db migrate` before importing")
        for space, file in files:
            schema = workspace_schema(space)
            with closing(_open(file)) as source:
                if space != HOME_SCHEMA:
                    conn.execute("SELECT control.provision_workspace(%s)", (schema,))
                tables = [
                    r[0]
                    for r in source.execute(
                        "SELECT name FROM sqlite_master WHERE type='table' "
                        "AND name NOT LIKE 'sqlite_%' ORDER BY name"
                    )
                    if r[0] not in DERIVED_TABLES
                ]
                # Row-by-row index maintenance would dominate a large copy; rebuild once.
                _daily_triggers(conn, schema, enable=False)
                for table in tables:
                    target = CONTROL if space == HOME_SCHEMA and table in CONTROL_TABLES else schema
                    count = _copy_table(source, conn, target, table)
                    report.setdefault(target, {})[table] = count
                _daily_triggers(conn, schema, enable=True)
                _reset_sequences(conn, schema)
                conn.execute(sql.SQL("SET LOCAL search_path TO {}").format(sql.Identifier(schema)))
                rebuilt = Connection(conn, schema)
                rebuilt._transaction = rebuilt._locked = True
                inference_daily.rebuild(rebuilt)
                conn.execute("SET LOCAL search_path TO DEFAULT")
                legacy = {"comparison_trace_sources", "environment_dataset_runs"} - set(tables)
                if legacy:
                    conn.execute(
                        sql.SQL("SET LOCAL search_path TO {}").format(sql.Identifier(schema))
                    )
                    wrapper = Connection(conn, schema)
                    wrapper._transaction = wrapper._locked = True
                    if "comparison_trace_sources" in legacy:
                        comparison_traces.backfill(wrapper)
                    if "environment_dataset_runs" in legacy:
                        # Workspace apps run with the workspace ID as their tenant.
                        folder = data_dir / tenant if space == HOME_SCHEMA else file.parent / space
                        dataset_history.backfill(wrapper, EnvironmentStore(folder / "sources"))
                    conn.execute("SET LOCAL search_path TO DEFAULT")
        _reset_sequences(conn, CONTROL)
        # Workspaces that had no state file still need their schema.
        for (space,) in conn.execute(
            "SELECT id FROM control.workspaces WHERE id <> 'home'"
        ).fetchall():
            conn.execute("SELECT control.provision_workspace(%s)", (workspace_schema(space),))
    return report
