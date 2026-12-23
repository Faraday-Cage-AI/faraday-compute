"""Check a Studio installation or offline SQLite cutover through the runtime login."""

from pathlib import Path

import psycopg
from psycopg import sql

from . import db, inference_daily
from .db_import import CONTROL_TABLES, DERIVED_TABLES, _table_queries, _verify_table
from .sqlite_sources import snapshot, sources

# These two indexes can be built from legacy artifacts during import.
_BACKFILLED = {"comparison_trace_sources", "environment_dataset_runs"}
_DAILY_TRIGGERS = {
    "daily_requests_apply",
    "daily_requests_capture",
    "daily_reservations_apply",
    "daily_reservations_capture",
    "daily_events_apply",
    "daily_events_capture_insert",
    "daily_events_capture_update",
    "daily_events_capture_delete",
}


def _check_runtime(conn):
    if not conn.execute(
        """
        SELECT session_user = current_user AND rolcanlogin AND rolinherit
          AND NOT (rolsuper OR rolcreatedb OR rolcreaterole OR rolreplication OR rolbypassrls)
          AND NOT has_database_privilege(current_database(), 'CREATE')
          AND pg_has_role(%s, 'USAGE')
        FROM pg_roles WHERE rolname = session_user
    """,
        (db.RUNTIME_ROLE,),
    ).fetchone()[0]:
        raise ValueError("Use the restricted Studio runtime login for verification")
    if conn.execute(
        "SELECT pg_is_in_recovery() OR current_setting('default_transaction_read_only') = 'on'"
    ).fetchone()[0]:
        raise ValueError("Studio needs a writable Postgres primary")
    versions = {
        version for (version,) in conn.execute("SELECT version FROM control.schema_migrations")
    }
    if versions != {v for v, _ in db._migrations(db.CONTROL)}:
        raise ValueError("Control migrations do not match this release")
    # Inspect privileges without creating or resetting a workspace in the stopped target.
    if not conn.execute("""
        SELECT has_function_privilege('control.provision_workspace(text)', 'EXECUTE')
           AND has_function_privilege('control.reset_scratch(text)', 'EXECUTE')
           AND has_function_privilege('control.drop_scratch(text)', 'EXECUTE')
    """).fetchone()[0]:
        raise ValueError("Missing runtime function grants for workspaces and dataset checks")


def _check_schemas(conn, schemas):
    actual = set(
        conn.execute(
            "SELECT schema_name, version FROM control.workspace_schema_versions "
            "WHERE schema_name !~ '^tmp_[0-9a-f]{16}$'"
        )
    )
    expected = {(s, v) for v, _ in db._migrations("workspace") for s in schemas}
    if actual != expected:
        raise ValueError("Workspace migrations do not match the source and release")
    access = conn.execute("""
        SELECT nspname, has_schema_privilege(oid, 'USAGE'), has_schema_privilege(oid, 'CREATE')
        FROM pg_namespace WHERE nspname IN ('control','home') OR nspname ~ '^ws_[0-9a-f]{16}$'
    """).fetchall()
    if {name for name, _, _ in access} != schemas | {db.CONTROL}:
        raise ValueError("Unexpected or missing workspace schemas")
    if any(not usable or writable for _, usable, writable in access):
        raise ValueError("Incorrect runtime schema privileges")
    if conn.execute(
        """
        SELECT 1 FROM pg_class c JOIN pg_namespace n ON n.oid=c.relnamespace
        WHERE c.relkind = 'S' AND n.nspname::text = ANY(%s::text[])
          AND NOT (has_sequence_privilege(c.oid, 'USAGE')
               AND has_sequence_privilege(c.oid, 'SELECT'))
        LIMIT 1
    """,
        (sorted(schemas | {db.CONTROL}),),
    ).fetchone():
        raise ValueError("Missing runtime sequence grants")
    if not db.review_cleanup_ready(conn):
        raise ValueError(db.REVIEW_CLEANUP_ERROR)
    for schema in sorted(schemas):
        # Restoring the trigger does not fix missed deletions. Test both sides
        # of each pair using only identifiers and eligibility flags.
        stale = sql.SQL("""
            WITH reviews AS (
                SELECT first_trace, second_trace FROM {s}.environment_reply_reviews
                UNION ALL
                SELECT first_trace, second_trace FROM {s}.prompt_reply_reviews
            )
            SELECT 1 FROM reviews r
            LEFT JOIN {s}.traces a ON a.id = r.first_trace
            LEFT JOIN {s}.traces b ON b.id = r.second_trace
            WHERE a.status IS DISTINCT FROM 'pending' OR a.redactions <> 0
               OR b.status IS DISTINCT FROM 'pending' OR b.redactions <> 0
            LIMIT 1
        """).format(s=sql.Identifier(schema))
        if conn.execute(stale).fetchone():
            raise ValueError("Reply reviews still reference ineligible traces")


