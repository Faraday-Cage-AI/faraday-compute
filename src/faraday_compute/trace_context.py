"""Bounded traceparent interoperability. Correlation is never an access grant."""

import re
import secrets
from typing import Annotated

from pydantic import ConfigDict, Field, StrictBool, field_validator, model_validator

from .learning_models import Contract

TraceId = Annotated[str, Field(pattern=r"^[0-9a-f]{32}$")]
SpanId = Annotated[str, Field(pattern=r"^[0-9a-f]{16}$")]
_HEADER = re.compile(r"([0-9a-f]{2})-([0-9a-f]{32})-([0-9a-f]{16})-([0-9a-f]{2})")


def _identifier(size):
    while True:
        value = secrets.token_hex(size)
        if int(value, 16):
            return value


class TraceContext(Contract):
    """One step in a distributed request; no baggage, permissions or business IDs."""

    model_config = ConfigDict(extra="forbid", frozen=True)
    trace_id: TraceId
    span_id: SpanId
    parent_span_id: SpanId | None = None
    sampled: StrictBool = True

    @field_validator("trace_id", "span_id", "parent_span_id")
    @classmethod
    def nonzero(cls, value):
        if value is not None and not int(value, 16):
            raise ValueError("Trace and span identifiers must not be all zeros")
        return value

    @model_validator(mode="after")
    def distinct_parent(self):
        if self.parent_span_id == self.span_id:
            raise ValueError("A step cannot be its own parent")
        return self

    @classmethod
    def new(cls):
        return cls(trace_id=_identifier(16), span_id=_identifier(8))

    def child(self):
        span = _identifier(8)
        while span == self.span_id:
            span = _identifier(8)
        return TraceContext(
            trace_id=self.trace_id,
            span_id=span,
            parent_span_id=self.span_id,
            sampled=self.sampled,
        )

    def headers(self):
        """Inject only into an explicitly approved destination; never copy other headers."""
        return {"traceparent": f"00-{self.trace_id}-{self.span_id}-0{int(self.sampled)}"}

    @classmethod
    def from_traceparent(cls, value):
        """Invalid, ambiguous or oversized input starts a new trace at the receiving scope.

        Parse the standard prefix of future versions, then emit version 00 with only
        its sampled bit. This helper does not implement tracestate/baggage forwarding.
        https://www.w3.org/TR/trace-context/#versioning-of-traceparent
        """
        if not isinstance(value, str) or len(value) > 512:
            return None
        value = value.strip(" \t")
        if len(value) < 55 or any(ord(c) < 32 or ord(c) > 126 for c in value) or "," in value:
            return None
        match = _HEADER.fullmatch(value[:55])
        if not match or match[1] == "ff":
            return None
        if len(value) > 55 and (match[1] == "00" or value[55] != "-"):
            return None
        try:
            return cls(trace_id=match[2], span_id=match[3], sampled=bool(int(match[4], 16) & 1))
        except ValueError:
            return None

    @classmethod
    def from_headers(cls, headers):
        """Read one case-insensitive traceparent from an explicitly supplied header map."""
        try:
            values = []
            for index, (key, value) in enumerate(headers.items()):
                if index >= 256:
                    return None
                if isinstance(key, str) and key.lower() == "traceparent":
                    values.append(value)
                    if len(values) > 1:
                        return None
            return cls.from_traceparent(values[0]) if values else None
        except Exception:
            return None
