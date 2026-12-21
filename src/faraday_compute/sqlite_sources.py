"""Read-only checks for an offline Studio SQLite installation."""

import re
import sqlite3
from contextlib import closing, contextmanager
from pathlib import Path

_WORKSPACE = re.compile(r"ws-[0-9a-f]{16}")


def sources(data_dir: Path) -> dict[str, Path]:
    """Map each state file to exactly one workspace, starting with home."""
    files = {"home": data_dir / "state.sqlite3"}
    folder = data_dir / "workspaces"
    if folder.is_symlink() or (folder.exists() and not folder.is_dir()):
        raise ValueError("Expected a workspace directory inside the installation")
    if folder.is_dir():
        for item in sorted(folder.iterdir()):
            if not item.name.startswith("ws-"):
                continue
            if item.is_symlink():
                raise ValueError("Workspace directories must not be symbolic links")
            file = item / "state.sqlite3"
            if file.is_symlink() or file.exists():
                if not _WORKSPACE.fullmatch(item.name):
                    raise ValueError("Unrecognized workspace directory containing state")
                files[item.name] = file
    seen = set()
    for file in files.values():
        if file.is_symlink() or not file.is_file():
            raise ValueError(f"Expected a regular state.sqlite3 file at {file}")
        stat = file.stat()
        identity = (stat.st_dev, stat.st_ino)
        if identity in seen:
            raise ValueError("Multiple workspaces refer to the same state file")
        seen.add(identity)
    return files


@contextmanager
def snapshot(files: dict[str, Path], space: str):
    """Read every table and checksum for this workspace from one SQLite transaction."""
    file = files[space]
    # immutable=1 would skip an uncheckpointed WAL. Keep the source read-only.
    try:
        with closing(sqlite3.connect(file.resolve().as_uri() + "?mode=ro", uri=True)) as db:
            db.execute("PRAGMA query_only=ON")
            version = db.execute("PRAGMA data_version").fetchone()
            db.execute("BEGIN")
            if db.execute("PRAGMA integrity_check").fetchall() != [("ok",)]:
                raise ValueError(f"{file} did not pass its integrity check")
            tables = {
                row[0]
                for row in db.execute(
                    "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'"
                )
            }
            if "plans" not in tables:
                raise ValueError("Expected an operator state database with a plans table")
            if space == "home" and len(files) > 1:
                registered = (
                    {row[0] for row in db.execute("SELECT id FROM workspaces")}
                    if "workspaces" in tables
                    else set()
                )
                if files.keys() - {"home"} - registered:
                    raise ValueError("Found workspace state missing from the home directory")
            yield db, tables
            db.rollback()
            if db.execute("PRAGMA data_version").fetchone() != version:
                raise ValueError("SQLite changed during the copy. Stop writers and retry")
    except sqlite3.DatabaseError as exc:
        raise ValueError(f"Could not read SQLite state for {space}") from exc


def inspect_sqlite(data_dir: Path) -> dict[str, int]:
    """Return aggregate counts without exposing identities, prompts or billing records."""
    files = sources(data_dir)
    tables_seen = holds = 0
    for space in files:
        with snapshot(files, space) as (db, tables):
            tables_seen += len(tables)
            if "managed_compute_holds" in tables:
                holds += db.execute(
                    "SELECT count(*) FROM managed_compute_holds WHERE held_micro > 0"
                ).fetchone()[0]
    return {"state_files": len(files), "tables": tables_seen, "open_compute_holds": holds}
