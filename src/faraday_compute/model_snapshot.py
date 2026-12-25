"""Streaming identity for a local, offline Transformers safetensors snapshot."""

import hashlib
import os
import re
import stat
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from .source_data import encode, sha

MAX_FILES = 4096
MAX_BYTES = 4 * 1024**4


def read_file(path: Path, limit=1024 * 1024):
    path = plain_path(path)
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, "rb") as stream:
        info = os.fstat(stream.fileno())
        if not stat.S_ISREG(info.st_mode) or info.st_size > limit:
            raise ValueError("Managed input must be a bounded regular file")
        data = stream.read(limit + 1)
    if len(data) > limit:
        raise ValueError("Managed input exceeds its byte limit")
    return data


def regular_digest(path: Path) -> tuple[str, int]:
    # O_NOFOLLOW also closes the final-component link race during a scan or copy.
    with os.fdopen(os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), "rb") as handle:
        before = os.fstat(handle.fileno())
        if not stat.S_ISREG(before.st_mode):
            raise ValueError("Model inputs must be regular files")
        digest = hashlib.file_digest(handle, "sha256").hexdigest()
        after = os.fstat(handle.fileno())
        if (before.st_size, before.st_mtime_ns) != (after.st_size, after.st_mtime_ns):
            raise ValueError("Model changed while it was being read; retry with a stable snapshot")
    return digest, after.st_size


def plain_path(path: Path) -> Path:
    """Require an explicit path without links, including existing ancestor components."""
    path = Path(os.path.abspath(path.expanduser()))
    if any(p.is_symlink() for p in (path, *path.parents)):
        raise ValueError("Use real directories and files, not symbolic links")
    return path


def _walk_error(error):
    raise error


def snapshot_files(directory: Path):
    """Use the same file and path rules for metadata checks and full verification."""
    directory = plain_path(directory)
    if not directory.is_dir():
        raise ValueError("Choose a complete local model directory")
    count = 0
    for root, dirs, names in os.walk(directory, followlinks=False, onerror=_walk_error):
        for name in [*dirs, *names]:
            if not re.fullmatch(r"[a-zA-Z0-9_-][a-zA-Z0-9._-]*", name):
                raise ValueError("Model snapshot contains an unsupported filename")
            if (Path(root) / name).is_symlink():
                raise ValueError("Model snapshots cannot contain symbolic links")
        for name in sorted(names):
            count += 1
            if count > MAX_FILES:
                raise ValueError("Model snapshot exceeds 4096 files")
            path = Path(root) / name
            yield path.relative_to(directory).as_posix(), path


def require_components(names: set[str]):
    if (
        not {"config.json", "tokenizer_config.json"} <= names
        or not names & {"tokenizer.json", "tokenizer.model", "spiece.model", "vocab.json"}
        or not any("/" not in name and name.endswith(".safetensors") for name in names)
    ):
        raise ValueError("Use a complete model with config, tokenizer and safetensors weights")


def _verified_files(directory: Path, parallel: bool):
    if not parallel:
        for name, path in snapshot_files(directory):
            yield name, regular_digest(path)
        return

    # Keep the same filenames, order and no-follow digest check for both passes.
    # Only a bounded snapshot of the sharded serving model uses concurrent reads.
    entries = list(snapshot_files(directory))
    with ThreadPoolExecutor(max_workers=6) as pool:
        results = pool.map(regular_digest, (path for _, path in entries))
        for (name, _), result in zip(entries, results, strict=True):
            yield name, result


def inspect_model(
    directory: Path, expected: str | None = None, *, parallel_shards: bool = False
) -> dict:
    files, total = {}, 0
    for name, (digest, size) in _verified_files(directory, parallel_shards):
        total += size
        if total > MAX_BYTES:
            raise ValueError("Model snapshot exceeds 4 TiB")
        files[name] = {"sha256": digest, "bytes": size}
    require_components(set(files))
    body = {"schema_version": 1, "format": "transformers-safetensors", "files": files}
    digest = sha(encode(body))
    if expected is not None and digest != expected:
        raise ValueError("Base model SHA-256 mismatch; use the exact reviewed snapshot")
    return {**body, "sha256": digest, "file_count": len(files), "bytes": total}
