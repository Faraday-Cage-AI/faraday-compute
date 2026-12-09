import json
import socket
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from uuid import uuid4

import httpx
import pytest
import uvicorn
from fastapi.testclient import TestClient
from test_inference import config, request
from test_inference_credentials import policy

from faraday_compute.api import create_app
from faraday_compute.inference import InferenceService
from faraday_compute.inference_budget import InferenceBudget
from faraday_compute.inference_models import InferenceError


def event(delta=None, finish=None, **extra):
    return {
        "id": "provider-id",
        "model": "fixture-model",
        "object": "chat.completion.chunk",
        "choices": [{"index": 0, "delta": delta or {}, "finish_reason": finish}],
        **extra,
    }


def wire_event(value):
    return (
        "data: "
        + (value if isinstance(value, str) else json.dumps(value, ensure_ascii=False))
        + "\n\n"
    ).encode()


@pytest.fixture
def streaming(settings, monkeypatch):
    monkeypatch.setenv("INFERENCE_TEST_KEY", "synthetic-secret-canary")
    state = {
        "calls": [],
        "status": 200,
        "content_type": "text/event-stream",
        "delay": 0,
        "fragment": 4096,
        "release": threading.Event(),
        "entered": threading.Event(),
    }
    state["release"].set()
    frames = [
        event({"role": "assistant"}),
        event({"content": "<script>not-code</script>"}),
        event({"content": " café ✅"}),
        event(finish="stop"),
        {"choices": [], "usage": {"prompt_tokens": 10, "completion_tokens": 5}},
        "[DONE]",
    ]
    state["chunks"] = [wire_event(item) for item in frames]

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *_):
            pass

        def do_POST(self):
            state["calls"].append(
                (
                    self.path,
                    json.loads(self.rfile.read(int(self.headers["Content-Length"]))),
                    dict(self.headers),
                )
            )
            self.send_response(state["status"])
            self.send_header("Content-Type", state["content_type"])
            if state["status"] == 302:
                self.send_header("Location", state["url"] + "/do-not-follow")
            self.end_headers()
            try:
                for index, chunk in enumerate(state["chunks"]):
                    if index == 2:
                        state["entered"].set()
                        state["release"].wait(4)
                    for start in range(0, len(chunk), state["fragment"]):
                        self.wfile.write(chunk[start : start + state["fragment"]])
                        self.wfile.flush()
                    time.sleep(state["delay"])
            except (BrokenPipeError, ConnectionResetError):
                pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    state["url"] = f"http://127.0.0.1:{server.server_port}/v1"
    service = InferenceService(settings)
    service.budgets.create(
        InferenceBudget(
            name="fixture-budget",
            project="fixture",
            max_usd="1",
            reserve_per_request_usd="0.01",
            max_concurrency=8,
            approval_ref="Synthetic only",
        )
    )
    service.register(
        config(
            state,
            limits={
                "max_requests": 20,
                "max_output_tokens": 64,
                "timeout_seconds": 2,
                "max_concurrency": 4,
            },
        )
    )
    try:
        yield service, state
    finally:
        state["release"].set()
        service.close()
        server.shutdown()
        server.server_close()
        thread.join(2)


def collect(session):
    items = []
    while True:
        item = session.queue.get(timeout=4)
        items.append(item)
        if item == "[DONE]" or isinstance(item, dict) and "error" in item:
            assert session.finished.wait(3)
            return items


def test_text_arrives_before_provider_finishes_with_one_durable_hold(streaming):
    service, wire = streaming
    wire["release"].clear()
    wire["fragment"] = 1
    session = service.streams.start(request(stream=True, stream_options={"include_usage": True}))
    assert session.queue.get(timeout=2)["choices"][0]["delta"]["role"] == "assistant"
    # Provider's empty role event is not forwarded; the next event is actual text.
    first = session.queue.get(timeout=2)
    assert first["choices"][0]["delta"]["content"] == "<script>not-code</script>"
    assert not session.finished.is_set() and service.request(session.id)["status"] == "pending"
    assert service.recovery.preview(session.id)["runner_state"] == "active"
    assert service.endpoint("test-model")["requests_used"] == 1
    wire["release"].set()
    items = collect(session)
    record = service.request(session.id)
    assert record["status"] == "completed" and record["streaming"]
    assert record["time_to_first_token_ms"] < record["elapsed_ms"]
    assert record["usage"]["total_tokens"] == 15
    assert record["estimated_token_cost_usd"] == 0.00002
    assert record["budget"]["held_usd"] == "0.010000"
    assert any(
        i.get("usage", {}).get("completion_tokens") == 5
        for i in items
        if isinstance(i, dict) and i.get("usage")
    )
    assert len(wire["calls"]) == 1 and wire["calls"][0][1]["stream"] is True
    assert wire["calls"][0][1]["stream_options"] == {"include_usage": True}
    assert not service.streams.active
    with service.store.connection() as db:
        saved = "\n".join(db.iterdump())
    assert "not-code" not in saved and "private-prompt-canary" not in saved
    with pytest.raises(InferenceError, match="already used"):
        service.streams.start(request(stream=True), session.id)
    assert len(wire["calls"]) == 1


