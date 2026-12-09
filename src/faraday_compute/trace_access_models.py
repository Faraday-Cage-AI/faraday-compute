"""Bounded, payload-free receipt for an application's own access check."""

from typing import Literal
from uuid import UUID

from pydantic import AwareDatetime, Field, model_validator

from .learning_models import Contract, Digest


class TraceAccessStatus(Contract):
    kind: Literal["faraday_trace_access"]
    version: int = Field(ge=1, le=1, strict=True)
    credential_id: UUID
    policy_sha256: Digest
    checked_at: AwareDatetime
    expires_at: AwareDatetime
    records_remaining: int = Field(ge=0, le=10000, strict=True)
    records_per_minute: int = Field(ge=1, le=1000, strict=True)
    minute_remaining: int = Field(ge=0, le=1000, strict=True)
    retry_after_seconds: int = Field(ge=0, le=60, strict=True)

    @model_validator(mode="after")
    def consistent(self):
        if self.expires_at <= self.checked_at or self.minute_remaining > self.records_per_minute:
            raise ValueError("Invalid access-check receipt")
        if (self.minute_remaining == 0) != (self.retry_after_seconds > 0):
            raise ValueError("Invalid rate-limit receipt")
        return self
