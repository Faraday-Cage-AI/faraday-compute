"""Opt-in, bounded, best-effort trace delivery. Never retries model or tool calls."""

import http.client
import json
import math
import os
import queue
import sqlite3
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from contextlib import contextmanager
from contextvars import ContextVar
from datetime import UTC, datetime
from uuid import uuid4

from .telemetry_instrumentation import observe, select, tool
from .telemetry_outbox import OutboxError, TraceOutbox, _digest, _Outbox
from .trace_context import TraceContext
from .trace_models import TraceCapture, TraceContent, TraceOutcome, TracePolicy
from .trace_outcomes import MAX_OUTCOME_BYTES
from .trace_redaction import redact

MAX_BYTES = 65_536
_INHERIT = object()


class DeliveryError(Exception):
    """A payload-free transport failure; only transient failures may be retried."""

    def __init__(self, retryable=False, *, status=None, retry_after=None):
        self.retryable = retryable
        self.status = status
        self.retry_after = (
            retry_after
            if type(retry_after) in {int, float}
            and math.isfinite(retry_after)
            and 0 <= retry_after <= 3600
            else None
        )
        super().__init__("Trace delivery failed")


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


class HTTPTraceTransport:
    def __init__(
        self,
        base_url,
        token_env="FARADAY_API_TOKEN",
        timeout_seconds=2,
        access_client_id_env=None,
        access_client_secret_env=None,
    ):
        parsed = urllib.parse.urlsplit(base_url)
        try:
            _ = parsed.port
        except ValueError:
            raise ValueError("Use a valid operator origin port") from None
        if (
            parsed.scheme not in {"http", "https"}
            or not parsed.hostname
            or parsed.username is not None
            or parsed.password is not None
            or parsed.query
            or parsed.fragment
            or parsed.path not in {"", "/"}
            or (parsed.scheme == "http" and parsed.hostname not in {"127.0.0.1", "::1"})
            or any(ord(c) < 33 for c in base_url)
        ):
            raise ValueError("Use an HTTPS operator origin, or an HTTP loopback IP")
        token = os.getenv(token_env, "")
        if not 32 <= len(token) <= 4096 or not token.isascii() or any(c.isspace() for c in token):
            raise ValueError("Configure the trace credential in the selected environment variable")
        if not 0.1 <= timeout_seconds <= 10:
            raise ValueError("Choose a trace socket timeout between 0.1 and 10 seconds")
        self._url = base_url.rstrip("/") + "/v1/traces"
        self._outcome_url = base_url.rstrip("/") + "/v1/trace-outcomes"
        self._access_url = base_url.rstrip("/") + "/v1/trace-credentials/self"
        self._token = token
        self._timeout = timeout_seconds
        self._access_headers = {}
        if access_client_id_env or access_client_secret_env:
            if not (access_client_id_env and access_client_secret_env) or parsed.scheme != "https":
                raise ValueError(
                    "Cloudflare service access requires HTTPS and both environment names"
                )
            values = [
                os.getenv(name, "") for name in (access_client_id_env, access_client_secret_env)
            ]
            if any(
                not 1 <= len(value) <= 4096
                or not value.isascii()
                or any(c.isspace() for c in value)
                for value in values
            ):
                raise ValueError("Configure both Cloudflare service credentials in the environment")
            self._access_headers = dict(
                zip(("CF-Access-Client-Id", "CF-Access-Client-Secret"), values, strict=True)
            )
        # Never forward credentials to redirects or an implicitly configured HTTP proxy.
        self._opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), _NoRedirect())

    def outbox_binding(self):
        parsed = urllib.parse.urlsplit(self._url)
        return _digest(
            json.dumps(
                [
                    parsed.scheme,
                    parsed.hostname,
                    parsed.port or (443 if parsed.scheme == "https" else 80),
                    self._token,
                    self._access_headers,
                ],
                sort_keys=True,
            ).encode()
        )

    def __call__(self, payload):
        return self._post(payload, self._url)

    def outcome(self, payload):
        return self._post(payload, self._outcome_url)

    def access_status(self):
        """One read, no retry, no payload. Error bodies and redirects are never read."""
        request = urllib.request.Request(
            self._access_url,
            headers={
                "Authorization": f"Bearer {self._token}",
                "Accept": "application/json",
                "Cache-Control": "no-store",
                **self._access_headers,
            },
            method="GET",
        )
        try:
            with self._opener.open(request, timeout=self._timeout) as response:
                if (
                    response.status != 200
                    or response.headers.get_content_type() != "application/json"
                ):
                    raise DeliveryError(status=response.status)
                body = response.read(8193)
                if len(body) > 8192:
                    raise DeliveryError(status=200)
                return body
        except urllib.error.HTTPError as exc:
            exc.close()
            raise DeliveryError(status=exc.code) from None
        except (urllib.error.URLError, OSError, TimeoutError, http.client.HTTPException):
            raise DeliveryError() from None

    def _post(self, payload, url):
        request = urllib.request.Request(
            url,
            data=payload,
            headers={
                "Authorization": f"Bearer {self._token}",
                "Content-Type": "application/json",
                **self._access_headers,
            },
            method="POST",
        )
        try:
            with self._opener.open(request, timeout=self._timeout) as response:
                if response.status not in {200, 201}:
                    raise DeliveryError()
                # Do not read or retain a response containing captured content.
        except urllib.error.HTTPError as exc:
            # Read only the bounded delay header; never store response bodies.
            retry_after = None
            raw_delay = exc.headers.get("Retry-After", "")
            if len(raw_delay) <= 10 and raw_delay.isascii() and raw_delay.isdigit():
                retry_after = min(int(raw_delay), 3600)
            exc.close()
            raise DeliveryError(
                exc.code == 429 or 500 <= exc.code <= 599,
                status=exc.code,
                retry_after=retry_after,
            ) from None
        except (urllib.error.URLError, OSError, TimeoutError):
            raise DeliveryError(True) from None


