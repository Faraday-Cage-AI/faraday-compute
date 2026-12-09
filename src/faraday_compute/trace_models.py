"""Opt-in recorded work. Capture consent is separate from answer approval."""

from datetime import UTC, datetime, timedelta
from typing import Annotated, Literal
from uuid import UUID

from pydantic import AwareDatetime, Field, field_validator, model_serializer, model_validator

from .environment_models import RecordedCall, Text
from .learning_models import Contract, Digest, Name
from .source_models import SourcePolicy
from .trace_context import TraceContext

Reference = Annotated[str, Field(min_length=1, max_length=1000)]


class TraceContent(Contract):
    input: Text | None = None
    output: Text | None = None
    calls: list[RecordedCall] | None = Field(default=None, max_length=8)


class CaptureConsent(Contract):
    policy: SourcePolicy
    fields: list[Literal["input", "output", "calls", "outcomes"]] = Field(
        min_length=1, max_length=4
    )
    retention_days: int = Field(ge=1, le=30)
    redaction_ref: Reference

    @model_validator(mode="after")
    def unique_fields(self):
        if len(set(self.fields)) != len(self.fields):
            raise ValueError("Select each capture field once")
        self.fields = sorted(self.fields)
        return self


class TracePolicy(Contract):
    """An explicitly selected workload; no content fields are enabled by default."""

    project: Name
    workflow: Name
    evidence_kind: Literal["synthetic", "customer"]
    source_kind: Literal["application", "erp", "code", "inference"] = "application"
    source_ref: Reference
    code_revision: Annotated[str | None, Field(min_length=1, max_length=160)] = None
    model: Annotated[str | None, Field(min_length=1, max_length=200)] = None
    release: Name | None = None
    consent: CaptureConsent | None = None

    @model_validator(mode="after")
    def matching_project(self):
        if self.consent and self.consent.policy.project != self.project:
            raise ValueError("Capture consent must belong to this project")
        return self


class TraceCapture(TracePolicy):
    trace_id: UUID
    request_id: UUID | None = None
    outcome: Literal["completed", "error", "interrupted"] = "completed"
    duration_ms: int | None = Field(default=None, ge=0, le=86_400_000)
    input_tokens: int | None = Field(default=None, ge=0, le=10_000_000)
    output_tokens: int | None = Field(default=None, ge=0, le=10_000_000)
    client_redactions: int = Field(default=0, ge=0, le=100_000)
    content: TraceContent | None = None
    context: TraceContext | None = None
    operation: Annotated[str | None, Field(min_length=1, max_length=160)] = None

    @model_serializer(mode="wrap")
    def preserve_legacy_payload(self, handler):
        # Old stored records and queued bytes lack context/operation. Do not change
        # their canonical digest when an older SDK retries after this upgrade.
        value = handler(self)
        if value.get("context") is None:
            value.pop("context", None)
        if value.get("operation") is None:
            value.pop("operation", None)
        return value

    @model_validator(mode="after")
    def explicit_capture(self):
        if self.content is not None:
            selected = self.content.model_dump(exclude_none=True)
            if not self.consent or not selected:
                raise ValueError("Content capture requires explicit field-level consent")
            if not set(selected) <= set(self.consent.fields):
                raise ValueError("Content includes fields outside the capture consent")
        return self


class TraceReview(Contract):
    digest: Digest
    outcomes_digest: Digest | None = None
    decision: Literal["approve", "reject"]
    expected: Text | None = None
    group: Annotated[str | None, Field(min_length=1, max_length=200)] = None
    metric: Literal["exact_match", "json_match"] = "exact_match"
    review_ref: Reference

    @model_validator(mode="after")
    def approval_target(self):
        if self.decision == "approve" and (not self.expected or not self.group):
            raise ValueError("Approval needs a reviewed answer and a business-entity group")
        if self.decision == "reject" and (self.expected is not None or self.group is not None):
            raise ValueError("Rejected traces must not include a training target")
        return self


class TraceRevocation(Contract):
    digest: Digest
    reason: Literal["consent_withdrawn", "not_useful", "incorrect_capture"]


class TraceOutcome(Contract):
    """A reported business observation, never an automatic training label."""

    outcome_id: UUID
    project: Name
    trace_id: UUID
    signal: Name
    value: Literal["success", "failure", "inconclusive"]
    basis: Literal["system_record", "human_feedback", "model_judgment"]
    observed_at: AwareDatetime
    evidence_ref: Reference
    note: Annotated[str | None, Field(min_length=1, max_length=4000)] = None
    supersedes: UUID | None = None
    client_redactions: int = Field(default=0, ge=0, le=100_000)

    @field_validator("observed_at")
    @classmethod
    def observation_time(cls, value):
        if value > datetime.now(UTC) + timedelta(minutes=5):
            raise ValueError("Use an observation time no more than five minutes in the future")
        return value.astimezone(UTC)


class TraceExport(Contract):
    name: Name
    trace_ids: list[UUID] = Field(min_length=1, max_length=100)

    @model_validator(mode="after")
    def unique_traces(self):
        if len(set(self.trace_ids)) != len(self.trace_ids):
            raise ValueError("Select each trace once")
        return self


class TraceEnvironmentBuild(TraceExport):
    approved_plan: Digest
    acknowledge_copy: Literal[True]

    @field_validator("acknowledge_copy", mode="before")
    @classmethod
    def explicit_copy(cls, value):
        if value is not True:
            raise ValueError("Acknowledge the environment's separate retention before building")
        return value
