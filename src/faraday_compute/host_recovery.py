"""Match a stopped operator's files to logical PostgreSQL state across a restore."""

from __future__ import annotations

import hashlib
import json
from datetime import UTC

import psycopg
from psycopg import sql

from . import db, db_verify


def _table(conn, schema, name):
    # Sort fixed-size hashes on the server. Physical order changes across restores.
    # Hash each occurrence so deleting a duplicate also changes the result.
    query = sql.SQL("""
        SELECT sha256(convert_to(to_jsonb(t)::text, 'UTF8'))
        FROM {} AS t ORDER BY 1
    """).format(sql.Identifier(schema, name))
    digest = hashlib.sha256()
    count = 0
    with conn.cursor(name="recovery_table") as rows:
        rows.execute(query)
        for (row,) in rows:
            digest.update(row)
            count += 1
    return count, digest.hexdigest()


def _snapshot(conn):
    conn.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY")
    conn.execute("SET LOCAL search_path TO pg_catalog")
    conn.execute("SET LOCAL row_security = off")
    conn.execute("SET LOCAL TIME ZONE 'UTC'")
    conn.execute("SET LOCAL bytea_output = 'hex'")
    conn.execute("SET LOCAL statement_timeout = '60s'")
    at = conn.execute("SELECT clock_timestamp()").fetchone()[0].astimezone(UTC)
    db_verify._check_runtime(conn)
    schemas = {db.HOME_SCHEMA}
    schemas.update(
        db.workspace_schema(k) for (k,) in conn.execute("SELECT id FROM control.workspaces")
    )
    db_verify._check_schemas(conn, schemas)
    for schema in sorted(schemas):
        db_verify._check_daily(conn, schema)
    # The installer owns the private migration SQL. The version ledgers are
    # readable and checked above. Temporary scratch schemas are not workspaces.
    tables = conn.execute(
        """
        SELECT n.nspname, c.relname
        FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace
        WHERE n.nspname::text = ANY(%s::text[]) AND c.relkind IN ('r','p')
          AND NOT c.relispartition
          AND (n.nspname, c.relname) <> ('control', 'workspace_migrations')
        """,
        (sorted(schemas | {db.CONTROL}),),
    ).fetchall()
    digest = hashlib.sha256()
    total = 0
    for schema, name in sorted(tables):
        count, fingerprint = _table(conn, schema, name)
        digest.update(
            json.dumps([schema, name, count, fingerprint], separators=(",", ":")).encode()
        )
        total += count
    return at, dict(tables=len(tables), rows=total, sha256=digest.hexdigest())


def snapshot(url):
    try:
        db._check_url(url)
    except (ValueError, RuntimeError):
        raise ValueError("A direct PostgreSQL runtime connection is required") from None
    try:
        with psycopg.connect(url, prepare_threshold=None, connect_timeout=10) as conn:
            return _snapshot(conn)
    except psycopg.Error:
        raise ValueError("Cannot verify PostgreSQL recovery state with the runtime login") from None