def _bounded_copy(value):
    """Copy only plain JSON, rejecting large/deep/cyclic objects before serialization."""
    remaining = MAX_BYTES

    def copy(item, depth=0):
        nonlocal remaining
        remaining -= 16
        if remaining < 0 or depth > 24:
            raise ValueError("Trace content exceeds bounds")
        if item is None or type(item) is bool:
            return item
        if type(item) in {int, float}:
            if not math.isfinite(item) or abs(item) > 1e100:
                raise ValueError("Use bounded JSON numbers")
            return item
        if type(item) is str:
            if len(item) > remaining:
                raise ValueError("Trace content exceeds bounds")
            remaining -= len(item.encode("utf-8"))
            if remaining < 0:
                raise ValueError("Trace content exceeds bounds")
            return item
        if type(item) is dict and len(item) <= 4096:
            if any(type(key) is not str for key in item):
                raise ValueError("Use string JSON keys")
            return {copy(key, depth + 1): copy(v, depth + 1) for key, v in item.items()}
        if type(item) is list and len(item) <= 4096:
            return [copy(v, depth + 1) for v in item]
        raise ValueError("Use plain bounded JSON")

    return copy(value)


def _capture_payload(capture):
    """Share the same bounded, sanitized wire format with explicitly selected adapters."""
    body = capture.model_dump(mode="json", exclude={"content"})
    content = capture.content
    if content is not None and len(content.calls or []) > 8:
        raise ValueError("Too many recorded calls")
    body["content"] = (
        _bounded_copy(
            {
                "input": content.input,
                "output": content.output,
                "calls": [
                    dict(
                        name=c.name,
                        description=c.description,
                        arguments=c.arguments,
                        result=c.result,
                    )
                    for c in content.calls
                ]
                if content.calls is not None
                else None,
            }
        )
        if content is not None
        else None
    )
    if len(json.dumps(body).encode()) > MAX_BYTES:
        raise ValueError("Trace exceeds bounds")
    metadata = {
        k: v for k, v in body.items() if k not in {"content", "input_tokens", "output_tokens"}
    }
    if redact(metadata)[1]:
        raise ValueError("Unsafe trace metadata")
    body["content"], count = redact(body["content"])
    body["client_redactions"] += count
    payload = json.dumps(body, allow_nan=False).encode()
    if len(payload) > MAX_BYTES:
        raise ValueError("Trace exceeds bounds")
    return payload


