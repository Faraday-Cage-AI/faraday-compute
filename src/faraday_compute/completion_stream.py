"""Bounded OpenAI text events over one HTTP connection, without redirects or retries."""

import http.client
import json
import socket
import ssl
import threading
import time
from urllib.parse import urlsplit

from .completion_text import CompletionText
from .portability import Completion, _identifier, _token_detail

MAX_STREAM_BYTES = 8 * 1024 * 1024
MAX_EVENT_BYTES = 256 * 1024
MAX_TEXT_CHARS = 128000


class StreamInterrupted(ValueError):
    def __init__(self, reason):
        self.reason = reason
        super().__init__("The stream was interrupted")


class StreamControl:
    def __init__(self, seconds):
        self.deadline = time.monotonic() + seconds
        self.stopped = threading.Event()
        self.lock = threading.Lock()
        self.connection = None
        self.socket = None
        self.reason = None
        self.timer = threading.Timer(seconds, self.stop, args=("stream_timeout",))
        self.timer.daemon = True
        self.timer.start()

    def stop(self, reason="client_disconnected"):
        with self.lock:
            if not self.stopped.is_set():
                self.reason = reason
                self.stopped.set()
            sock = self.socket
        if sock is not None:
            try:
                sock.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass

    def check(self):
        if time.monotonic() >= self.deadline:
            self.stop("stream_timeout")
        if self.stopped.is_set():
            raise StreamInterrupted(self.reason)

    def attach(self, connection):
        with self.lock:
            self.connection = connection
        self.check()

    def close(self):
        self.timer.cancel()
        with self.lock:
            connection, self.connection = self.connection, None
            self.socket = None
        if connection is not None:
            connection.close()


def event_data(response, control):
    """Read UTF-8 SSE, including CR/LF framing, comments and multi-line data."""
    line, data = bytearray(), []
    total = event_size = events = 0
    skip_lf, first = False, True
    while True:
        control.check()
        chunk = response.read1(4096)
        control.check()
        if not chunk:
            # An incomplete event is not a terminal completion.
            raise ValueError("Stream ended before its terminal event")
        total += len(chunk)
        if total > MAX_STREAM_BYTES:
            raise ValueError("Stream exceeds its byte limit")
        for char in chunk:
            if skip_lf and char == 10:
                skip_lf = False
                continue
            skip_lf = False
            if char not in (10, 13):
                line.append(char)
                if len(line) > MAX_EVENT_BYTES:
                    raise ValueError("Stream event exceeds its limit")
                continue
            skip_lf = char == 13
            text = line.decode("utf-8")
            line.clear()
            if first:
                text, first = text.removeprefix("\ufeff"), False
            if not text:
                if data:
                    events += 1
                    if events > 65536:
                        raise ValueError("Stream has too many events")
                    yield "\n".join(data)
                data, event_size = [], 0
            elif text.startswith("data:"):
                value = text[5:].removeprefix(" ")
                event_size += len(value.encode("utf-8")) + 1
                if event_size > MAX_EVENT_BYTES:
                    raise ValueError("Stream event exceeds its limit")
                data.append(value)