@pytest.mark.parametrize(
    "broken",
    [
        "truncated",
        "no_finish",
        "bad_json",
        "tool",
        "bad_usage",
        "bad_index",
        "repeated_finish",
        "big_line",
        "wrong_content_type",
        "redirect",
        "provider_error",
    ],
)
def test_bad_streams_keep_holds_and_never_retry(streaming, broken):
    service, wire = streaming
    if broken == "truncated":
        wire["chunks"] = wire["chunks"][:2]
    if broken == "no_finish":
        wire["chunks"] = [wire_event("[DONE]")]
    if broken == "bad_json":
        wire["chunks"] = [b"data: invalid-secret-canary\n\n"]
    if broken == "tool":
        wire["chunks"] = [wire_event(event({"tool_calls": [{"id": "bad"}]}))]
    if broken == "bad_usage":
        wire["chunks"][4] = wire_event(
            {"choices": [], "usage": {"prompt_tokens": True, "completion_tokens": 5}}
        )
    if broken == "bad_index":
        frame = event({"content": "invalid-secret-canary"})
        frame["choices"][0]["index"] = False
        wire["chunks"] = [wire_event(frame)]
    if broken == "repeated_finish":
        wire["chunks"].insert(4, wire_event(event(finish="stop")))
    if broken == "big_line":
        wire["chunks"] = [b"data: " + b"x" * 262145 + b"\n\n"]
    if broken == "wrong_content_type":
        wire["content_type"] = "application/json"
    if broken == "redirect":
        wire["status"] = 302
    if broken == "provider_error":
        wire["chunks"] = [wire_event({"error": {"message": "invalid-secret-canary"}})]
    session = service.streams.start(request(stream=True))
    items = collect(session)
    assert "error" in items[-1] and "invalid-secret-canary" not in json.dumps(items)
    saved = service.request(session.id)
    assert saved["status"] == "failed" and saved["usage"] is None
    assert saved["budget"]["held_usd"] == "0.010000" and len(wire["calls"]) == 1
    assert not service.streams.active


def test_missing_usage_stays_unknown_and_crlf_comments_are_supported(streaming):
    service, wire = streaming
    wire["chunks"] = [b"\xef\xbb\xbf: heartbeat\r\n\r\n"] + [
        c.replace(b"\n", b"\r\n") for c in wire["chunks"] if b'"usage"' not in c
    ]
    session = service.streams.start(request(stream=True))
    collect(session)
    result = service.request(session.id)
    assert result["status"] == "completed" and result["usage"] is None
    assert result["estimated_token_cost_usd"] is None


def test_failure_to_start_a_runner_leaves_no_active_lock_or_provider_call(streaming, monkeypatch):
    service, wire = streaming
    original = threading.Thread.start

    def fail_runner(thread):
        if thread.name == "faraday-inference-stream":
            raise RuntimeError("Synthetic thread startup failure")
        return original(thread)

    monkeypatch.setattr(threading.Thread, "start", fail_runner)
    identifier = str(uuid4())
    with pytest.raises(RuntimeError, match="Synthetic thread startup failure"):
        service.streams.start(request(stream=True), identifier)
    saved = service.request(identifier)
    assert saved["status"] == "failed" and saved["failure_code"] == "stream_start_failed"
    assert saved["budget"]["held_usd"] == "0.010000"
    assert service.endpoint("test-model")["pending"] == 0
    with service.recovery.guard(identifier):
        assert service.recovery.preview(identifier)["runner_state"] == "not_pending"
    assert not service.streams.active and not wire["calls"]


