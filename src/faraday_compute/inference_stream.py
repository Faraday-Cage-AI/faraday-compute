"""One admitted request, bounded streaming buffers, and explicit interruption accounting."""

import asyncio
import json
import queue
import threading
import time
import uuid
from contextlib import ExitStack

from fastapi.responses import StreamingResponse

from .aws_inference import AwsFailure
from .completion_stream import StreamControl, StreamInterrupted, provider_stream
from .inference_models import InferenceError
from .inference_recovery import RunnerActive
from .portability import Completion


def encode_event(value):
    return "data: " + (value if isinstance(value, str) else json.dumps(value)) + "\n\n"


class InferenceStreams:
    def __init__(self, service):
        self.service = service
        self.active = set()
        self.lock = threading.Lock()
        self.closed = False

    def start(
        self, request, request_id=None, *, parent=None, application=None, expected_alias_digest=None
    ):
        identifier = str(uuid.UUID(request_id)) if request_id else str(uuid.uuid4())
        if not request.stream:
            raise InferenceError(422, "Set stream=true for a streaming request", identifier)
        request, alias = self.service.route_request(request, expected_alias_digest)
        if application:
            request = self.service.credentials.prepare(application, request)
        with self.lock:
            if self.closed:
                raise InferenceError(503, "The inference host is shutting down", identifier)
            if len(self.active) >= 8:
                raise InferenceError(
                    429, "The host already has eight streams in flight", identifier
                )
            stack = ExitStack()
            session = None
            reserved = False
            try:
                stack.enter_context(self.service.recovery.guard(identifier))
                endpoint, complete, _ = self.service._prepare(
                    request, identifier, application, alias
                )
                reserved = True
                session = InferenceStream(
                    self, request, identifier, endpoint, complete, stack, parent, application
                )
                self.active.add(session)
                session.thread.start()
                return session
            except RunnerActive:
                stack.close()
                raise InferenceError(
                    409, "This request still has an active runner", identifier
                ) from None
            except BaseException:
                try:
                    if session is not None:
                        self.active.discard(session)
                        session.control.close()
                    if reserved:
                        self.service._settle(
                            identifier,
                            status="failed",
                            failure_code="stream_start_failed",
                            streaming=True,
                            provider_outcome_verified=False,
                        )
                finally:
                    stack.close()
                raise

    def close(self):
        with self.lock:
            self.closed = True
            sessions = list(self.active)
        for session in sessions:
            session.cancel("server_shutdown")
        deadline = time.monotonic() + 2
        for session in sessions:
            session.thread.join(timeout=max(0, deadline - time.monotonic()))


