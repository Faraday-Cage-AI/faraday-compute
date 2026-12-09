"""Offline recovery for a single operator's SQLite state and file artifacts."""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import sqlite3
import tempfile
from contextlib import closing
from pathlib import Path, PurePosixPath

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


def validate_database(file: Path):
    with closing(sqlite3.connect(file.as_uri() + "?mode=ro&immutable=1", uri=True)) as db:
        if db.execute("PRAGMA integrity_check").fetchall() != [("ok",)]:
            raise ValueError("Backup database did not pass its integrity check")


def verify_backup(source: Path) -> dict:
    if not source.is_absolute() or source.is_symlink():
        raise ValueError("Use an absolute backup directory without a symlink")
    manifest_file = source / MANIFEST
    if manifest_file.is_symlink():
        raise ValueError("Backup manifest cannot be a symlink")
    manifest = json.loads(manifest_file.read_text())
    if manifest.get("format") != "faraday-host-backup/1" or not isinstance(
        manifest.get("files"), dict
    ):
        raise ValueError("Unsupported backup manifest")
    for name in manifest["files"]:
        relative = PurePosixPath(name)
        if relative.is_absolute() or ".." in relative.parts or str(relative) != name:
            raise ValueError("Unsafe path in backup manifest")
    if inventory(source) != manifest["files"]:
        raise ValueError("Backup files differ from the recorded hashes")
    for name in manifest["files"]:
        if name.endswith(".sqlite3"):
            validate_database(source / name)
    return manifest


def create_backup(directory: Path, output: Path):
    output = output.absolute()
    if output.exists() or output.resolve().is_relative_to(directory.resolve()):
        raise ValueError("Choose a new backup directory outside FARADAY_DATA_DIR")
    if (directory / MANIFEST).exists():
        raise ValueError("Data directory contains the reserved backup manifest filename")
    files = inventory(directory)
    with tempfile.TemporaryDirectory(prefix=".faraday-backup-", dir=output.parent) as temp:
        staging = Path(temp) / "backup"
        staging.mkdir(mode=0o700)
        for name in files:
            file = directory / name
            if name.endswith((".sqlite3-wal", ".sqlite3-shm")):
                continue
            target = staging / name
            target.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
            if name.endswith(".sqlite3"):
                with (
                    closing(sqlite3.connect(file.as_uri() + "?mode=ro", uri=True)) as source_db,
                    closing(sqlite3.connect(target)) as target_db,
                ):
                    source_db.backup(target_db)
                    target_db.execute("PRAGMA journal_mode=DELETE")
            else:
                shutil.copyfile(file, target)
            target.chmod(0o600)
        manifest = {
            "format": "faraday-host-backup/1",
            "data_dir": str(directory),
            "files": inventory(staging),
        }
        (staging / MANIFEST).write_text(json.dumps(manifest, indent=2) + "\n")
        (staging / MANIFEST).chmod(0o600)
        verify_backup(staging)
        sync_tree(staging)
        os.rename(staging, output)
        sync(output.parent)


def restore_backup(source: Path, directory: Path):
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
    manifest = verify_backup(source)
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
    marker.unlink()
    sync(directory)
