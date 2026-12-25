"""Immutable, tenant-scoped evidence for training completed outside the controller.

Per Datta, Compute build chat, 11 December 2026: make the real pilot discoverable
in Studio, including weights, evaluation and inference status. Importing evidence
never creates a managed run, registers an endpoint or qualifies a release.
"""

import json
from typing import Annotated, Literal
from uuid import UUID

from fastapi import APIRouter, HTTPException, Query, Request
from pydantic import AwareDatetime, Field, model_validator

from .db import DatabaseError
from .inference_budget import USD
from .learning_models import Digest
from .models import Slug, StrictModel, TrainingMethod
from .source_data import encode, sha
from .store import Conflict, Store, now

RecordText = Annotated[str, Field(min_length=1, max_length=500, pattern=r"\S")]
Count = Annotated[int, Field(strict=True, ge=0, le=1_000_000_000)]
Seconds = Annotated[float, Field(ge=0, le=31_536_000, allow_inf_nan=False)]


class RecordedBenchmark(StrictModel):
    """One complete pass over the parent evaluation, excluding provisioning."""

    variant: Literal["base", "trained", "packed", "reference"]
    model: str = Field(min_length=1, max_length=120, pattern=r"\S")
    precision: Literal["bf16", "fp16", "fp32", "int8", "int4"]
    dataset_sha256: Digest
    total: int = Field(strict=True, ge=1, le=1_000_000)
    passed: Count
    scope: Literal["worker", "endpoint"]
    instance_type: str = Field(pattern=r"^ml\.[a-z0-9]+\.[a-z0-9]+$", max_length=50)
    gpu_count: int = Field(strict=True, ge=1, le=128)
    batch_size: int = Field(strict=True, ge=1, le=1024)
    elapsed_seconds: Seconds
    p50_task_ms: Seconds
    p95_task_ms: Seconds
    input_tokens: Count
    output_tokens: Count
    active_compute_estimate_usd: USD

    @model_validator(mode="after")
    def timings(self):
        if not 0 < self.p50_task_ms <= self.p95_task_ms <= self.elapsed_seconds * 1000 + 1:
            raise ValueError("Task latency percentiles must fit the timed pass")
        if self.variant == "packed" and self.precision not in {"int4", "int8"}:
            raise ValueError("Use the actual packed precision")
        return self


class RecordedEvaluation(StrictModel):
    dataset_sha256: Digest
    metric: Literal["exact_match", "contains", "json_match"]
    total: int = Field(strict=True, ge=1, le=1_000_000)
    baseline_passed: Count
    trained_passed: Count
    errors: Count = 0
    benchmarks: list[RecordedBenchmark] = Field(
        default_factory=list, max_length=12, exclude_if=lambda v: not v
    )

    @model_validator(mode="after")
    def counts(self):
        if max(self.baseline_passed, self.trained_passed + self.errors) > self.total:
            raise ValueError("Evaluation counts must fit the held-out case count")
        seen = set()
        for row in self.benchmarks:
            if (
                row.total != self.total
                or row.dataset_sha256 != self.dataset_sha256
                or row.passed > self.total
            ):
                raise ValueError("Benchmark must cover the same held-out tasks")
            if (row.variant == "base" and row.passed != self.baseline_passed) or (
                row.variant == "trained" and row.passed != self.trained_passed
            ):
                raise ValueError("Benchmark conflicts with recorded evaluation")
            key = (
                row.model,
                row.variant,
                row.precision,
                row.instance_type,
                row.scope,
                row.gpu_count,
                row.batch_size,
            )
            if key in seen:
                raise ValueError("Duplicate benchmark configuration")
            seen.add(key)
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
        if any(
            r.variant != "reference" and r.model != self.model for r in self.evaluation.benchmarks
        ):
            raise ValueError("Use reference for a different model")
        if (self.hosting_attempts == 0) != (self.hosting_outcome == "not_attempted"):
            raise ValueError("Hosting outcome must match the recorded attempts")
        return self


class PlacementAttempt(StrictModel):
    """An earlier placement with no completed requests and no associated score."""

    outcome: Literal["capacity_unavailable", "stopped_before_allocation", "worker_startup_failed"]
    elapsed_seconds: Seconds
    compute_upper_bound_usd: USD


