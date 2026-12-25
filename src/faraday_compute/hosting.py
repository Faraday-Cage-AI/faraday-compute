"""Single-host operator process and local health probe.

Records live in Postgres. The process lock guards the artifact volume for the
server's full lifetime. It is not a distributed lease: one replica per volume.
"""

from __future__ import annotations

import fcntl
import os
from contextlib import contextmanager
from pathlib import Path

import typer
import uvicorn

from .cli_support import handled
from .config import Settings
from .health_probe import check_ready, check_storage
from .operator_drain import REQUEST_GRACE_SECONDS

hosting = typer.Typer(help="Run a single operator on persistent local storage.")


@contextmanager
def operator_lock(directory: Path, *, read_only: bool = False):
    if not directory.is_absolute() or not directory.is_dir():
        raise ValueError("FARADAY_DATA_DIR must be an existing absolute directory")
    # O_NOFOLLOW prevents an accidentally substituted lock path from truncating data.
    path = directory / ".operator.lock"
    if read_only and not path.is_file():
        raise ValueError("Missing operator lock. Check the original data mount.")
    flags = os.O_RDONLY if read_only else os.O_CREAT | os.O_RDWR
    fd = os.open(path, flags | os.O_NOFOLLOW, 0o600)
    try:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise ValueError("Another operator owns this data directory") from None
        yield
    finally:
        os.close(fd)


def require_volume(directory: Path):
    if not directory.is_mount():
        raise ValueError("FARADAY_DATA_DIR must be a mounted persistent volume")
    mountinfo = Path("/proc/self/mountinfo")
    if mountinfo.exists():
        for line in mountinfo.read_text().splitlines():
            fields = line.split()
            if fields[4] == str(directory):
                filesystem = fields[fields.index("-") + 1]
                if filesystem in {
                    "tmpfs",
                    "ramfs",
                    "overlay",
                    "nfs",
                    "nfs4",
                } or filesystem.startswith("fuse"):
                    raise ValueError(
                        "Operator storage requires a persistent local block filesystem"
                    )
    # Mount detection cannot prove the volume's retention/encryption/backup policy.
    # The deployment must supply those properties; never use an anonymous volume.


@hosting.command("run")
@handled
def run(host: str = "0.0.0.0", port: int = 8080):
    """Serve from a mounted persistent volume; exactly one process per volume."""
    os.umask(0o077)
    settings = Settings.from_env()
    if len(settings.token) < 32:
        raise ValueError("Set a random operator token of at least 32 characters")
    require_volume(settings.data_dir)
    with operator_lock(settings.data_dir):
        check_storage(settings.data_dir)
        from .api import create_app

        # Access logs include caller-supplied query strings. Keep them off on the host.
        uvicorn.run(
            create_app(settings),
            host=host,
            port=port,
            access_log=False,
            workers=1,
            timeout_graceful_shutdown=REQUEST_GRACE_SECONDS,
        )


@hosting.command("check")
@handled
def check(port: int = 8080):
    """Probe authenticated readiness over loopback, without printing credentials."""
    check_ready(Settings.from_env(), port)
    typer.echo("ready")


@hosting.command("backup")
@handled
def backup(output: Path, pair_postgres: bool = False):
    """Back up a stopped operator's artifact files. Stop all API and CLI writers first."""
    from .host_backup import create_backup

    settings = Settings.from_env()
    directory = settings.data_dir
    with operator_lock(directory):
        check_storage(directory)
        point = create_backup(
            directory, output, postgres_url=settings.database_url if pair_postgres else None
        )
    if point:
        typer.echo(f"Recover PostgreSQL at {point['restore_at']} and verify before starting.")
        return
    typer.echo(
        "File backup verified. Keep it in encrypted storage outside the operator host, "
        "with a database backup or restore point taken during the same stop."
    )


@hosting.command("verify-backup")
@handled
def verify_recovery(source: Path, current: bool = False):
    """Check a paired directory, tar.gz or stdin (-). Use --current before migration."""
    from . import host_archive, host_backup

    settings = Settings.from_env()
    manifest = host_archive.read_source(source)
    if current:
        directory = settings.data_dir
        if manifest.get("data_dir") != str(directory) or directory.is_symlink():
            raise ValueError("Use the original operator data directory")
        with operator_lock(directory, read_only=True):
            at = host_backup.check_current(manifest, directory, settings.database_url)
        typer.echo(f"Current operator files and PostgreSQL match at {at}.")
        return
    at = host_backup.check_database(manifest, settings.database_url, require_postgres=True)
    typer.echo(f"Files and PostgreSQL match at {at}.")


@hosting.command("restore")
@handled
def restore(source: Path, require_postgres: bool = False):
    """Verify a backup and restore into an empty, stopped operator directory."""
    from .host_backup import restore_backup

    settings = Settings.from_env()
    directory = settings.data_dir
    with operator_lock(directory):
        restore_backup(
            source, directory, database_url=settings.database_url, require_postgres=require_postgres
        )
    typer.echo("Files restored. Verify database recovery, revocations and billing before startup.")
