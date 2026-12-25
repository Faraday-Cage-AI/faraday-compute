"""Read the operator's single-directory tar.gz backup without extracting any files."""

import gzip
import hashlib
import sys
import tarfile
import zlib
from pathlib import Path, PurePosixPath
from typing import BinaryIO

from . import host_backup

_MAX_MANIFEST = 16 * 1024 * 1024
_MAX_MEMBERS = 100_000


def _scan(archive: tarfile.TarFile) -> tuple[bytes, dict[str, str]]:
    files = {}
    directories = set()
    seen = set()
    root = None
    manifest = None
    for item in archive:
        path = PurePosixPath(item.name)
        if (
            not path.parts
            or path.is_absolute()
            or ".." in path.parts
            or path.as_posix() != item.name
            or path in seen
            or len(seen) >= _MAX_MEMBERS
        ):
            raise ValueError("Invalid or duplicate backup archive path")
        seen.add(path)
        if root is None:
            if len(path.parts) != 1 or not item.isdir():
                raise ValueError("Expected a single backup directory")
            root = path
        if path != root and path.parent not in directories:
            raise ValueError("Unexpected backup archive layout")
        if item.isdir() and item.size == 0:
            directories.add(path)
            continue
        if item.type not in (tarfile.REGTYPE, tarfile.AREGTYPE) or item.issparse() or item.size < 0:
            raise ValueError("Expected regular backup files without links")
        name = path.relative_to(root).as_posix()
        with archive.extractfile(item) as stream:
            if name == host_backup.MANIFEST:
                if item.size > _MAX_MANIFEST:
                    raise ValueError("Backup manifest is too large")
                manifest = stream.read()
            else:
                files[name] = hashlib.file_digest(stream, "sha256").hexdigest()
    if manifest is None:
        raise ValueError("Missing backup manifest")
    # Tar readers normally stop on the first zero block. Read the remaining
    # padding through gzip so truncation, a bad CRC or a second archive fails.
    if archive.fileobj.read(tarfile.BLOCKSIZE) != bytes(tarfile.BLOCKSIZE):
        raise ValueError("Incomplete backup archive")
    while chunk := archive.fileobj.read(64 * 1024):
        if chunk.strip(b"\0"):
            raise ValueError("Unexpected data after backup archive")
    return manifest, files


def read_archive(stream: BinaryIO) -> dict:
    try:
        with (
            gzip.GzipFile(fileobj=stream, mode="rb") as decoded,
            tarfile.open(fileobj=decoded, mode="r|") as archive,
        ):
            raw, files = _scan(archive)
    except (OSError, tarfile.TarError, EOFError, zlib.error, OverflowError):
        raise ValueError("Cannot read the complete compressed backup") from None
    return host_backup.check_manifest(raw, files)


def read_source(source: Path) -> dict:
    if source == Path("-"):
        return read_archive(sys.stdin.buffer)
    if source.is_absolute() and not source.is_symlink() and source.is_file():
        with source.open("rb") as stream:
            return read_archive(stream)
    return host_backup.read_directory(source)
