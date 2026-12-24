"""Check the private Studio runtime without creating schemas or emitting credentials."""

import re
import sys
from pathlib import Path
from urllib.parse import quote, unquote, urlsplit


def connection_url(raw, host):
    """Reject libpq overrides before attempting any network access."""
    if len(raw) > 4096 or not re.fullmatch(
        r"ep-[a-z0-9-]+(?<!-pooler)(?:[.]c-[0-9]+)?[.][a-z0-9-]+[.]aws[.]neon[.]tech", host
    ):
        raise ValueError("Invalid Studio connection target")
    try:
        password = unquote(urlsplit(raw).password or "", errors="strict")
    except (ValueError, UnicodeError):
        raise ValueError("Invalid database URL") from None
    expected = (
        f"postgresql://faraday_compute:{quote(password, safe='')}@{host}:5432/faraday"
        "?sslmode=verify-full&sslrootcert=system&connect_timeout=7"
    )
    if not password or not password.isprintable() or raw != expected:
        raise ValueError("Expected the restricted Studio runtime URL with verified TLS")
    return expected


def verify(url):
    import psycopg

    from faraday_compute import db, db_verify

    # Neon terminates TLS at the proxy. pg_stat_ssl describes its backend
    # connection, so verify the operator's session through libpq instead.
    with psycopg.connect(url, ssl_min_protocol_version="TLSv1.2") as conn:
        if not conn.pgconn.ssl_in_use:
            raise ValueError("Expected an encrypted connection to Neon")
        conn.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY")
        conn.execute("SET LOCAL search_path TO pg_catalog")
        conn.execute("SET LOCAL statement_timeout = '10s'")
        if conn.execute("""
            SELECT current_user, current_database(),
                   has_database_privilege(current_database(), 'TEMP'),
                   pg_has_role('faraday_owner','MEMBER'),
                   has_schema_privilege('public', 'CREATE')
        """).fetchone() != ("faraday_compute", "faraday", False, False, False):
            raise ValueError("Unexpected TLS session or runtime permissions")
        db_verify._check_runtime(conn)
        schemas = {"home"}
        schemas.update(
            db.workspace_schema(row[0]) for row in conn.execute("SELECT id FROM control.workspaces")
        )
        db_verify._check_schemas(conn, schemas)


if __name__ == "__main__":
    try:
        url = connection_url(
            Path("/run/database-url").read_text().removesuffix("\n"), *sys.argv[1:]
        )
        verify(url)
    except Exception:
        # Driver and parsing exceptions may contain connection details.
        sys.exit("Studio database preflight failed. Operator remains stopped.")
    print("Verified the private runtime, TLS and schema versions.")