class BenchmarkReceipt(StrictModel):
    """A completed, external observation. Never starts compute or qualifies a release."""

    resource_name: str = Field(pattern=r"^[A-Za-z0-9][A-Za-z0-9-]{0,62}$")
    source_receipt_sha256: Digest
    parent_artifact_sha256: Digest
    candidate_sha256: Digest
    observed_at: AwareDatetime
    compute_seconds: Seconds
    compute_estimate_usd: USD
    cost_basis: Literal["billable", "provision_to_removal"]
    startup_seconds: Seconds | None = None
    benchmark: RecordedBenchmark
    worker_http: bool = Field(default=False, strict=True, exclude_if=lambda value: not value)
    earlier_placements: list[PlacementAttempt] = Field(
        default_factory=list, max_length=8, exclude_if=lambda value: not value
    )

    @model_validator(mode="after")
    def clock(self):
        b = self.benchmark
        if not self.compute_seconds or self.compute_seconds + 1 < b.elapsed_seconds + (
            self.startup_seconds or 0
        ):
            raise ValueError("Pass and startup must fit the measured compute window")
        if self.compute_estimate_usd < b.active_compute_estimate_usd:
            raise ValueError("Total compute must cover the timed pass")
        if self.worker_http and b.scope != "worker":
            raise ValueError("An internal worker request cannot represent remote endpoint latency")
        if b.scope == "endpoint" and (
            self.startup_seconds is None or self.cost_basis != "provision_to_removal"
        ):
            raise ValueError("Record endpoint startup and the full window through removal")
        if b.scope == "worker" and self.cost_basis != "billable":
            raise ValueError("Use billable time for worker benchmarks")
        return self

    def check_parent(self, spec):
        b = self.benchmark
        evaluation = spec.evaluation
        if (
            self.parent_artifact_sha256 != spec.artifact_sha256
            or self.observed_at < spec.completed_at
        ):
            raise Conflict("Benchmark must follow the recorded training artifact")
        if (
            b.dataset_sha256 != evaluation.dataset_sha256
            or b.total != evaluation.total
            or b.passed > b.total
        ):
            raise Conflict("Benchmark must cover the recorded held-out split")
        if b.variant in ("packed", "trained"):
            if b.model != spec.model or self.candidate_sha256 != spec.artifact_sha256:
                raise Conflict("Use the recorded adapter for a trained or packed comparison")
        elif b.variant == "base" and b.model != spec.model:
            raise Conflict("Different models must be recorded as references")


class TrainingRecords:
    def __init__(self, settings):
        self.settings = settings
        self.store = Store(settings)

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

    def _measurement_id(self, identifier, detail):
        return sha(
            encode([self.settings.tenant, identifier, detail.benchmark.scope, detail.resource_name])
        )[:32]

    def _measurements(self, db, records):
        if not records:
            return
        by_id = {record["id"]: record for record in records}
        keys = ",".join("?" for _ in by_id)
        rows = db.execute(
            f"SELECT * FROM recorded_measurements WHERE tenant=? "
            f"AND record_id IN ({keys}) ORDER BY rowid",
            (self.settings.tenant, *by_id),
        ).fetchall()
        for row in rows:
            record = by_id[row["record_id"]]
            try:
                body = json.loads(row["body"])
                receipt = BenchmarkReceipt.model_validate(body["receipt"])
                if (
                    body["record_id"] != record["id"]
                    or body["tenant"] != self.settings.tenant
                    or row["id"] != self._measurement_id(record["id"], receipt)
                    or sha(encode(body)) != row["digest"]
                ):
                    raise ValueError()
                receipt.check_parent(TrainingRecord.model_validate(record["spec"]))
            except (TypeError, ValueError, KeyError):
                record["measurement_error"] = True
                continue
            record.setdefault("measurements", []).append(receipt.model_dump(mode="json"))

    def measure(self, identifier, receipt: BenchmarkReceipt, actor="local-operator"):
        key = self._measurement_id(identifier, receipt)
        tenant = self.settings.tenant
        item = receipt.model_dump(mode="json")
        with self.store.connection() as db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute(
                "SELECT * FROM training_records WHERE id=? AND tenant=?", (identifier, tenant)
            ).fetchone()
            if row is None:
                raise KeyError(identifier)
            parent = self.decode(row)
            receipt.check_parent(TrainingRecord.model_validate(parent["spec"]))
            self._measurements(db, [parent])
            if parent.get("measurement_error"):
                raise Conflict("Benchmark receipt integrity check failed")
            measurements = parent.get("measurements", [])
            for prior in measurements:
                if self._measurement_id(identifier, BenchmarkReceipt.model_validate(prior)) == key:
                    if prior != item:
                        raise Conflict("This resource already has a different benchmark receipt")
                    return prior
            if len(measurements) >= 12:
                raise Conflict("A recorded run can have up to twelve follow-up measurements")
            body = {
                "tenant": tenant,
                "record_id": identifier,
                "receipt": item,
                "imported_at": now(),
                "imported_by": actor,
            }
            db.execute(
                "INSERT INTO recorded_measurements(id,tenant,record_id,digest,body) "
                "VALUES (?,?,?,?,?)",
                (key, tenant, identifier, sha(encode(body)), json.dumps(body)),
            )
        return item

    def get(self, identifier):
        with self.store.connection() as db:
            row = db.execute(
                "SELECT * FROM training_records WHERE id=? AND tenant=?",
                (identifier, self.settings.tenant),
            ).fetchone()
            if row is None:
                raise KeyError(identifier)
            result = self.decode(row)
            self._measurements(db, [result])
            return result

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
                self._measurements(db, [saved])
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
            self._measurements(db, items)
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
        except (DatabaseError, OSError):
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

    @router.post("/{identifier}/measurements", status_code=201)
    def measure(identifier: UUID, body: BenchmarkReceipt, request: Request):
        return call(
            service.measure,
            identifier.hex,
            body,
            request.state.principal.get("email") or "operator-token",
        )

    @router.get("/{identifier}")
    def detail(identifier: UUID):
        return call(service.get, identifier.hex)

    return router