def _check_daily(conn, schema):
    # A restored index can match perfectly yet stop updating on the very next request.
    enabled = {
        name
        for (name,) in conn.execute(
            """
        SELECT t.tgname FROM pg_trigger t
        JOIN pg_class c ON c.oid = t.tgrelid
        JOIN pg_namespace n ON n.oid = c.relnamespace
        WHERE n.nspname = %s AND c.relname::text = ANY(%s::text[]) AND t.tgenabled IN ('O','A')
    """,
            (schema, list(inference_daily.TABLES)),
        )
    }
    if _DAILY_TRIGGERS - enabled:
        raise ValueError("Missing or disabled inference accounting triggers")
    totals = sql.SQL(", ").join(
        sql.SQL("SUM({})").format(sql.Identifier(f)) for f in inference_daily.FIELDS
    )
    fields = sql.SQL(", ").join(map(sql.Identifier, inference_daily.FIELDS))
    # Comparing request counts alone misses changed charges and released holds.
    check = sql.SQL("""
        WITH expected AS (
            SELECT budget, day, {totals} FROM {s}.inference_receipt_values GROUP BY budget, day
        ), actual AS (
            SELECT budget, day, {fields} FROM {s}.inference_budget_days
        )
        SELECT EXISTS (
            (TABLE expected EXCEPT TABLE actual) UNION ALL (TABLE actual EXCEPT TABLE expected)
        ) OR EXISTS (SELECT 1 FROM {s}.inference_previous_values)
          OR EXISTS (SELECT 1 FROM {s}.inference_touched_requests)
    """).format(s=sql.Identifier(schema), totals=totals, fields=fields)
    if conn.execute(check).fetchone()[0]:
        raise ValueError("Inference totals differ from the restored receipts")


def _check_tables(conn, schema, copied):
    # A registered workspace without a state file must still be empty. Never let an
    # old database contribute extra credentials, holds or grants to the new host.
    if schema == db.CONTROL:
        # Postgres-only share links cannot be part of a SQLite restore. The
        # runtime role only appends events and updates limits on existing grants.
        if not conn.execute("""
           SELECT has_table_privilege('control.checkpoint_shares','INSERT')
               AND has_column_privilege('control.checkpoint_shares','committed_micro','UPDATE')
               AND has_column_privilege('control.checkpoint_shares','revoked_at','UPDATE')
               AND has_table_privilege('control.checkpoint_share_events','INSERT')
        """).fetchone()[0]:
            raise ValueError("Missing runtime grant privileges")
        if conn.execute("SELECT 1 FROM control.checkpoint_shares LIMIT 1").fetchone():
            raise ValueError("Postgres has extra records absent from the SQLite backup")
    tables = set()
    for name, writable in conn.execute(
        """
        SELECT c.relname, has_table_privilege(c.oid, 'INSERT')
            AND has_table_privilege(c.oid, 'UPDATE') AND has_table_privilege(c.oid, 'DELETE')
        FROM pg_class c JOIN pg_namespace n ON n.oid=c.relnamespace
        WHERE n.nspname=%s AND c.relkind IN ('r','p')
    """,
        (schema,),
    ):
        if schema == db.CONTROL and name not in CONTROL_TABLES:
            continue
        if not writable:
            raise ValueError("Missing runtime write privileges on restored tables")
        tables.add(name)
    if schema != db.CONTROL and copied:
        tables -= DERIVED_TABLES | _BACKFILLED
    for table in sorted(tables - copied):
        query = sql.SQL("SELECT 1 FROM {} LIMIT 1").format(sql.Identifier(schema, table))
        if conn.execute(query).fetchone():
            raise ValueError("Postgres has extra records absent from the SQLite backup")


