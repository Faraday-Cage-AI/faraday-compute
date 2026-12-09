"""Explicit OpenTelemetry span selection, sanitized before the Faraday HTTP boundary."""

import math
import os
import threading
import time
from collections.abc import Sequence
from typing import Annotated
from uuid import NAMESPACE_URL, uuid5

from opentelemetry.sdk.trace import ReadableSpan
from opentelemetry.sdk.trace.export import SpanExporter, SpanExportResult
from opentelemetry.trace import StatusCode
from pydantic import Field, field_validator

from .learning_models import Contract
from .telemetry import DeliveryError, HTTPTraceTransport, _capture_payload
from .trace_context import TraceContext
from .trace_models import TraceCapture, TracePolicy
from .trace_redaction import KEY, redact

Name = Annotated[str, Field(min_length=1, max_length=160)]
MAX_SPANS = 128
MAX_BATCH_BYTES = 1_048_576


class SpanSelection(Contract):
    """Literal operation and scope names; never enable all instrumentation implicitly."""

    instrumentation_scope: Name
    span_names: list[Name] = Field(min_length=1, max_length=32)
    input_attribute: Name | None = None
    output_attribute: Name | None = None

    @field_validator("instrumentation_scope", "input_attribute", "output_attribute")
    @classmethod
    def safe_reference(cls, value):
        if value is not None:
            value.encode("utf-8")
        if value is not None and (
            not value.strip() or any(ord(c) < 32 for c in value) or redact(value)[1]
        ):
            raise ValueError("Choose a non-secret, nonempty name without control characters")
        return value

    @field_validator("input_attribute", "output_attribute")
    @classmethod
    def not_secret_field(cls, value):
        if value is not None and KEY.search(value):
            raise ValueError("Do not select credential, token or secret attributes")
        return value

    @field_validator("span_names")
    @classmethod
    def literal_names(cls, values):
        if len(values) != len(set(values)):
            raise ValueError("Choose each operation once")
        for value in values:
            cls.safe_reference(value)
        return values