class TraceClient:
    """One daemon worker and a finite queue per application process.

    Construct after forking. Call close at shutdown, not after every request.
    A queue outage drops telemetry; it does not rerun application work.
    """

    def __init__(
        self,
        base_url=None,
        *,
        token_env="FARADAY_API_TOKEN",
        transport=None,
        outcome_transport=None,
        capacity=128,
        max_attempts=3,
        max_age_seconds=30,
        timeout_seconds=2,
        access_client_id_env=None,
        access_client_secret_env=None,
        outbox: TraceOutbox | None = None,
        destination_id=None,
    ):
        if (base_url is None) == (transport is None):
            raise ValueError("Select an operator origin or an explicit local transport")
        if (
            type(capacity) is not int
            or not 1 <= capacity <= 1024
            or type(max_attempts) is not int
            or not 1 <= max_attempts <= 5
        ):
            raise ValueError("Choose queue capacity 1–1024 and attempts 1–5")
        if not 0.1 <= max_age_seconds <= 60:
            raise ValueError("Queued traces may live for 0.1–60 seconds")
        if transport is not None and (access_client_id_env or access_client_secret_env):
            raise ValueError("Cloudflare service credentials require the HTTP transport")
        self._send = transport or HTTPTraceTransport(
            base_url, token_env, timeout_seconds, access_client_id_env, access_client_secret_env
        )
        if not callable(self._send):
            raise ValueError("An explicit transport must be callable")
        if outcome_transport is not None and (transport is None or not callable(outcome_transport)):
            raise ValueError("An outcome transport requires an explicit local trace transport")
        self._send_outcome = self._send.outcome if transport is None else outcome_transport
        self._queue = queue.Queue(maxsize=capacity)
        self._attempts = max_attempts
        self._age = max_age_seconds
        self._pid = os.getpid()
        self._active_context = ContextVar("faraday_request_context", default=None)
        self._condition = threading.Condition()
        self._stop = threading.Event()
        self._closed = False
        self._worker = None
        self._counts = dict(accepted=0, delivered=0, failed=0, dropped=0, suppressed_content=0)
        self._pending = 0
        self._outbox = None
        if outbox is not None:
            if not isinstance(outbox, TraceOutbox):
                raise ValueError("Use TraceOutbox to explicitly approve local payload storage")
            if transport is not None:
                if (
                    not isinstance(destination_id, str)
                    or not 1 <= len(destination_id) <= 256
                    or redact(destination_id)[1]
                ):
                    raise ValueError(
                        "A local outbox transport needs a stable non-secret destination_id"
                    )
                binding = ["local", destination_id, outcome_transport is not None]
            else:
                binding = ["http", self._send.outbox_binding()]
            self._outbox = _Outbox(outbox, binding)
            with self._condition:
                self._start_worker()

    def workload(self, **policy):
        return TraceWorkload(self, TracePolicy.model_validate(policy))

    def stats(self):
        if self._pid != os.getpid():
            return {**self._counts, "pending": self._pending, "closed": True, "forked": True}
        with self._condition:
            result = {
                **self._counts,
                "pending": self._pending,
                "closed": self._closed,
                "forked": False,
            }
            if self._outbox is not None:
                status = self._outbox_status()
                result.update(
                    pending=status.get("pending"),
                    outbox={
                        **status,
                        "recovered": self._outbox.recovered,
                        "worker_running": self._worker is not None and self._worker.is_alive(),
                    },
                )
            return result

    def _outbox_status(self):
        try:
            return self._outbox.stats()
        except (sqlite3.Error, OSError, ValueError, TypeError):
            self._outbox.available = False
            return self._outbox.stats()

    def _start_worker(self):
        if self._worker is None and not self._stop.is_set():
            self._worker = threading.Thread(target=self._run, name="faraday-traces", daemon=True)
            try:
                self._worker.start()
            except RuntimeError:
                self._worker = None

    def submit_outcome(self, outcome):
        if self._pid != os.getpid():
            return False
        if self._send_outcome is None:
            self._count("dropped")
            return False
        try:
            body = _bounded_copy(outcome.model_dump(mode="json"))
            if redact({k: v for k, v in body.items() if k != "note"})[1]:
                raise ValueError("Unsafe outcome metadata")
            body["note"], redactions = redact(body["note"])
            body["client_redactions"] += redactions
            payload = json.dumps(body, allow_nan=False).encode()
            if len(payload) > MAX_OUTCOME_BYTES:
                raise ValueError("Outcome exceeds bounds")
        except Exception:
            self._count("dropped")
            return False
        return self._enqueue(payload, "outcome")

    def _count(self, name):
        if self._pid != os.getpid():
            return
        with self._condition:
            self._counts[name] += 1

    def submit(self, capture):
        """Snapshot once, sanitize before queuing, and return whether it was accepted."""
        if self._pid != os.getpid():
            return False  # Never acquire a lock inherited from another process.
        try:
            payload = _capture_payload(capture)
        except Exception:
            self._count("dropped")
            return False
        return self._enqueue(payload, "trace")

    def _enqueue(self, payload, kind):
        with self._condition:
            if self._closed:
                self._counts["dropped"] += 1
                return False
            if self._outbox is not None:
                try:
                    if not self._outbox.available:
                        raise OutboxError("Outbox unavailable")
                    result = self._outbox.put(payload, kind)
                    if result == "rejected":
                        self._counts["dropped"] += 1
                        return False
                except (sqlite3.Error, OSError, ValueError, TypeError):
                    self._outbox.available = False
                    self._counts["dropped"] += 1
                    return False
                self._counts["accepted"] += 1
                self._start_worker()
                self._condition.notify_all()
                return True
            try:
                if self._worker is None:
                    self._worker = threading.Thread(
                        target=self._run, name="faraday-traces", daemon=True
                    )
                    try:
                        self._worker.start()
                    except RuntimeError:
                        self._worker = None
                        raise
                self._queue.put_nowait((kind, payload, time.monotonic() + self._age))
            except (queue.Full, RuntimeError):
                self._counts["dropped"] += 1
                return False
            self._pending += 1
            self._counts["accepted"] += 1
            return True

    def _done(self, result):
        with self._condition:
            self._counts[result] += 1
            self._pending -= 1
            self._condition.notify_all()

    def _run(self):
        if self._outbox is not None:
            self._run_outbox()
            return
        while not self._stop.is_set():
            try:
                kind, payload, deadline = self._queue.get(timeout=0.1)
            except queue.Empty:
                continue
            result = "failed"
            for attempt in range(self._attempts):
                if self._stop.is_set() or time.monotonic() >= deadline:
                    result = "dropped"
                    break
                try:
                    (self._send_outcome if kind == "outcome" else self._send)(payload)
                    result = "delivered"
                    break
                except DeliveryError as exc:
                    if not exc.retryable:
                        break
                except BaseException:
                    # No exception messages, prompts or provider responses in diagnostics.
                    break
                self._stop.wait(min(0.1 * 2**attempt, max(0, deadline - time.monotonic())))
            self._done(result)
            self._queue.task_done()
            del payload  # Do not retain the last delivered content while the worker is idle.

    def _run_outbox(self):
        try:
            while not self._stop.is_set():
                with self._condition:
                    if not self._outbox.available:
                        break
                    row = self._outbox.claim()
                    self._condition.notify_all()
                    if row is None:
                        self._condition.wait(0.1)
                        continue
                result, delay = "failed", None
                try:
                    (self._send_outcome if row["kind"] == "outcome" else self._send)(row["payload"])
                    result = "delivered"
                except DeliveryError as exc:
                    # Another process may deliver the parent later. No other 4xx
                    # besides 429 is retried; rejection never renews permission.
                    if exc.retryable or (row["kind"] == "outcome" and exc.status == 404):
                        result, delay = "retry", exc.retry_after
                except BaseException:
                    pass  # No transport exception text in persistent diagnostics.
                with self._condition:
                    self._outbox.finish(row, result, delay)
                    if result != "retry":
                        self._counts[result] += 1
                    self._condition.notify_all()
                del row
        except (sqlite3.Error, OSError, ValueError, TypeError):
            self._outbox.available = False
        finally:
            with self._condition:
                self._outbox_status()  # Snapshot counts for stats after shutdown.
                self._outbox.close()
                self._condition.notify_all()

    def flush(self, timeout_seconds=2):
        if self._pid != os.getpid():
            return False
        if not 0 <= timeout_seconds <= 10:
            raise ValueError("Choose a flush timeout from 0 to 10 seconds")
        deadline = time.monotonic() + timeout_seconds
        with self._condition:
            if self._outbox is not None:
                self._start_worker()
                while True:
                    status = self._outbox_status()
                    if not status.get("storage_available"):
                        return False
                    if not status["pending"]:
                        return True
                    remaining = deadline - time.monotonic()
                    if remaining <= 0 or self._stop.is_set():
                        return False
                    self._condition.wait(min(remaining, 0.1))
            while self._pending:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    return False
                self._condition.wait(remaining)
            return True

    def close(self, timeout_seconds=2):
        if self._pid != os.getpid():
            return False
        if not 0 <= timeout_seconds <= 10:
            raise ValueError("Choose a close timeout from 0 to 10 seconds")
        deadline = time.monotonic() + timeout_seconds
        with self._condition:
            self._closed = True
        drained = self.flush(timeout_seconds)
        self._stop.set()
        if self._outbox is not None:
            with self._condition:
                self._condition.notify_all()
                if self._worker is None:
                    self._outbox_status()
                    self._outbox.close()
            if self._worker is not None and self._worker is not threading.current_thread():
                self._worker.join(max(0, deadline - time.monotonic()))
            # A still-running transport retains exclusive ownership until it exits.
            return drained
        while True:
            try:
                self._queue.get_nowait()
            except queue.Empty:
                break
            self._done("dropped")
            self._queue.task_done()
        return drained

    def __enter__(self):
        return self

    def __exit__(self, *_):
        self.close()


