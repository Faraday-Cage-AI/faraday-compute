"""Postgres schema and data migration commands."""

from __future__ import annotations

import os
from pathlib import Path
from typing import Annotated

import typer

from .cli_support import handled

db_app = typer.Typer(help="Manage the Postgres database that holds operator state.")


def _url(url: str | None) -> str:
    from .config import database_url_from_env

    value = (url or "").strip() or database_url_from_env()
    if not value:
        raise ValueError("Set FARADAY_DATABASE_URL or FARADAY_DATABASE_URL_FILE")
    return value


@db_app.command("migrate")
@handled
def migrate_command(
    database_url: Annotated[str | None, typer.Option(help="Owner connection.")] = None,
    runtime_role: Annotated[
        str | None, typer.Option(help="Server login role to grant the limited runtime role.")
    ] = None,
    rehearse: Annotated[
        bool, typer.Option("--rehearse", help="Execute the upgrade, then roll it back.")
    ] = False,
):
    """Apply pending migrations and provision every workspace schema."""
    from .db import Error, migrate

    try:
        applied = migrate(_url(database_url), runtime_login=runtime_role, rehearse=rehearse)
    except Error as exc:
        # Connection and server diagnostics can contain credentials or row values.
        if exc.sqlstate == "55P03":
            raise ValueError("Migration lock timed out. Stop writers and try again.") from None
        raise ValueError(
            "PostgreSQL could not confirm the migration. Check database state before retrying."
        ) from None
    if rehearse:
        control = sum(item.startswith("control/") for item in applied)
        typer.echo(
            f"Rehearsal rolled back. Control migrations: {control}. "
            f"Workspaces requiring upgrades: {len(applied) - control}."
        )
        return
    typer.echo("\n".join(applied) if applied else "Database schema is up to date.")


@db_app.command("check-runtime")
@handled
def check_runtime_command():
    """Check the existing Postgres installation with the restricted Studio login."""
    from .cli_support import output
    from .db_verify import check_runtime

    output(check_runtime(_url(None)))


@db_app.command("check-sqlite")
@handled
def check_sqlite_command(
    data_dir: Annotated[Path, typer.Option(help="Operator data directory with state.sqlite3.")],
):
    """Check legacy workspace files before migration. No Postgres connection required."""
    from .cli_support import output
    from .sqlite_sources import inspect_sqlite

    output(inspect_sqlite(data_dir.absolute()))


@db_app.command("import-sqlite")
@handled
def import_command(
    data_dir: Annotated[Path, typer.Option(help="Operator data directory with state.sqlite3.")],
    database_url: Annotated[str | None, typer.Option(help="Owner connection.")] = None,
    tenant: Annotated[
        str | None, typer.Option(help="Home tenant. Defaults to FARADAY_TENANT, as the operator.")
    ] = None,
):
    """Copy SQLite-era state into an empty, migrated database and verify every table."""
    from .db_import import import_sqlite

    tenant = tenant or os.getenv("FARADAY_TENANT", "demo")
    report = import_sqlite(_url(database_url), data_dir.absolute(), tenant=tenant)
    for schema, tables in sorted(report.items()):
        total = sum(tables.values())
        typer.echo(f"{schema}: {len(tables)} tables, {total} rows verified")
    typer.echo("Import verified. Keep the SQLite files read-only until cutover is confirmed.")


@db_app.command("verify-import")
@handled
def verify_import_command(
    data_dir: Annotated[Path, typer.Option(help="Stopped SQLite installation or backup.")],
):
    """Recheck imported records with Studio's restricted login before opening traffic."""
    from .cli_support import output
    from .db_verify import verify_import

    output(verify_import(_url(None), data_dir.absolute()))