class FaradaySpanExporter(SpanExporter):
    """Use with BatchSpanProcessor. SUCCESS means selected payloads reached the transport.

    One export at a time; flush and shutdown are safe concurrently. No extra queue
    or disk storage. The caller's processor owns its bounded in-memory span queue.
    Socket timeout and a batch deadline bound retries; an in-flight transport can
    outlive the batch deadline. Custom local transports must impose their own limits.
    """

    def __init__(
        self,
        base_url=None,
        *,
        capture,
        selection,
        token_env="FARADAY_TRACE_TOKEN",
        export_timeout_millis=2000,
        socket_timeout_seconds=2,
        max_attempts=3,
        access_client_id_env=None,
        access_client_secret_env=None,
        transport=None,
    ):
        self._policy = TracePolicy.model_validate(capture).model_copy(deep=True)
        self._selection = SpanSelection.model_validate(selection).model_copy(deep=True)
        if redact(self._policy.model_dump(mode="json"))[1]:
            raise ValueError("Remove secrets from capture metadata and permission references")
        allowed = self._policy.consent.fields if self._policy.consent else ()
        for field in ("input", "output"):
            if getattr(self._selection, field + "_attribute") and field not in allowed:
                raise ValueError(f"Selecting {field} requires that field in the capture consent")
        if type(export_timeout_millis) is not int or not 100 <= export_timeout_millis <= 10_000:
            raise ValueError("Choose an export deadline from 100 to 10000 milliseconds")
        if type(max_attempts) is not int or not 1 <= max_attempts <= 5:
            raise ValueError("Choose between one and five delivery attempts")
        if (base_url is None) == (transport is None):
            raise ValueError("Select an operator origin or an explicit local transport")
        if transport is not None and (access_client_id_env or access_client_secret_env):
            raise ValueError("Cloudflare service credentials require the HTTP transport")
        self._send = transport or HTTPTraceTransport(
            base_url,
            token_env,
            socket_timeout_seconds,
            access_client_id_env,
            access_client_secret_env,
        )
        if not callable(self._send):
            raise ValueError("An explicit transport must be callable")
        self._budget = export_timeout_millis / 1000
        self._attempts = max_attempts
        self._names = frozenset(self._selection.span_names)
        self._pid = os.getpid()
        self._closed = threading.Event()
        self._export_lock = threading.Lock()
        self._stats_lock = threading.Lock()
        self._last_success = True
        self._counts = dict(
            seen=0,
            filtered=0,
            invalid=0,
            selected=0,
            content_omitted=0,
            delivered=0,
            delivery_failed=0,
            retry_requests=0,
            timed_out=0,
            rejected_batches=0,
        )

    def _count(self, name, amount=1):
        if self._pid == os.getpid():
            with self._stats_lock:
                self._counts[name] += amount

    def stats(self):
        if self._pid != os.getpid():
            return {**self._counts, "closed": True, "forked": True}
        with self._stats_lock:
            return {**self._counts, "closed": self._closed.is_set(), "forked": False}

    def _content(self, span):
        keys = {
            field: getattr(self._selection, field + "_attribute") for field in ("input", "output")
        }
        keys = {field: key for field, key in keys.items() if key is not None}
        if not keys:
            return None  # Do not even access span.attributes in metadata mode.
        try:
            attributes = span.attributes
            content = {}
            for field, key in keys.items():
                value = attributes.get(key) if attributes is not None else None
                if type(value) is not str or not 1 <= len(value) <= 16000 or not value.strip():
                    raise ValueError("Missing or invalid selected text")
                value.encode("utf-8")
                content[field] = value
            return content
        except Exception:
            self._count("content_omitted")
            return None

    def _capture(self, span):
        if not isinstance(span, ReadableSpan):
            raise ValueError("Expected an ended OpenTelemetry span")
        scope = span.instrumentation_scope
        if (
            span.name not in self._names
            or scope is None
            or scope.name != self._selection.instrumentation_scope
        ):
            return None
        context = span.context
        if context is None or not context.is_valid:
            raise ValueError("Invalid span context")
        if not context.trace_flags.sampled:
            return None
        parent = span.parent
        if parent is not None and (not parent.is_valid or parent.trace_id != context.trace_id):
            raise ValueError("Invalid parent context")
        start, end = span.start_time, span.end_time
        if not all(type(t) is int and 0 < t < 2**64 for t in (start, end)):
            raise ValueError("Expected finite ended span timing")
        if not 0 <= end - start <= 86_400_000_000_000:
            raise ValueError("Span duration is outside capture limits")
        link = TraceContext(
            trace_id=f"{context.trace_id:032x}",
            span_id=f"{context.span_id:016x}",
            parent_span_id=f"{parent.span_id:016x}" if parent is not None else None,
            sampled=True,
        )
        identifier = uuid5(
            NAMESPACE_URL,
            f"faraday-compute:otel:{self._policy.project}:{link.trace_id}:{link.span_id}",
        )
        return TraceCapture(
            **self._policy.model_dump(mode="json"),
            trace_id=identifier,
            context=link,
            operation=span.name,
            duration_ms=(end - start) // 1_000_000,
            outcome="error" if span.status.status_code is StatusCode.ERROR else "completed",
            content=self._content(span),
        )

    def _deliver(self, payload, deadline):
        for attempt in range(self._attempts):
            if self._closed.is_set() or time.monotonic() >= deadline:
                self._count("timed_out")
                break
            if attempt:
                self._count("retry_requests")
            try:
                self._send(payload)
                self._count("delivered")
                return True
            except DeliveryError as error:
                if not error.retryable or attempt + 1 == self._attempts:
                    break
                delay = error.retry_after if error.retry_after is not None else 0.05 * 2**attempt
                remaining = deadline - time.monotonic()
                if delay >= remaining:
                    self._count("timed_out")
                    break  # Never retry earlier than a server's requested delay.
                if self._closed.wait(delay):
                    break
            except Exception:
                break  # Do not log exception details or retry an unknown local failure.
        self._count("delivery_failed")
        return False

    def export(self, spans):
        if self._pid != os.getpid() or self._closed.is_set():
            return SpanExportResult.FAILURE
        deadline = time.monotonic() + self._budget
        if not self._export_lock.acquire(timeout=self._budget):
            self._count("rejected_batches")
            return SpanExportResult.FAILURE
        try:
            self._last_success = False
            if self._closed.is_set() or not isinstance(spans, Sequence) or len(spans) > MAX_SPANS:
                self._count("rejected_batches")
                return SpanExportResult.FAILURE
            self._count("seen", len(spans))
            payloads, size, valid = [], 0, True
            for span in spans:
                if time.monotonic() >= deadline or self._closed.is_set():
                    self._count("timed_out")
                    return SpanExportResult.FAILURE
                try:
                    capture = self._capture(span)
                    if capture is None:
                        self._count("filtered")
                        continue
                    try:
                        payload = _capture_payload(capture)
                    except (ValueError, UnicodeError):
                        if capture.content is None:
                            raise
                        self._count("content_omitted")
                        payload = _capture_payload(capture.model_copy(update={"content": None}))
                    size += len(payload)
                    if size > MAX_BATCH_BYTES:
                        self._count("rejected_batches")
                        return SpanExportResult.FAILURE
                    payloads.append(payload)
                    self._count("selected")
                except Exception:
                    self._count("invalid")
                    valid = False
            for payload in payloads:
                if not self._deliver(payload, deadline):
                    return SpanExportResult.FAILURE
            self._last_success = valid
            return SpanExportResult.SUCCESS if valid else SpanExportResult.FAILURE
        finally:
            self._export_lock.release()

    def force_flush(self, timeout_millis=30000):
        if self._pid != os.getpid():
            return False
        if (
            type(timeout_millis) not in (int, float)
            or not math.isfinite(timeout_millis)
            or timeout_millis < 0
        ):
            return False
        if not self._export_lock.acquire(timeout=min(timeout_millis / 1000, 30)):
            return False
        try:
            return self._last_success and not self._closed.is_set()
        finally:
            self._export_lock.release()

    def shutdown(self):
        if self._pid != os.getpid():
            return
        self._closed.set()
        if self._export_lock.acquire(timeout=self._budget):
            self._export_lock.release()
