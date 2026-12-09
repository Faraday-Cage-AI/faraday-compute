"""Explicit, bounded local retention of already-sanitized delivery payloads.

This is a single-process POSIX outbox, not a shared queue or encrypted store.
Only TraceClient calls the internal store, under its condition lock.
"""

import hashlib
import json
import math
import os
import sqlite3
import stat
import time
from dataclasses import dataclass
from pathlib import Path

from .trace_redaction import redact


@dataclass(frozen=True)
class TraceOutbox:
    """Opt in to a local copy on an approved encrypted volume.

    storage_ref records the operator's local-storage approval reference; it does
    not grant permission. Reuse the same directory and credentials on restart.
    """

    directory: str | Path
    storage_ref: str
    max_age_seconds: float = 300
    capacity: int = 128
    max_bytes: int = 8 * 1024 * 1024
    max_attempts: int = 10

    def __post_init__(self):
        if (
            not isinstance(self.storage_ref, str)
            or not 1 <= len(self.storage_ref.strip()) <= 256
            or redact(self.storage_ref)[1]
        ):
            raise ValueError("Provide a non-secret approval reference for local trace storage")
        if (
            type(self.max_age_seconds) not in {int, float}
            or not math.isfinite(self.max_age_seconds)
            or not 0.1 <= self.max_age_seconds <= 3600
            or type(self.capacity) is not int
            or not 1 <= self.capacity <= 1024
            or type(self.max_bytes) is not int
            or not 1024 <= self.max_bytes <= 64 * 1024 * 1024
            or type(self.max_attempts) is not int
            or not 1 <= self.max_attempts <= 20
        ):
            raise ValueError("Use bounded outbox age, count, bytes and attempts")


class OutboxError(ValueError):
    """Sanitized configuration or storage error; never includes a payload or path."""


def _digest(value):
    return hashlib.sha256(value).hexdigest()


def _key(kind, project, identity):
    return _digest(json.dumps([kind, project, identity]).encode())


def _private(info, directory=False):
    valid_type = stat.S_ISDIR(info.st_mode) if directory else stat.S_ISREG(info.st_mode)
    if (
        not valid_type
        or info.st_uid != os.getuid()
        or info.st_mode & 0o077
        or (not directory and info.st_nlink != 1)
    ):
        raise OutboxError("Outbox needs a private owned directory and private regular files")


def _private_file(path):
    fd = os.open(path, os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW, 0o600)
    try:
        _private(os.fstat(fd))
        return fd
    except BaseException:
        os.close(fd)
        raise


