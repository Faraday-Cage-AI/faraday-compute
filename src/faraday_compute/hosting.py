"""Single-host operator process and local health probe.

The process lock is deliberately held for the server's full lifetime. This is
not a distributed lease: use one local block volume and one replica.
"""

from __future__ import annotations

import fcntl
import os
import tempfile
import urllib.request
from contextlib import contextmanager
from pathlib import Path

import typer
import uvicorn

from .cli_support import handled
from .config import Settings

hosting = typer.Typer(help="Run a single operator on persistent local storage.")


@contextmanager
def operator_lock(directory: Path):
    if not directory.is_absolute() or not directory.is_dir():
        raise ValueError("FARADAY_DATA_DIR must be an existing absolute directory")
    # O_NOFOLLOW prevents an accidentally substituted lock path from truncating data.
    fd = os.open(directory / ".operator.lock", os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
    try:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise ValueError("Another operator owns this data directory") from None
        yield
    finally:
        os.close(fd)


def check_storage(directory: Path):
    """Fail before serving if the mounted data directory cannot commit a write."""
    if (directory / ".restore-in-progress").exists():
        raise ValueError("An incomplete restore must be resolved before starting the operator")
    with tempfile.TemporaryFile(dir=directory) as stream:
        stream.write(b"faraday-storage-check\n")
        stream.flush()
        os.fsync(stream.fileno())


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
        uvicorn.run(create_app(settings), host=host, port=port, access_log=False, workers=1)


@hosting.command("check")
@handled
def check(port: int = 8080):
    """Probe authenticated readiness over loopback, without printing credentials."""
    settings = Settings.from_env()
    request = urllib.request.Request(
        f"http://127.0.0.1:{port}/healthz",
        headers={"Authorization": f"Bearer {settings.token}"},
    )
    with urllib.request.urlopen(request, timeout=3) as response:
        if response.status != 200:
            raise ValueError("Operator is not ready")
    check_storage(settings.data_dir)
    typer.echo("ready")


@hosting.command("backup")
@handled
def backup(output: Path):
    """Back up a stopped operator. Stop all API and CLI writers first."""
    from .host_backup import create_backup

    directory = Settings.from_env().data_dir
    with operator_lock(directory):
        check_storage(directory)
        create_backup(directory, output)
    typer.echo("Backup verified. Keep it in encrypted storage outside the operator host.")


@hosting.command("restore")
@handled
def restore(source: Path):
    """Verify a backup and restore into an empty, stopped operator directory."""
    from .host_backup import restore_backup

    directory = Settings.from_env().data_dir
    with operator_lock(directory):
        restore_backup(source, directory)
    typer.echo("Restore complete. Start the operator and verify the retained records.")
