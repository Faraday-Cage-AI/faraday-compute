"""Immutable, tenant-scoped evidence for training completed outside the controller.

Per Datta, Compute build chat, 11 December 2026: make the real pilot discoverable
in Studio, including weights, evaluation and inference status. Importing evidence
never creates a managed run, registers an endpoint or qualifies a release.
"""

import json
import sqlite3
from typing import Annotated, Literal
from uuid import UUID

from fastapi import APIRouter, HTTPException, Query, Request
from pydantic import AwareDatetime, Field, model_validator

from .inference_budget import USD
from .learning_models import Digest
from .models import Slug, StrictModel, TrainingMethod
from .source_data import encode, sha
from .store import Conflict, Store, now

RecordText = Annotated[str, Field(min_length=1, max_length=500, pattern=r"\S")]
Count = Annotated[int, Field(strict=True, ge=0, le=1_000_000_000)]
Seconds = Annotated[float, Field(ge=0, le=31_536_000, allow_inf_nan=False)]


class RecordedEvaluation(StrictModel):
    dataset_sha256: Digest
    metric: Literal["exact_match", "contains", "json_match"]
    total: int = Field(strict=True, ge=1, le=1_000_000)
    baseline_passed: Count
    trained_passed: Count
    errors: Count = 0

    @model_validator(mode="after")
    def counts(self):
        if max(self.baseline_passed, self.trained_passed + self.errors) > self.total:
            raise ValueError("Evaluation counts must fit the held-out case count")
        return self


class TrainingRecord(StrictModel):
    schema_version: Literal[1] = 1
    name: Slug
    provider: Literal["sagemaker"]
    region: str = Field(pattern=r"^[a-z]{2}(?:-[a-z]+)+-\d$", max_length=30)
    provider_job_name: str = Field(pattern=r"^[A-Za-z0-9][A-Za-z0-9-]{0,62}$")
    completed_at: AwareDatetime
    observed_at: AwareDatetime
    model: RecordText
    model_revision: RecordText
    method: TrainingMethod
    adapter: Literal["lora", "full"]
    evidence_kind: Literal["synthetic", "customer_authorized"]
    data_permission_ref: RecordText
    task: RecordText
    training_dataset_sha256: Digest
    train_examples: Count
    dev_examples: Count
    test_examples: Count
    optimizer_steps: int = Field(strict=True, ge=1, le=1_000_000)
    instance_type: RecordText
    accelerator: RecordText
    program_seconds: Seconds
    elapsed_seconds: Seconds
    billable_seconds: Count
    training_compute_estimate_usd: USD
    price_ref: RecordText
    artifact_sha256: Digest
    artifact_ref: str = Field(
        pattern=r"^s3://[a-z0-9][a-z0-9.-]{1,61}[a-z0-9]/[A-Za-z0-9/_=.,+@-]+$",
        max_length=1000,
    )
    evaluation: RecordedEvaluation
    hosting_attempts: int = Field(strict=True, ge=0, le=1000)
    hosting_outcome: Literal["not_attempted", "capacity_unavailable", "stopped", "failed"]
    source_receipt_sha256: Digest

    @model_validator(mode="after")
    def consistent(self):
        if self.observed_at < self.completed_at or self.program_seconds > self.elapsed_seconds:
            raise ValueError("Recorded timestamps and durations are inconsistent")
        if self.evaluation.total > self.test_examples:
            raise ValueError("Evaluation cases exceed the recorded test partition")
        if (self.hosting_attempts == 0) != (self.hosting_outcome == "not_attempted"):
            raise ValueError("Hosting outcome must match the recorded attempts")
        return self


class TrainingRecords:
    def __init__(self, settings):
        self.settings = settings
        self.store = Store(settings.data_dir)
        with self.store.connection() as db:
            db.execute("""CREATE TABLE IF NOT EXISTS training_records (
                id TEXT PRIMARY KEY, tenant TEXT NOT NULL,
                digest TEXT NOT NULL, body TEXT NOT NULL
            )""")

    def identity(self, spec):
        return sha(
            encode([self.settings.tenant, spec.provider, spec.region, spec.provider_job_name])
        )[:32]

    def decode(self, row):
        try:
            body = json.loads(row["body"])
            spec = TrainingRecord.model_validate(body["spec"])
            if (
                body["tenant"] != self.settings.tenant
                or body["id"] != row["id"]
                or body["id"] != self.identity(spec)
                or sha(encode(body)) != row["digest"]
            ):
                raise ValueError()
        except (ValueError, TypeError, KeyError):
            raise Conflict("Training record integrity check failed") from None
        # These fields are derived, never accepted from an import. Recorded past
        # success is not controller ownership, current serving or release approval.
        return {
            **body,
            "digest": row["digest"],
            "origin": "recorded",
            "controller_managed": False,
            "serving_available": False,
            "release_eligible": False,
            "files_verified_now": False,
        }

    def get(self, identifier):
        with self.store.connection() as db:
            row = db.execute(
                "SELECT * FROM training_records WHERE id=? AND tenant=?",
                (identifier, self.settings.tenant),
            ).fetchone()
            if row is None:
                raise KeyError(identifier)
            return self.decode(row)

    def create(self, spec, actor="local-operator"):
        identifier = self.identity(spec)
        body = {
            "id": identifier,
            "tenant": self.settings.tenant,
            "imported_at": now(),
            "imported_by": actor,
            "spec": spec.model_dump(mode="json"),
        }
        with self.store.connection() as db:
            db.execute("BEGIN IMMEDIATE")
            previous = db.execute(
                "SELECT * FROM training_records WHERE id=? AND tenant=?",
                (identifier, self.settings.tenant),
            ).fetchone()
            if previous:
                saved = self.decode(previous)
                if saved["spec"] != body["spec"]:
                    raise Conflict("This cloud job already has a different immutable record")
                return saved
            db.execute(
                "INSERT INTO training_records VALUES(?,?,?,?)",
                (identifier, self.settings.tenant, sha(encode(body)), json.dumps(body)),
            )
        return self.get(identifier)

    def list(self, before=None, limit=50):
        if not 1 <= limit <= 100 or (before is not None and before < 1):
            raise ValueError("Use a bounded training record page")
        items, errors = [], []
        with self.store.connection() as db:
            rows = db.execute(
                "SELECT rowid,* FROM training_records WHERE tenant=?"
                + (" AND rowid<?" if before else "")
                + " ORDER BY rowid DESC LIMIT ?",
                (self.settings.tenant, *((before,) if before else ()), limit + 1),
            ).fetchall()
            for row in rows[:limit]:
                try:
                    items.append(self.decode(row))
                except Conflict:
                    errors.append({"id": row["id"], "detail": "Record failed integrity checks"})
        return {
            "items": items,
            "errors": errors,
            "next_cursor": rows[limit - 1]["rowid"] if len(rows) > limit else None,
        }


def training_record_router(service):
    router = APIRouter(prefix="/v1/training-records", tags=["Recorded training"])

    def call(fn, *args):
        try:
            return fn(*args)
        except (sqlite3.Error, OSError):
            raise HTTPException(
                503, "Training records are unavailable; check saved state"
            ) from None

    @router.get("")
    def listing(
        before: int | None = Query(default=None, ge=1),
        limit: int = Query(default=50, ge=1, le=100),
    ):
        return call(service.list, before, limit)

    @router.post("", status_code=201)
    def create(body: TrainingRecord, request: Request):
        return call(service.create, body, request.state.principal.get("email") or "operator-token")

    @router.get("/{identifier}")
    def detail(identifier: UUID):
        return call(service.get, identifier.hex)

    return router