class TraceWorkload:
    def __init__(self, client, policy):
        # Never borrow mutable consent from application configuration.
        self._policy = policy.model_copy(deep=True)
        metadata = self._policy.model_dump(mode="json")
        if redact(metadata)[1]:
            raise ValueError("Remove secrets from workload metadata and permission references")
        self.client = client
        self._active = ContextVar("faraday_workflow", default=None)

    def current_context(self):
        if self.client._pid != os.getpid():
            return None
        active = self.client._active_context.get()
        if active and active[:2] == (self._policy.project, self._policy.evidence_kind):
            return active[2]
        return None

    def propagation_headers(self):
        """Return IDs only. The caller chooses whether and where to forward them."""
        context = self.current_context()
        return context.headers() if context is not None else {}

    def trace(self, *, trace_id=None, request_id=None, parent=_INHERIT):
        if parent is _INHERIT:
            parent = self.current_context()
        return TraceScope(self, trace_id or uuid4(), request_id, parent)

    def observe(self, function=None, *, input=None, output=None, trace_id=None, parent=None):
        """Observe one invocation; content needs both consent and explicit selectors."""
        decorator = observe(self, input=input, output=output, trace_id=trace_id, parent=parent)
        return decorator if function is None else decorator(function)

    def tool(self, *, name, description, arguments, result):
        """Attach a selected tool call to this workload's active observed invocation."""
        return tool(self, name=name, description=description, arguments=arguments, result=result)

    def outcome(
        self,
        *,
        trace_id,
        outcome_id,
        signal,
        value,
        basis,
        evidence_ref,
        note=None,
        observed_at=None,
        supersedes=None,
    ):
        consent = self._policy.consent
        if consent is None or "outcomes" not in consent.fields:
            return False
        try:
            return self.client.submit_outcome(
                TraceOutcome(
                    project=self._policy.project,
                    trace_id=trace_id,
                    outcome_id=outcome_id,
                    signal=signal,
                    value=value,
                    basis=basis,
                    evidence_ref=evidence_ref,
                    note=note,
                    observed_at=datetime.now(UTC) if observed_at is None else observed_at,
                    supersedes=supersedes,
                )
            )
        except Exception:
            self.client._count("dropped")
            return False

    def stream(self, source, *, parent=_INHERIT):
        return _TracedIterator(iter(source), self.trace(parent=parent))

    def astream(self, source, *, parent=_INHERIT):
        return _TracedAsyncIterator(aiter(source), self.trace(parent=parent))


