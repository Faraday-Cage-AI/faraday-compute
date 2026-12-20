"""Explicit recovery of unresolved requests on one local operator filesystem."""

import fcntl
import json
import os
import stat
import uuid
from contextlib import contextmanager
from typing import Annotated

from pydantic import Field, StrictBool, field_validator

from . import inference_daily
from .learning_models import Contract, Digest
from .portable_runtime import content_digest
from .store import Conflict, now
from .trace_redaction import redact


class UnknownOutcomeReview(Contract):
    expected_digest: Digest
    runner_stopped: StrictBool
    evidence_ref: Annotated[str, Field(min_length=1, max_length=500)]

    @field_validator("evidence_ref")
    @classmethod
    def safe_reference(cls, value):
        if redact(value)[1]:
            raise ValueError("Remove secrets from the review reference")
        return value

    @field_validator("runner_stopped")
    @classmethod
    def explicitly_stopped(cls, value):
        if value is not True:
            raise ValueError("Confirm that the original runner has stopped")
        return value


class RunnerActive(Conflict):
    def __init__(self):
        super().__init__("This request still has an active local runner. Wait and refresh.")


class InferenceRecovery:
    def __init__(self, service):
        self.service = service
        self.store = service.store

    @contextmanager
    def guard(self, request_id, *, create=True):
        identifier = str(uuid.UUID(request_id))
        path = self.store.path.parent / f".inference-{identifier}.lock"
        flags = os.O_RDWR | os.O_NOFOLLOW | os.O_NONBLOCK
        fd = os.open(path, flags | (os.O_CREAT if create else 0), 0o600)
        try:
            info = os.fstat(fd)
            if (
                not stat.S_ISREG(info.st_mode)
                or info.st_nlink != 1
                or info.st_uid != os.geteuid()
                or stat.S_IMODE(info.st_mode) != 0o600
            ):
                raise Conflict("Request runner tracking needs a private regular lock file")
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                raise RunnerActive() from None
            yield
        finally:
            # Closing, rather than explicitly unlocking, preserves another process's
            # inherited lock after a fork. Never unlink a lock that a runner may use.
            os.close(fd)

    def runner_state(self, request):
        if request["status"] != "pending":
            return "not_pending"
        try:
            with self.guard(request["id"], create=False):
                return (
                    "inactive" if request.get("runner_tracking") == "file-lock-v1" else "untracked"
                )
        except RunnerActive:
            return "active"
        except FileNotFoundError:
            return "untracked"
        except (OSError, Conflict):
            return "unavailable"

    def preview(self, request_id):
        request = self.service.request(request_id)
        runner = self.runner_state(request)
        return {
            "request": request,
            "expected_digest": content_digest(request),
            "runner_state": runner,
            "can_acknowledge": request["status"] == "pending"
            and runner in ("inactive", "untracked"),
            "checked_at": now(),
        }

    def acknowledge(self, request_id, review=None, actor="local-operator"):
        # The same lock covers reservation through dispatch/settlement, including
        # callers in another process. Recheck status and the preview under a write
        # transaction; a late response must never be replaced by an unknown result.
        try:
            with self.guard(request_id), self.store.connection() as db:
                inference_daily.begin_write(db)
                current = self.service.request(request_id, db)
                if review is None:
                    if current["status"] != "pending":
                        raise Conflict("Request is missing or already finalized")
                    review = UnknownOutcomeReview(
                        expected_digest=content_digest(current),
                        runner_stopped=True,
                        evidence_ref="Local operator confirmed the original runner stopped",
                    )
                recorded = current.get("unknown_review")
                if current["status"] == "unknown" and recorded:
                    if all(recorded.get(k) == v for k, v in review.model_dump().items()) and (
                        recorded["actor"] == actor
                    ):
                        return current  # Lost response: exact repeated review is a no-op.
                if (
                    current["status"] != "pending"
                    or content_digest(current) != review.expected_digest
                ):
                    raise Conflict("Request evidence changed. Refresh and review it again.")
                tracked = current.get("runner_tracking") == "file-lock-v1"
                recorded = {
                    **review.model_dump(),
                    "actor": actor,
                    "at": now(),
                    "runner_tracking": "file-lock-v1" if tracked else "legacy_untracked",
                    "provider_outcome_verified": False,
                }
                body = {
                    **{k: v for k, v in current.items() if k != "budget"},
                    "status": "unknown",
                    "error": "operator_acknowledged",
                    "acknowledged_at": recorded["at"],
                    "finished_at": recorded["at"],
                    "unknown_review": recorded,
                }
                db.execute(
                    "UPDATE inference_requests SET status='unknown',body=? WHERE id=?",
                    (json.dumps(body), request_id),
                )
                if current["budget"]:
                    self.service.budgets.event(
                        db, current["budget"]["name"], "outcome_acknowledged", recorded, request_id
                    )
                return self.service.request(request_id, db)
        except OSError:
            raise Conflict(
                "Request runner tracking is unavailable. Ask the operator to check it."
            ) from None
