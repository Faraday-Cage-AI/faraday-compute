"""On-demand logical bytes on the workspace volume. Never read file contents."""

import os
import stat
import time
from contextlib import contextmanager
from datetime import UTC, datetime
from decimal import Decimal
from typing import Annotated

from pydantic import AfterValidator, AwareDatetime, Field, model_validator

from .archive_budget import price
from .inference_budget import dollars
from .learning_models import Contract
from .store import Conflict

MAX_ENTRIES = 100_000
MAX_SECONDS = 5
MAX_BYTES = 2**53 - 1
DIRECTORY = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW


def _positive(value: str):
    if not Decimal(value):
        raise ValueError("Enter a positive rate or leave it blank")
    return value


Rate = Annotated[
    str, Field(pattern=r"^(?:0|[1-9][0-9]{0,3})(?:\.[0-9]{1,8})?$"), AfterValidator(_positive)
]


class Query(Contract):
    usd_per_gib_month: Rate | None = None


class Size(Contract):
    files: int = Field(strict=True, ge=0, le=MAX_ENTRIES)
    bytes: int = Field(strict=True, ge=0, le=MAX_BYTES)


class Measurement(Size):
    measured_at: AwareDatetime
    snapshots: Size
    datasets: Size
    environments: Size
    checkpoints: Size
    receipts: Size
    usd_per_gib_month: Rate | None
    estimate_usd: str | None

    @model_validator(mode="after")
    def consistent(self):
        parts = (self.snapshots, self.datasets, self.environments, self.checkpoints, self.receipts)
        if sum(p.files for p in parts) != self.files or sum(p.bytes for p in parts) != self.bytes:
            raise ValueError("Storage sizes changed")
        if self.estimate_usd != _estimate(self.bytes, self.usd_per_gib_month):
            raise ValueError("Storage estimate changed")
        return self


def _estimate(size, rate):
    return dollars(price(size, rate)) if rate is not None else None


@contextmanager
def _folder(parent, name, *, optional=False):
    """Walk relative to open directories so a replacement cannot redirect a scan."""
    try:
        fd = os.open(name, DIRECTORY, dir_fd=parent)
    except FileNotFoundError:
        if not optional:
            raise
        yield None
        return
    try:
        before = os.fstat(fd)
        yield fd
        after = os.stat(name, dir_fd=parent, follow_symlinks=False)
        if not os.path.samestat(before, after) or before.st_mtime_ns != after.st_mtime_ns:
            raise Conflict("Storage changed during the count. Measure again.")
    finally:
        os.close(fd)


class _Scan:
    def __init__(self, deadline):
        self.remaining = MAX_ENTRIES
        self.deadline = deadline

    def count(self, parent, name, *, depth, staging):
        size = Size(files=0, bytes=0)
        if parent is not None:
            with _folder(parent, name, optional=True) as folder:
                if folder is not None:
                    self._visit(folder, size, depth, staging)
        return size

    def _visit(self, folder, size, depth, staging):
        with os.scandir(folder) as entries:
            for entry in entries:
                self.remaining -= 1
                if self.remaining < 0 or time.monotonic() > self.deadline:
                    raise Conflict("Storage exceeds the scan limit. Ask the operator to review.")
                info = entry.stat(follow_symlinks=False)
                if stat.S_ISDIR(info.st_mode) and depth:
                    # Imports and saves publish a complete directory by atomic rename.
                    if depth == 1 and entry.name.startswith(staging):
                        continue
                    with _folder(folder, entry.name) as child:
                        self._visit(child, size, depth - 1, staging)
                elif stat.S_ISREG(info.st_mode) and info.st_nlink == 1:
                    size.files += 1
                    size.bytes += info.st_size
                else:
                    raise Conflict("Unexpected storage entry. Ask the operator to review.")


def measure(settings, query: Query) -> Measurement:
    """Count retained files, including withdrawn data and saves without receipts.

    A directory that has never been created contributes zero. Any failure while
    enumerating published files invalidates the entire estimate. No ledger writes.
    """
    tenant = settings.tenant
    if not tenant or tenant in (".", "..") or "/" in tenant:
        raise Conflict("Invalid workspace storage")
    # File resizes do not update the parent directory's mtime. A rename can
    # also land in the same filesystem clock tick. Compare the amounts that
    # determine the estimate across two bounded walks under one deadline.
    deadline = time.monotonic() + MAX_SECONDS
    try:
        parts = _tally(settings, tenant, _Scan(deadline))
        if parts != _tally(settings, tenant, _Scan(deadline)):
            raise Conflict("Storage changed during the count. Measure again.")
        if time.monotonic() > deadline:
            raise Conflict("Storage exceeds the scan limit. Ask the operator to review.")
    except OSError:
        raise Conflict(
            "Could not measure workspace storage. Ask the operator to check the volume."
        ) from None
    return _report(parts, query)


def _tally(settings, tenant, scan):
    parts = {}
    with _folder(None, settings.data_dir.expanduser()) as root:
        with _folder(root, tenant, optional=True) as workspace:
            if workspace is None:
                return {
                    k: Size(files=0, bytes=0)
                    for k in ("snapshots", "datasets", "environments", "checkpoints", "receipts")
                }
            with _folder(workspace, "sources", optional=True) as sources:
                for kind in ("snapshots", "datasets", "environments"):
                    parts[kind] = scan.count(sources, kind, depth=1, staging=".pending-")
            parts["checkpoints"] = scan.count(
                workspace, "training-state", depth=2, staging=".partial-"
            )
            parts["receipts"] = scan.count(
                workspace, "training-receipts", depth=2, staging=".partial-"
            )
    return parts


def _report(parts, query):
    size = sum(p.bytes for p in parts.values())
    if size > MAX_BYTES:
        raise Conflict("Storage exceeds the supported range. Ask the operator to review.")
    return Measurement(
        measured_at=datetime.now(UTC),
        **parts,
        files=sum(p.files for p in parts.values()),
        bytes=size,
        usd_per_gib_month=query.usd_per_gib_month,
        estimate_usd=_estimate(size, query.usd_per_gib_month),
    )