class InferenceStream:
    def __init__(
        self, manager, request, identifier, endpoint, complete, stack, parent, application
    ):
        self.manager, self.service = manager, manager.service
        self.request, self.id, self.endpoint = request, identifier, endpoint
        self.complete, self.stack, self.parent = complete, stack, parent
        self.application = application
        self.queue = queue.Queue(maxsize=32)
        self.finished = threading.Event()
        self.control = StreamControl(endpoint.limits.timeout_seconds + (65 if endpoint.aws else 0))
        self.thread = threading.Thread(
            target=self.run, name="faraday-inference-stream", daemon=True
        )
        self.created = int(time.time())
        self.model = self.service.request(identifier).get("model", endpoint.name)
        self.first_token_ms = None

    def cancel(self, reason="client_disconnected"):
        if not self.finished.is_set():
            self.control.stop(reason)

    def chunk(self, delta=None, finish=None, **extra):
        return {
            "id": self.id,
            "object": "chat.completion.chunk",
            "created": self.created,
            "model": self.model,
            "choices": [{"index": 0, "delta": delta or {}, "finish_reason": finish}],
            **extra,
        }

    def offer(self, item):
        while True:
            self.control.check()
            try:
                self.queue.put(item, timeout=0.1)
                return
            except queue.Full:
                pass

    def error(self, code):
        value = {
            "error": {
                "type": "inference_stream_error",
                "code": code,
                "message": "The stream did not finish. Keep this request ID "
                "and inspect its outcome. "
                "Provider work or charges may remain; no automatic retry was made.",
            },
            "request_id": self.id,
        }
        # A slow reader must receive the failure instead of hanging behind a full queue.
        while True:
            try:
                self.queue.put_nowait(value)
                return
            except queue.Full:
                try:
                    self.queue.get_nowait()
                except queue.Empty:
                    pass

    def run(self):
        started, settled = time.perf_counter(), False
        try:
            with self.service.traces.capture(
                self.endpoint, self.request, self.id, parent=self.parent
            ) as trace:
                self.offer(self.chunk({"role": "assistant", "content": ""}))
                include_usage = bool(
                    self.request.stream_options and self.request.stream_options.include_usage
                )
                for item in provider_stream(
                    self.complete,
                    self.endpoint,
                    [m.wire() for m in self.request.messages],
                    self.control,
                    include_usage=include_usage,
                ):
                    self.control.check()
                    if isinstance(item, str):
                        if self.first_token_ms is None:
                            self.first_token_ms = round((time.perf_counter() - started) * 1000, 3)
                        self.offer(self.chunk({"content": item}))
                    elif isinstance(item, Completion):
                        result = self.service._finish(
                            self.endpoint,
                            self.id,
                            item,
                            trace,
                            started,
                            streaming=True,
                            time_to_first_token_ms=self.first_token_ms,
                        )
                        settled = True
                        receipt = result["faraday"]
                        if self.application:
                            receipt = self.service.credentials.receipt(receipt)
                if not settled:
                    raise ValueError("Stream lacks a completed response")
            # A downstream disconnect cannot turn a validated provider completion
            # into a failed model trace after it has been accounted for.
            self.offer(self.chunk(finish=item.finish_reason, faraday=receipt))
            if include_usage:
                usage = self.chunk(usage=result["usage"])
                usage["choices"] = []
                self.offer(usage)
            self.offer("[DONE]")
        except Exception as exc:
            code = self.control.reason or (
                "aws_" + exc.code if isinstance(exc, AwsFailure) else "stream_invalid_response"
            )
            if not settled:
                try:
                    self.service._settle(
                        self.id,
                        status="interrupted"
                        if self.control.stopped.is_set() or isinstance(exc, StreamInterrupted)
                        else "failed",
                        failure_code=code,
                        error=type(exc).__name__,
                        streaming=True,
                        provider_outcome_verified=False,
                        time_to_first_token_ms=self.first_token_ms,
                        elapsed_ms=round((time.perf_counter() - started) * 1000, 3),
                    )
                except Exception:
                    code = "stream_accounting_unavailable"
            self.error(code)
        finally:
            self.control.close()
            self.stack.close()
            with self.manager.lock:
                self.manager.active.discard(self)
            self.finished.set()

    async def events(self):
        last = time.monotonic()
        while True:
            try:
                item = await asyncio.to_thread(self.queue.get, True, 0.25)
            except queue.Empty:
                if self.finished.is_set():
                    return
                if time.monotonic() - last >= 10:
                    yield ": waiting\n\n"
                    last = time.monotonic()
                continue
            yield encode_event(item)
            last = time.monotonic()
            if item == "[DONE]" or isinstance(item, dict) and "error" in item:
                return


class InferenceStreamResponse(StreamingResponse):
    def __init__(self, session):
        self.session = session
        super().__init__(
            session.events(),
            media_type="text/event-stream",
            headers={
                "Cache-Control": "no-store, no-transform",
                "X-Accel-Buffering": "no",
                "X-Faraday-Request-ID": session.id,
            },
        )

    async def __call__(self, scope, receive, send):
        try:
            await super().__call__(scope, receive, send)
        finally:
            self.session.cancel()
