"""Check the private Studio runtime without creating schemas or emitting credentials."""

import re
import sys
from pathlib import Path
from urllib.parse import quote, unquote, urlsplit


def connection_url(raw, host, region):
    """Reject libpq overrides before attempting any network access."""
    if (
        len(raw) > 4096
        or not re.fullmatch(r"[a-z0-9-]+", region)
        or not re.fullmatch(
            rf"[a-z0-9-]+[.][a-z0-9-]+[.]{re.escape(region)}[.]rds[.]amazonaws[.]com", host
        )
    ):
        raise ValueError("Invalid Studio connection target")
    try:
        password = unquote(urlsplit(raw).password or "", errors="strict")
    except (ValueError, UnicodeError):
        raise ValueError("Invalid database URL") from None
    expected = (
        f"postgresql://faraday_compute:{quote(password, safe='')}@{host}:5432/faraday_studio"
        f"?sslmode=verify-full&sslrootcert=/etc/faraday/rds/{region}-bundle.pem&connect_timeout=7"
    )
    if not password or not password.isprintable() or raw != expected:
        raise ValueError("Expected the restricted Studio runtime URL with verified TLS")
    return expected


def verify(url):
    import psycopg

    from faraday_compute import db, db_verify

    with psycopg.connect(url) as conn:
        conn.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY")
        conn.execute("SET LOCAL search_path TO pg_catalog")
        conn.execute("SET LOCAL statement_timeout = '10s'")
        if conn.execute("""
            SELECT current_user, current_database(), ssl, version,
                   has_database_privilege(current_database(), 'TEMP'),
                   pg_has_role('faraday_migrator','MEMBER'),
                   has_schema_privilege('public', 'CREATE')
            FROM pg_stat_ssl WHERE pid=pg_backend_pid()
        """).fetchone() not in [
            ("faraday_compute", "faraday_studio", True, v, False, False, False)
            for v in ("TLSv1.2", "TLSv1.3")
        ]:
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