def _verified_workspaces(conn):
    """Check an existing installation, including its recorded inference charges."""
    _check_runtime(conn)
    schemas = {db.HOME_SCHEMA}
    schemas.update(
        db.workspace_schema(k) for (k,) in conn.execute("SELECT id FROM control.workspaces")
    )
    _check_schemas(conn, schemas)
    for schema in sorted(schemas):
        _check_daily(conn, schema)
    return schemas


def check_runtime(url: str) -> dict[str, int]:
    """Check this release against the existing database with no writes or model requests."""
    try:
        db._check_url(url)
    except (RuntimeError, ValueError):
        raise ValueError("Use the direct Postgres endpoint with the Studio runtime login") from None
    try:
        with psycopg.connect(url, prepare_threshold=None, connect_timeout=10) as conn:
            conn.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY")
            conn.execute("SET LOCAL search_path TO pg_catalog")
            conn.execute("SET LOCAL row_security = off")
            conn.execute("SET LOCAL statement_timeout = '30s'")
            schemas = _verified_workspaces(conn)
    except psycopg.Error:
        raise ValueError("Could not check the database with the Studio runtime login") from None
    return {
        "workspaces": len(schemas),
        "control_migrations": len(db._migrations(db.CONTROL)),
        "workspace_migrations": len(db._migrations("workspace")),
    }


def verify_import(url: str, data_dir: Path) -> dict[str, int]:
    """Verify before the first write. No prompts, credentials or identifiers in the report."""
    db._check_url(url)
    files = sources(data_dir)
    schemas = {db.HOME_SCHEMA}
    copied = {db.CONTROL: set()}
    rows = holds = 0
    try:
        with psycopg.connect(url, prepare_threshold=None) as conn:
            conn.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY")
            conn.execute("SET LOCAL search_path TO pg_catalog")
            conn.execute("SET LOCAL row_security = off")
            db._configure(conn)
            _check_runtime(conn)
            for space in files:
                schema = db.workspace_schema(space)
                with snapshot(files, space) as (source, tables):
                    if space == db.HOME_SCHEMA and "workspaces" in tables:
                        schemas.update(
                            db.workspace_schema(k)
                            for (k,) in source.execute("SELECT id FROM workspaces")
                        )
                    for table in sorted(tables - DERIVED_TABLES):
                        target = (
                            db.CONTROL
                            if space == db.HOME_SCHEMA and table in CONTROL_TABLES
                            else schema
                        )
                        _, query, readback = _table_queries(source, conn, target, table)
                        rows += _verify_table(source, conn, target, table, query, readback)
                        copied.setdefault(target, set()).add(table)
            _check_schemas(conn, schemas)
            _check_tables(conn, db.CONTROL, copied[db.CONTROL])
            for schema in sorted(schemas):
                _check_tables(conn, schema, copied.get(schema, set()))
                _check_daily(conn, schema)
                holds += conn.execute(
                    sql.SQL("SELECT count(*) FROM {} WHERE held_micro > 0").format(
                        sql.Identifier(schema, "managed_compute_holds")
                    )
                ).fetchone()[0]
    except psycopg.Error:
        raise ValueError(
            "Could not verify the runtime connection, schema or read permissions"
        ) from None
    return {
        "workspaces": len(schemas),
        "tables": sum(map(len, copied.values())),
        "rows": rows,
        "open_compute_holds": holds,
    }