class _Outbox:
    def __init__(self, config, destination):
        self.config = config
        self._db = None
        self._fd = None
        self._active = None
        self.available = True
        self._last = {}
        try:
            import fcntl

            path = Path(config.directory).absolute()
            path.mkdir(mode=0o700, exist_ok=True)  # Parent must already exist.
            _private(path.lstat(), directory=True)
            self._fd = _private_file(path / "owner.lock")
            fcntl.flock(self._fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            db_path = path / "outbox.sqlite3"
            db_fd = _private_file(db_path)
            os.close(db_fd)
            for suffix in ("-journal", "-wal", "-shm"):
                sidecar = Path(str(db_path) + suffix)
                if sidecar.exists() or sidecar.is_symlink():
                    _private(sidecar.lstat())
            self._db = sqlite3.connect(db_path, timeout=0.05, check_same_thread=False)
            self._db.row_factory = sqlite3.Row
            self._db.execute("PRAGMA trusted_schema=OFF")
            self._db.execute("PRAGMA temp_store=MEMORY")
            self._db.execute("PRAGMA journal_mode=DELETE")
            self._db.execute("PRAGMA synchronous=FULL")
            self._db.execute("PRAGMA secure_delete=ON")
            # Payload budget plus bounded index/page overhead, not a filesystem quota.
            pages = math.ceil((config.max_bytes * 2 + config.capacity * 4096 + 131072) / 4096)
            page_size = self._db.execute("PRAGMA page_size").fetchone()[0]
            page_count = self._db.execute("PRAGMA page_count").fetchone()[0]
            if page_size != 4096 or page_count > pages:
                raise OutboxError("Outbox database exceeds configured storage bounds")
            self._db.execute(f"PRAGMA max_page_count={pages}")
            binding = _digest(json.dumps([destination, config.storage_ref]).encode())
            version = self._db.execute("PRAGMA user_version").fetchone()[0]
            if not version:
                if self._db.execute("SELECT name FROM sqlite_master").fetchone():
                    raise OutboxError("Unrecognized outbox database")
                with self._db:
                    self._db.execute("BEGIN IMMEDIATE")
                    self._db.execute(
                        "CREATE TABLE meta (binding TEXT NOT NULL, delivered INTEGER DEFAULT 0, "
                        "failed INTEGER DEFAULT 0, expired INTEGER DEFAULT 0, "
                        "exhausted INTEGER DEFAULT 0)"
                    )
                    self._db.execute("INSERT INTO meta(binding) VALUES (?)", (binding,))
                    self._db.execute(
                        "CREATE TABLE pending (id TEXT PRIMARY KEY, kind TEXT NOT NULL, "
                        "payload BLOB NOT NULL, digest TEXT NOT NULL, parent TEXT, "
                        "predecessor TEXT, created REAL NOT NULL, expires REAL NOT NULL, "
                        "ready REAL NOT NULL, attempts INTEGER NOT NULL, "
                        "max_attempts INTEGER NOT NULL)"
                    )
                    self._db.execute("PRAGMA user_version=1")
            elif version != 1:
                raise OutboxError("Unrecognized outbox version")
            rows = self._db.execute("SELECT binding FROM meta").fetchall()
            if len(rows) != 1 or rows[0][0] != binding:
                raise OutboxError("Outbox destination, credentials or storage approval changed")
            if self._db.execute("PRAGMA quick_check").fetchone()[0] != "ok":
                raise OutboxError("Outbox integrity check failed")
            self._purge()
            stats = self.stats()
            if stats["pending"] > config.capacity or stats["payload_bytes"] > config.max_bytes:
                raise OutboxError("Existing outbox exceeds the selected queue limits")
            self.recovered = stats["pending"]
        except BaseException as exc:
            self.close()
            if isinstance(exc, (KeyboardInterrupt, SystemExit, OutboxError)):
                raise
            raise OutboxError(
                "Outbox unavailable; check private storage and exclusive ownership"
            ) from None

    def _purge(self):
        now = time.time()
        with self._db:
            for reason, condition in (
                ("expired", "expires<=?"),
                ("exhausted", "attempts>=max_attempts AND ready<=?"),
            ):
                removed = self._db.execute(
                    f"DELETE FROM pending WHERE {condition} AND id!=?",
                    (now, self._active or ""),
                ).rowcount
                if removed:
                    self._db.execute(f"UPDATE meta SET {reason}={reason}+?", (removed,))

    def put(self, payload, kind):
        self._purge()
        data = json.loads(payload)
        project, trace = data["project"], data["trace_id"]
        identity = data["outcome_id"] if kind == "outcome" else trace
        key, digest = _key(kind, project, identity), _digest(payload)
        parent = _key("trace", project, trace) if kind == "outcome" else None
        previous = data.get("supersedes")
        predecessor = _key("outcome", project, previous) if previous else None
        existing = self._db.execute("SELECT digest FROM pending WHERE id=?", (key,)).fetchone()
        if existing:
            return "duplicate" if existing[0] == digest else "rejected"
        counts = self.stats()
        if (
            counts["pending"] >= self.config.capacity
            or counts["payload_bytes"] + len(payload) > self.config.max_bytes
        ):
            return "rejected"
        now = time.time()
        with self._db:
            self._db.execute(
                "INSERT INTO pending VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, 0, ?)",
                (
                    key,
                    kind,
                    payload,
                    digest,
                    parent,
                    predecessor,
                    now,
                    now + self.config.max_age_seconds,
                    now,
                    self.config.max_attempts,
                ),
            )
        return "accepted"

    def claim(self):
        self._purge()
        with self._db:
            row = self._db.execute(
                "SELECT * FROM pending p WHERE ready<=? AND NOT EXISTS "
                "(SELECT 1 FROM pending dep WHERE dep.id=p.parent OR dep.id=p.predecessor) "
                "ORDER BY created, rowid LIMIT 1",
                (time.time(),),
            ).fetchone()
            if row is None:
                return None
            if row["digest"] != _digest(row["payload"]):
                raise OutboxError("Outbox payload integrity check failed")
            # Account for an uncertain send before leaving the transaction. A restart
            # cannot reset the attempt budget or bypass the retry delay.
            attempt = row["attempts"] + 1
            self._db.execute(
                "UPDATE pending SET attempts=?, ready=? WHERE id=?",
                (attempt, time.time() + min(2 ** (attempt - 1), 60), row["id"]),
            )
        self._active = row["id"]
        return dict(row)

    def finish(self, row, result, retry_after=None):
        with self._db:
            if result in {"delivered", "failed"}:
                self._db.execute("DELETE FROM pending WHERE id=?", (row["id"],))
                self._db.execute(f"UPDATE meta SET {result}={result}+1")
            elif retry_after is not None:
                self._db.execute(
                    "UPDATE pending SET ready=MAX(ready, ?) WHERE id=?",
                    (time.time() + retry_after, row["id"]),
                )
        self._active = None
        self._purge()

    def stats(self):
        if self._db is None or not self.available:
            return {**self._last, "storage_available": self.available}
        counts = dict(
            self._db.execute(
                "SELECT COUNT(*) pending, COALESCE(SUM(LENGTH(payload)), 0) payload_bytes, "
                "MIN(expires) next_expiry FROM pending"
            ).fetchone()
        )
        counts.update(
            dict(
                self._db.execute(
                    "SELECT delivered, failed, expired, exhausted FROM meta"
                ).fetchone()
            )
        )
        self._last = {**counts, "storage_available": True}
        return dict(self._last)

    def close(self):
        if self._db is not None:
            self._db.close()
            self._db = None
        if self._fd is not None:
            # Do not LOCK_UN: an inherited descriptor must not unlock its parent.
            os.close(self._fd)
            self._fd = None