class TraceScope:
    def __init__(self, workload, trace_id, request_id, parent):
        self._workload = workload
        self.trace_id = trace_id
        self.request_id = request_id
        if parent is not None and not isinstance(parent, TraceContext):
            raise ValueError("Use a TraceContext parent, or None to start a new request")
        self.context = (
            TraceContext.model_validate(parent.model_dump()).child()
            if parent is not None
            else TraceContext.new()
        )
        self._pid = os.getpid()
        self._activation = None
        self._content = {}
        self._usage = {}
        self._invalid = False
        self._started = None
        self._finished = False
        self._tool_in_flight = None
        self._lock = threading.Lock()

    def captures(self, field):
        if self._pid != os.getpid() or self._workload.client._pid != os.getpid():
            return False
        consent = self._workload._policy.consent
        return consent is not None and field in consent.fields

    def _record(self, field, value):
        if not self.captures(field):
            return False
        with self._lock:
            if field == "calls" and self._tool_in_flight is not None:
                self._invalidate_locked()
                return False
            return self._record_locked(field, value)

    def _record_locked(self, field, value):
        if self._finished or self._invalid:
            return False
        try:
            copied = _bounded_copy(value)
            if field == "calls":
                calls = self._content.setdefault("calls", [])
                if len(calls) >= 8:
                    raise ValueError("Too many recorded calls")
                calls.append(copied)
            else:
                self._content[field] = copied
            TraceContent.model_validate(self._content)
            if len(json.dumps(self._content, allow_nan=False).encode()) > MAX_BYTES - 8192:
                raise ValueError("Content exceeds bounds")
            return True
        except Exception:
            self._invalidate_locked()
            return False

    def _invalidate_locked(self):
        # Never turn a partial or nonsequential tool path into a training target.
        if not self._invalid and not self._finished:
            self._content.clear()
            self._invalid = True
            self._workload.client._count("suppressed_content")

    def _invalidate(self):
        with self._lock:
            self._invalidate_locked()

    def _select(self, field, selector, *args, **kwargs):
        with self._lock:
            if not self.captures(field) or self._invalid or self._finished or selector is None:
                return False
        try:
            return self._record(field, select(selector, *args, **kwargs))
        except Exception:
            self._invalidate()
            return False

    def _begin_tool(self):
        with self._lock:
            if not self.captures("calls") or self._invalid or self._finished:
                return None
            if self._tool_in_flight is not None:
                self._invalidate_locked()
                return None
            self._tool_in_flight = object()
            return self._tool_in_flight

    def _end_tool(self, token, call):
        with self._lock:
            if token is not self._tool_in_flight:
                return False
            self._tool_in_flight = None
            return self._record_locked("calls", call)

    def input(self, value):
        return self._record("input", value)

    def output(self, value):
        return self._record("output", value)

    def tool(self, *, name, description, arguments, result):
        return self._record(
            "calls", dict(name=name, description=description, arguments=arguments, result=result)
        )

    def usage(self, *, input_tokens=None, output_tokens=None):
        if self._pid != os.getpid():
            return
        with self._lock:
            self._usage = dict(input_tokens=input_tokens, output_tokens=output_tokens)

    def _start(self):
        if self._pid != os.getpid():
            return
        with self._lock:
            if self._started is None:
                self._started = time.monotonic()

    @contextmanager
    def _activate(self, *, tools=True):
        work = self._workload
        if self._pid != os.getpid() or work.client._pid != os.getpid():
            yield
            return
        context_token = work.client._active_context.set(
            (work._policy.project, work._policy.evidence_kind, self.context)
        )
        scope_token = work._active.set(self if tools else None)
        try:
            yield
        finally:
            work._active.reset(scope_token)
            work.client._active_context.reset(context_token)

    def __enter__(self):
        if self._pid != os.getpid():
            return self
        if self._activation is not None or self._finished:
            raise ValueError("Use a new trace scope for each invocation")
        self._start()
        self._activation = self._activate()
        self._activation.__enter__()
        return self

    async def __aenter__(self):
        return self.__enter__()

    def finish(self, outcome="completed"):
        if self._pid != os.getpid():
            return False
        with self._lock:
            if self._finished:
                return False
            if self._tool_in_flight is not None:
                self._invalidate_locked()
            self._finished = True
            try:
                capture = TraceCapture(
                    **self._workload._policy.model_dump(),
                    trace_id=self.trace_id,
                    request_id=self.request_id,
                    context=self.context,
                    outcome=outcome,
                    duration_ms=min(
                        86_400_000,
                        round((time.monotonic() - (self._started or time.monotonic())) * 1000),
                    ),
                    content=self._content or None,
                    **self._usage,
                )
                return self._workload.client.submit(capture)
            except Exception:
                self._workload.client._count("dropped")
                return False
            finally:
                self._content.clear()

    def __exit__(self, kind, exc, _):
        if self._pid != os.getpid():
            return
        try:
            self.finish(
                "completed"
                if kind is None
                else "error"
                if isinstance(exc, Exception)
                else "interrupted"
            )
        finally:
            activation, self._activation = self._activation, None
            if activation is not None:
                activation.__exit__(None, None, None)

    async def __aexit__(self, *args):
        self.__exit__(*args)


