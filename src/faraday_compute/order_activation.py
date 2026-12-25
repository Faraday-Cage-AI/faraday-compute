"""Single-use order sessions. Only an operator can authorize a funded worker."""

import os
import re
import secrets
import stat
import time
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from decimal import Decimal
from threading import Event

from fastapi import HTTPException
from pydantic import BaseModel, ConfigDict, Field

from . import order_session
from .inference_models import InferenceEndpoint
from .portable_runtime import content_digest


class ActivateCheckpoint(BaseModel):
    model_config = ConfigDict(extra="forbid")
    checkpoint_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")


def _directory(tenant, endpoint, application):
    if endpoint.api_key_env != order_session.LOCAL_KEY or not application:
        raise ValueError("A private order endpoint and application are required")
    base = order_session._path(tenant, endpoint)
    return base.with_suffix(".lease")


@contextmanager
def arm(tenant, endpoint, application, *, lifetime, evidence, on_request=None):
    """Call from the operator's bounded launcher. No app-supplied paths or GPU settings."""
    if type(lifetime) is not int or not 1 <= lifetime <= 900:
        raise ValueError("Expected a lease of at most 15 minutes")
    receipt = order_session.qualify(endpoint.model_revision, evidence)
    directory = _directory(tenant, endpoint, application)
    expires = int(time.time()) + lifetime
    nonce = secrets.token_hex(16)
    directory.mkdir(mode=0o700)
    marker = directory / nonce
    try:
        owner = content_digest(str(application))
        (directory / "approval").write_text(
            f"{expires} {nonce} {receipt} {owner}", encoding="ascii"
        )

        def requested():
            return time.time() < expires and marker.is_dir()

        if on_request is None:
            yield requested
            return
        # One watcher on the operator side. It can see only the pre-approved
        # revision, never request headers, credentials or customer content.
        closing = Event()

        def consume():
            while time.time() < expires and not closing.wait(0.025):
                if requested():
                    try:
                        on_request(endpoint.model_revision, expires)
                    except Exception:
                        (directory / "failed").touch(mode=0o600)
                        raise
                    return

        with ThreadPoolExecutor(max_workers=1) as pool:
            delivery = pool.submit(consume)
            try:
                yield requested
            finally:
                closing.set()
                delivery.result()
    finally:
        (directory / "failed").unlink(missing_ok=True)
        (directory / "approval").unlink(missing_ok=True)
        if marker.is_dir():
            marker.rmdir()
        directory.rmdir()


def _status(tenant, endpoint, application, *, start):
    directory = _directory(tenant, endpoint, application)
    info = directory.lstat()
    if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.geteuid() or info.st_mode & 0o077:
        raise ValueError("Untrusted session")
    approval = (directory / "approval").read_text(encoding="ascii")
    match = re.fullmatch(r"([0-9]{1,12}) ([0-9a-f]{32}) [0-9a-f]{64} ([0-9a-f]{64})", approval)
    if not match or not time.time() < int(match[1]) <= time.time() + 900:
        raise ValueError("Approval expired")
    if match[3] != content_digest(str(application)) or (directory / "failed").exists():
        raise ValueError("Approval unavailable")
    marker = directory / match[2]
    if start:
        # Concurrent/retried requests share one dispatch. A new lease gets a fresh nonce.
        marker.mkdir(mode=0o700, exist_ok=True)
    state = "armed"
    if marker.is_dir():
        state = "ready" if order_session.read_key(tenant, endpoint) else "starting"
    return dict(
        model=endpoint.name,
        checkpoint_sha256=endpoint.model_revision,
        state=state,
        expires_at=int(match[1]),
    )


def activation(service, principal, name, body=None):
    application = principal.get("credential_id")
    if principal["method"] != "inference_credential" or not application:
        raise HTTPException(403, "Use the application key bound to this checkpoint")
    credentials = service.credentials
    with service.store.connection() as db:
        db.execute("BEGIN IMMEDIATE" if body else "BEGIN")
        row = credentials._row(db, application)
        credentials._active(row)
        spec, _ = credentials._policy(row)
        profile = credentials._profile(db, spec, name)
        endpoint = InferenceEndpoint.model_validate(profile["config"])
        if endpoint.api_key_env != order_session.LOCAL_KEY or not profile["enabled"]:
            raise HTTPException(409, "Private session unavailable")
        if body:
            if body.checkpoint_sha256 != endpoint.model_revision:
                raise HTTPException(409, "Checkpoint revision changed")
        try:
            current = _status(service.tenant, endpoint, application, start=False)
        except (ValueError, OSError):
            raise HTTPException(409, "No active operator approval for this session") from None
        if not body or current["state"] != "armed":
            return current
        usage = credentials._usage(db, application, spec)
        budget = profile["budget"]
        if (
            not budget["can_dispatch"]
            or not profile["requests_remaining"]
            or not usage["requests_remaining"]
            or Decimal(usage["available_usd"])
            < Decimal(budget["config"]["reserve_per_request_usd"])
        ):
            raise HTTPException(429, "No funded requests available")
        try:
            return _status(service.tenant, endpoint, application, start=True)
        except (ValueError, OSError):
            raise HTTPException(409, "No active operator approval for this session") from None