def completions(response, control, target=None):
    """Expose only validated text; require both a finish reason and [DONE]."""
    parts, chars, finish, usage = [], 0, None, None
    text_filter = CompletionText(target)
    request_id = _identifier(response.headers.get("x-request-id")) or _identifier(
        response.headers.get("x-amzn-requestid")
    )
    model = None
    for raw in event_data(response, control):
        control.check()
        if raw == "[DONE]":
            if finish is None:
                raise ValueError("Stream has no finish reason")
            tail = text_filter.finish()
            if tail:
                parts.append(tail)
                for start in range(0, len(tail), 4096):
                    yield tail[start : start + 4096]
            tokens = usage or {}
            yield Completion(
                text="".join(parts),
                prompt_tokens=tokens.get("prompt_tokens", 0),
                completion_tokens=tokens.get("completion_tokens", 0),
                usage_reported=usage is not None,
                request_id=request_id,
                response_model=model,
                cached_prompt_tokens=_token_detail(
                    tokens, "prompt_tokens_details", "cached_tokens", "prompt_tokens"
                ),
                reasoning_tokens=_token_detail(
                    tokens, "completion_tokens_details", "reasoning_tokens", "completion_tokens"
                ),
                finish_reason=finish,
            )
            return
        value = json.loads(raw)
        if not isinstance(value, dict) or value.get("error"):
            raise ValueError("Invalid stream event")
        if value.get("object") not in (None, "chat.completion.chunk"):
            raise ValueError("Unexpected stream object")
        model = model or _identifier(value.get("model"))
        request_id = request_id or _identifier(value.get("id"))
        current_usage = value.get("usage")
        if current_usage is not None:
            if usage is not None or not isinstance(current_usage, dict):
                raise ValueError("Invalid or repeated stream usage")
            if any(
                type(current_usage.get(key)) is not int or not 0 <= current_usage[key] <= 10**12
                for key in ("prompt_tokens", "completion_tokens")
            ):
                raise ValueError("Invalid stream usage")
            usage = current_usage
        choices = value.get("choices")
        if not isinstance(choices, list) or len(choices) > 1:
            raise ValueError("Expected one stream choice")
        if not choices:
            if finish is None or usage is None:
                raise ValueError("Unexpected empty stream choice")
            continue
        choice = choices[0]
        if (
            not isinstance(choice, dict)
            or type(choice.get("index")) is not int
            or choice["index"] != 0
            or finish is not None
        ):
            raise ValueError("Invalid or repeated stream choice")
        delta = choice.get("delta")
        if not isinstance(delta, dict) or delta.get("role") not in (None, "assistant"):
            raise ValueError("Expected an assistant delta")
        if delta.get("tool_calls") or delta.get("function_call"):
            raise ValueError("Tool calls require non-streaming inference")
        text = delta.get("content")
        if text is not None:
            if not isinstance(text, str):
                raise ValueError("Expected text in stream delta")
            chars += len(text)
            if chars > MAX_TEXT_CHARS:
                raise ValueError("Stream text exceeds its limit")
            text = text_filter.feed(text)
            parts.append(text)
            # Limit queue item size independently of provider framing.
            for start in range(0, len(text), 4096):
                yield text[start : start + 4096]
        reason = choice.get("finish_reason")
        if reason is not None:
            if reason not in {"stop", "length", "content_filter"}:
                raise ValueError("Unexpected stream finish reason")
            finish = reason


def provider_stream(complete, target, messages, control, *, include_usage=False):
    body = {**complete.payload(target, messages), "stream": True}
    if include_usage:
        body["stream_options"] = {"include_usage": True}
    data = json.dumps(body).encode()
    control.check()
    headers = complete.request_headers(target, data)
    control.check()
    destination = urlsplit(target.base_url + "/chat/completions")
    timeout = min(complete.spec.timeout_seconds, max(0.01, control.deadline - time.monotonic()))
    if getattr(complete, "address", None):
        # Same account, model and reviewed private-route checks as non-streaming.
        from .aws_inference import PinnedHTTPSConnection

        connection = PinnedHTTPSConnection(
            destination.hostname,
            address=complete.address,
            timeout=timeout,
            context=ssl.create_default_context(),
        )
    elif destination.scheme == "https":
        connection = http.client.HTTPSConnection(
            destination.hostname,
            destination.port or 443,
            timeout=timeout,
            context=ssl.create_default_context(),
        )
    else:
        connection = http.client.HTTPConnection(
            destination.hostname, destination.port or 80, timeout=timeout
        )
    control.attach(connection)
    try:
        # Explicit connect lets cancellation stop before transmitting the signed body.
        connection.connect()
        with control.lock:
            control.socket = connection.sock
        control.check()
        connection.request(
            "POST",
            destination.path,
            body=data,
            headers={
                **headers,
                "Accept": "text/event-stream",
                "Accept-Encoding": "identity",
            },
        )
        response = connection.getresponse()
        control.check()
        if response.status != 200:
            raise ValueError("Provider rejected the stream")
        if response.headers.get_content_type() != "text/event-stream":
            raise ValueError("Provider did not return an event stream")
        if response.headers.get("Content-Encoding", "identity").lower() != "identity":
            raise ValueError("Compressed event streams are unsupported")
        try:
            yield from completions(response, control, target)
        finally:
            response.close()
    finally:
        connection.close()
