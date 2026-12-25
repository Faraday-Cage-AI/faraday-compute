"""Operator-only, expiring loopback credentials. No tenant chooses a path or hostname."""

import json
import os
import re
import secrets
import stat
import time
from contextlib import contextmanager
from pathlib import Path

from pydantic import SecretStr

from .portable_runtime import content_digest

LOCAL_KEY = "FARADAY_PRIVATE_ORDER_SESSION"
ROOT = Path("/tmp")


def _path(tenant, endpoint):
    if not re.fullmatch(r"ws-[a-f0-9]{16}", tenant):
        raise ValueError("Use a dedicated workspace")
    binding = content_digest([tenant, endpoint.model_dump(mode="json")])
    return ROOT / f"faraday-order-{binding}.json"


def qualify(checkpoint, rows):
    """Regrade trusted operator evidence. Never accept a client-supplied score or flag."""
    from .order_import import parse_import
    from .order_practice import release_label

    if not re.fullmatch("[0-9a-f]{64}", checkpoint) or not 96 <= len(rows) <= 10000:
        raise ValueError("Missing held-out order evidence")
    groups = set()
    grades = set()
    boundaries = set()
    for row in rows:
        order = parse_import(row["raw"])
        if (
            order is None
            or row["sha"] != checkpoint
            or row["status"] != 200
            or row["answer"] != release_label(order)
            or (order.order, order.reserved) in groups
        ):
            raise ValueError("Unqualified order checkpoint")
        groups.add((order.order, order.reserved))
        grades.add(order.qa)
        gap = order.stock - order.reserved - order.order
        if order.qa in ("A", "B"):
            boundaries.add(gap)
        elif gap >= 0:
            boundaries.add("blocked")
    if not {"A", "B"} <= grades or not {-1, 0, 1, "blocked"} <= boundaries:
        raise ValueError("Incomplete QA and stock coverage")
    return content_digest(rows)


@contextmanager
def active_key(tenant, endpoint, *, lifetime, evidence):
    """Bind one local relay before registering its endpoint. Reject a second owner."""
    if endpoint.api_key_env != LOCAL_KEY or type(lifetime) is not int or not 1 <= lifetime <= 900:
        raise ValueError("Expected a private order route lasting at most 15 minutes")
    receipt = qualify(endpoint.model_revision, evidence)
    token = secrets.token_hex(32)
    path = _path(tenant, endpoint)
    # Atomic create. A partial write or an expired session can never authorize a request.
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    try:
        with os.fdopen(fd, "w") as out:
            json.dump(dict(key=token, receipt=receipt, expires=int(time.time()) + lifetime), out)
        yield token
    finally:
        path.unlink(missing_ok=True)


def read_key(tenant, endpoint):
    try:
        path = _path(tenant, endpoint)
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        with os.fdopen(fd) as source:
            info = os.fstat(fd)
            if (
                not stat.S_ISREG(info.st_mode)
                or info.st_uid != os.geteuid()
                or info.st_nlink != 1
                or info.st_mode & 0o077
                or info.st_size > 192
            ):
                return None
            record = json.loads(source.read(193))
        expires = record["expires"]
        if not re.fullmatch("[0-9a-f]{64}", record["receipt"]):
            return None
        if type(expires) is int and time.time() < expires <= time.time() + 900:
            value = record["key"]
            if isinstance(value, str) and re.fullmatch("[a-f0-9]{64}", value):
                return SecretStr(value)
    except (ValueError, OSError, KeyError, TypeError, RecursionError):
        pass
    return None