def test_shutdown_interrupts_an_active_stream_and_rejects_new_admission(streaming):
    service, wire = streaming
    wire["release"].clear()
    session = service.streams.start(request(stream=True))
    assert wire["entered"].wait(2)
    service.streams.close()
    assert session.finished.wait(1)
    saved = service.request(session.id)
    assert saved["status"] == "interrupted" and saved["failure_code"] == "server_shutdown"
    assert saved["budget"]["held_usd"] == "0.010000"
    assert service.endpoint("test-model")["pending"] == 0
    with pytest.raises(InferenceError, match="shutting down"):
        service.streams.start(request(stream=True))
    assert len(wire["calls"]) == 1 and not service.streams.active


@pytest.mark.parametrize("slow_reader", [False, True])
def test_total_deadline_and_backpressure_are_bounded(streaming, slow_reader):
    service, wire = streaming
    if slow_reader:
        wire["chunks"] = [wire_event(event({"content": "x"}))] * 200 + [
            wire_event(event(finish="stop")),
            wire_event("[DONE]"),
        ]
    else:
        wire["delay"] = 0.6
    session = service.streams.start(request(stream=True))
    assert session.finished.wait(3.5)
    assert session.queue.qsize() <= 32
    record = service.request(session.id)
    assert record["status"] == "interrupted" and record["failure_code"] == "stream_timeout"
    assert record["budget"]["held_usd"] == "0.010000"
    assert len(wire["calls"]) == 1 and not service.streams.active


def test_application_stream_obeys_scope_output_and_concurrency_limits(streaming, settings):
    service, wire = streaming
    with TestClient(
        create_app(settings), headers={"Authorization": "Bearer " + settings.token}
    ) as client:
        grant = client.post(
            "/v1/inference/credentials", json=policy(service, max_requests=1, max_output_tokens=8)
        ).json()
        headers = {"Authorization": "Bearer " + grant["token"]}
        identifier = str(uuid4())
        response = client.post(
            "/v1/chat/completions",
            headers={**headers, "Idempotency-Key": identifier},
            json=request(stream=True, stream_options={"include_usage": True}).model_dump(
                mode="json"
            ),
        )
        assert response.status_code == 200 and response.headers["X-Accel-Buffering"] == "no"
        assert response.headers["Cache-Control"] == "no-store, no-transform"
        data = [
            json.loads(line[6:])
            for line in response.text.splitlines()
            if line.startswith("data: {")
        ]
        receipt = next(item["faraday"] for item in data if "faraday" in item)
        assert receipt["id"] == identifier and receipt["streaming"] and "budget" not in receipt
        assert "budget_snapshot" not in receipt and "application_credential_id" not in receipt
        assert wire["calls"][0][1]["max_tokens"] == 8
        assert (
            client.post(
                "/v1/chat/completions",
                headers=headers,
                json=request(stream=True).model_dump(mode="json"),
            ).status_code
            == 429
        )
        assert len(wire["calls"]) == 1


def test_disconnect_closes_the_live_http_stream_and_releases_only_concurrency(streaming, settings):
    service, wire = streaming
    wire["release"].clear()
    sock = socket.socket()
    sock.bind(("127.0.0.1", 0))
    port = sock.getsockname()[1]
    server = uvicorn.Server(
        uvicorn.Config(create_app(settings), log_level="error", access_log=False)
    )
    thread = threading.Thread(target=lambda: server.run(sockets=[sock]), daemon=True)
    thread.start()
    try:
        deadline = time.monotonic() + 4
        while not server.started and time.monotonic() < deadline:
            time.sleep(0.01)
        assert server.started
        identifier = str(uuid4())
        with httpx.Client(
            base_url=f"http://127.0.0.1:{port}",
            headers={"Authorization": "Bearer " + settings.token},
            trust_env=False,
            timeout=4,
        ) as client:
            with client.stream(
                "POST",
                "/v1/chat/completions",
                headers={"Idempotency-Key": identifier},
                json=request(stream=True).model_dump(mode="json"),
            ) as response:
                assert response.status_code == 200
                for line in response.iter_lines():
                    if "not-code" in line:
                        break
            deadline = time.monotonic() + 2
            while (
                service.request(identifier)["status"] == "pending" and time.monotonic() < deadline
            ):
                time.sleep(0.02)
            record = service.request(identifier)
            assert (
                record["status"] == "interrupted"
                and record["failure_code"] == "client_disconnected"
            )
            assert record["budget"]["held_usd"] == "0.010000"
            assert service.endpoint("test-model")["pending"] == 0 and len(wire["calls"]) == 1
    finally:
        wire["release"].set()
        server.should_exit = True
        thread.join(4)
        sock.close()
