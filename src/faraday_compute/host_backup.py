"""Offline recovery for a single operator's file artifacts.

Records live in Postgres and are backed up there (Neon point-in-time recovery or
``pg_dump``). A backup taken here pairs with a database backup from the same stop.
"""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import tempfile
import time
from datetime import UTC, datetime
from pathlib import Path, PurePosixPath

from . import host_recovery

MANIFEST = "faraday-backup.json"
EXCLUDED = {".operator.lock", ".restore-in-progress"}


def sync(file: Path):
    fd = os.open(file, os.O_RDONLY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def sync_tree(directory: Path):
    for file in directory.rglob("*"):
        if file.is_file():
            sync(file)
    directories = [item for item in directory.rglob("*") if item.is_dir()]
    for item in sorted(directories, key=lambda item: len(item.parts), reverse=True):
        sync(item)
    sync(directory)


def digest(file: Path) -> str:
    with file.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def inventory(directory: Path) -> dict[str, str]:
    result = {}
    for file in sorted(directory.rglob("*")):
        if file.is_symlink() or (not file.is_file() and not file.is_dir()):
            raise ValueError("Backup files must be regular files or directories, without links")
        if file.is_file() and file.name not in EXCLUDED and file != directory / MANIFEST:
            result[file.relative_to(directory).as_posix()] = digest(file)
    return result


def _binding(manifest: dict) -> str:
    data = {k: v for k, v in manifest.items() if k != "binding_sha256"}
    return hashlib.sha256(
        json.dumps(data, sort_keys=True, separators=(",", ":")).encode()
    ).hexdigest()


def _check_database(manifest, database_url, require_postgres):
    if manifest["format"] == "faraday-host-backup/1":
        if require_postgres or "postgres" in manifest or "binding_sha256" in manifest:
            raise ValueError("A paired PostgreSQL backup is required")
        return
    if manifest.get("binding_sha256") != _binding(manifest):
        raise ValueError("The recovery manifest changed")
    pair = manifest.get("postgres")
    if not isinstance(pair, dict) or not isinstance(pair.get("restore_at"), str):
        raise ValueError("Missing PostgreSQL recovery point")
    at = datetime.fromisoformat(pair["restore_at"])
    if at.tzinfo != UTC or at.microsecond:
        raise ValueError("Expected a whole-second UTC recovery time")
    _, current = host_recovery.snapshot(database_url)
    if current != pair.get("state"):
        raise ValueError("PostgreSQL records differ from the paired backup")


def verify_backup(source: Path, *, database_url="", require_postgres=False) -> dict:
    if not source.is_absolute() or source.is_symlink():
        raise ValueError("Use an absolute backup directory without a symlink")
    manifest_file = source / MANIFEST
    if manifest_file.is_symlink():
        raise ValueError("Backup manifest cannot be a symlink")
    manifest = json.loads(manifest_file.read_text())
    if (
        not isinstance(manifest, dict)
        or manifest.get("format") not in ("faraday-host-backup/1", "faraday-host-backup/2")
        or not isinstance(manifest.get("files"), dict)
    ):
        raise ValueError("Unsupported backup manifest")
    for name in manifest["files"]:
        relative = PurePosixPath(name)
        if relative.is_absolute() or ".." in relative.parts or str(relative) != name:
            raise ValueError("Unsafe path in backup manifest")
    if inventory(source) != manifest["files"]:
        raise ValueError("Backup files differ from the recorded hashes")
    _check_database(manifest, database_url, require_postgres)
    return manifest


def create_backup(directory: Path, output: Path, *, postgres_url: str | None = None):
    output = output.absolute()
    if output.exists() or output.resolve().is_relative_to(directory.resolve()):
        raise ValueError("Choose a new backup directory outside FARADAY_DATA_DIR")
    if (directory / MANIFEST).exists():
        raise ValueError("Data directory contains the reserved backup manifest filename")
    if postgres_url is not None:
        started, before = host_recovery.snapshot(postgres_url)
        # Keep one whole database-clock second inside the stopped interval.
        deadline = time.monotonic() + 1.05
    files = inventory(directory)
    with tempfile.TemporaryDirectory(prefix=".faraday-backup-", dir=output.parent) as temp:
        staging = Path(temp) / "backup"
        staging.mkdir(mode=0o700)
        for name in files:
            target = staging / name
            target.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
            shutil.copyfile(directory / name, target)
            target.chmod(0o600)
        if inventory(staging) != files or inventory(directory) != files:
            raise ValueError("Artifact files changed during backup")
        manifest = {
            "format": "faraday-host-backup/1",
            "data_dir": str(directory),
            "files": files,
        }
        if postgres_url is not None:
            time.sleep(max(0, deadline - time.monotonic()))
            ended, after = host_recovery.snapshot(postgres_url)
            restore_at = ended.replace(microsecond=0)
            if before != after or not started < restore_at <= ended:
                raise ValueError("Database changed or clock moved during backup")
            manifest["format"] = "faraday-host-backup/2"
            manifest["postgres"] = {"restore_at": restore_at.isoformat(), "state": after}
            manifest["binding_sha256"] = _binding(manifest)
        (staging / MANIFEST).write_text(json.dumps(manifest, indent=2) + "\n")
        (staging / MANIFEST).chmod(0o600)
        if json.loads((staging / MANIFEST).read_bytes()) != manifest:
            raise ValueError("Backup manifest readback failed")
        sync_tree(staging)
        os.rename(staging, output)
        sync(output.parent)
        return manifest.get("postgres")


def restore_backup(source: Path, directory: Path, *, database_url="", require_postgres=False):
    for file in directory.iterdir():
        if file.name == ".operator.lock":
            continue
        # A freshly formatted ext4 volume contains this filesystem directory.
        # Leave it intact; recovered filesystem entries are existing data too.
        if (
            file.name == "lost+found"
            and not file.is_symlink()
            and file.is_dir()
            and not any(file.iterdir())
        ):
            continue
        raise ValueError(
            "Restore requires an empty data directory; existing records are never replaced"
        )
    manifest = verify_backup(source, database_url=database_url, require_postgres=require_postgres)
    if manifest["data_dir"] != str(directory):
        raise ValueError("Restore at the same absolute data path used by the original operator")
    marker = directory / ".restore-in-progress"
    marker.write_text("Incomplete restore: do not start the operator.\n")
    sync(marker)
    sync(directory)
    for name in manifest["files"]:
        target = directory / name
        target.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        shutil.copyfile(source / name, target)
        target.chmod(0o600)
    if inventory(directory) != manifest["files"]:
        raise ValueError("Restored files differ from the backup; operator startup remains blocked")
    sync_tree(directory)
    _check_database(manifest, database_url, require_postgres)
    marker.unlink()
    sync(directory)