class _TracedIterator:
    def __init__(self, source, scope):
        self._source, self._scope = source, scope

    def __iter__(self):
        return self

    def _step(self, method, *args):
        self._scope._start()
        with self._scope._activate(tools=False):
            try:
                return getattr(self._source, method)(*args)
            except StopIteration:
                self._scope.finish()
                raise
            except BaseException as exc:
                self._scope.__exit__(type(exc), exc, None)
                raise

    def __next__(self):
        return self._step("__next__")

    def send(self, value):
        return self._step("send", value)

    def throw(self, *args):
        return self._step("throw", *args)

    def close(self):
        try:
            close = getattr(self._source, "close", None)
            if close:
                with self._scope._activate(tools=False):
                    return close()
        finally:
            if self._scope._started is not None:
                self._scope.finish("interrupted")


class _TracedAsyncIterator:
    def __init__(self, source, scope):
        self._source, self._scope = source, scope

    def __aiter__(self):
        return self

    async def _step(self, method, *args):
        self._scope._start()
        with self._scope._activate(tools=False):
            try:
                return await getattr(self._source, method)(*args)
            except StopAsyncIteration:
                self._scope.finish()
                raise
            except BaseException as exc:
                self._scope.__exit__(type(exc), exc, None)
                raise

    async def __anext__(self):
        return await self._step("__anext__")

    async def asend(self, value):
        return await self._step("asend", value)

    async def athrow(self, *args):
        return await self._step("athrow", *args)

    async def aclose(self):
        try:
            close = getattr(self._source, "aclose", None)
            if close:
                with self._scope._activate(tools=False):
                    return await close()
        finally:
            if self._scope._started is not None:
                self._scope.finish("interrupted")
