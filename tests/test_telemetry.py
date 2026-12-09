import asyncio
import json
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from uuid import uuid4

import pytest

from faraday_compute.store import Conflict
from faraday_compute.telemetry import DeliveryError, HTTPTraceTransport, TraceClient
from faraday_compute.trace_models import TraceCapture, TraceReview
from faraday_compute.traces import TraceService


def policy(content=False):
    value = dict(
        project="synthetic",
        workflow="order-check",
        evidence_kind="synthetic",
        source_kind="code",
        source_ref="synthetic:order-service",
        code_revision="test-revision",
    )
    if content:
        value["consent"] = dict(
            fields=["input", "output", "calls"],
            retention_days=1,
            redaction_ref="Synthetic fixture",
            policy=dict(
                tenant="demo",
                project="synthetic",
                principals=["operator"],
                approved_by="fixture-owner",
                rights_ref="Synthetic fixture",
                allowed_uses=["training", "evaluation"],
            ),
        )
    return value


@pytest.fixture
def delivered():
    items = []
    with TraceClient(transport=lambda payload: items.append(json.loads(payload))) as client:
        yield client, items


def test_default_does_not_inspect_arguments_or_return_values(delivered):
    client, items = delivered
    work = client.workload(**policy())

    class PrivateObject:
        def __str__(self):
            raise AssertionError("Request objects must not be inspected")

    value = PrivateObject()

    @work.observe()
    def identity(arg):
        return arg

    assert identity(value) is value
    with work.trace() as trace:
        assert not trace.input(value)
        assert not trace.output(value)
        assert not trace.tool(name="tool", description="test", arguments=value, result=value)
    assert client.flush()
    assert len(items) == 2
    assert all(item["content"] is None and item["outcome"] == "completed" for item in items)
    assert items[0]["code_revision"] == "test-revision"


def test_sync_async_error_identity_and_cancellation_are_preserved(delivered):
    client, items = delivered
    work = client.workload(**policy())
    error = ValueError("private exception canary")

    @work.observe
    def broken():
        raise error

    with pytest.raises(ValueError) as caught:
        broken()
    assert caught.value is error

    @work.observe()
    async def asynchronous(cancel=False):
        if cancel:
            raise asyncio.CancelledError()
        return "private result canary"

    assert asyncio.run(asynchronous()) == "private result canary"
    with pytest.raises(asyncio.CancelledError):
        asyncio.run(asynchronous(True))
    assert client.flush()
    assert [i["outcome"] for i in items] == ["error", "completed", "interrupted"]
    assert "private" not in json.dumps(items)


def test_stream_send_throw_return_and_early_close(delivered):
    client, items = delivered
    work = client.workload(**policy())
    closed = []

    def source():
        try:
            value = yield "first"
            assert value == "sent"
            try:
                yield "second"
            except ValueError:
                yield "recovered"
            return 42
        finally:
            closed.append(True)

    stream = work.stream(source())
    assert next(stream) == "first"
    assert stream.send("sent") == "second"
    assert stream.throw(ValueError("private")) == "recovered"
    with pytest.raises(StopIteration) as stopped:
        next(stream)
    assert stopped.value.value == 42
    stream.close()
    interrupted = work.stream(source())
    assert next(interrupted) == "first"
    interrupted.close()
    assert client.flush()
    assert closed == [True, True]
    assert [i["outcome"] for i in items] == ["completed", "interrupted"]
    assert all(i["content"] is None for i in items)


def test_async_stream_send_throw_and_cancel(delivered):
    client, items = delivered
    work = client.workload(**policy())
    closed = []

    async def source():
        try:
            value = yield "first"
            assert value == "sent"
            try:
                yield "second"
            except ValueError:
                yield "recovered"
        finally:
            closed.append(True)

    async def run():
        stream = work.astream(source())
        assert await anext(stream) == "first"
        assert await stream.asend("sent") == "second"
        assert await stream.athrow(ValueError("private")) == "recovered"
        with pytest.raises(StopAsyncIteration):
            await anext(stream)
        await stream.aclose()
        early = work.astream(source())
        assert await anext(early) == "first"
        await early.aclose()
        async with work.trace():
            pass

    asyncio.run(run())
    assert client.flush()
    assert closed == [True, True]
    assert [i["outcome"] for i in items] == ["completed", "interrupted", "completed"]


def test_cancelled_stream_keeps_cancellation_and_records_interrupted(delivered):
    client, items = delivered
    work = client.workload(**policy())

    async def run():
        entered = asyncio.Event()

        async def source():
            entered.set()
            await asyncio.Event().wait()
            yield "unreachable"

        stream = work.astream(source())
        task = asyncio.create_task(anext(stream))
        await entered.wait()
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        await stream.aclose()

    asyncio.run(run())
    assert client.flush()
    assert len(items) == 1 and items[0]["outcome"] == "interrupted"


def test_client_redaction_survives_server_and_blocks_review(settings, capsys):
    service = TraceService(settings)
    payloads = []

    def send(payload):
        payloads.append(payload)
        service.record(TraceCapture.model_validate_json(payload))

    with TraceClient(transport=send) as client:
        work = client.workload(**policy(content=True))
        with work.trace() as trace:
            trace.input("Can order 1 ship?")
            trace.output("Bearer private-secret-canary")
            trace.tool(
                name="erp.order",
                description="Order state",
                arguments={"id": 1},
                result={"password": "another-secret-canary", "hold": True},
            )
        assert client.flush()
    assert b"private-secret-canary" not in payloads[0]
    assert b"another-secret-canary" not in payloads[0]
    record = service.list()["items"][0]
    assert record["body"]["client_redactions"] == 2
    assert record["redactions"] >= 2  # Server may also match the retained sensitive key.
    with pytest.raises(Conflict, match="sanitized"):
        service.review(
            record["id"],
            TraceReview(
                digest=record["digest"],
                decision="approve",
                expected="No",
                group="order-1",
                review_ref="Synthetic review",
            ),
        )
    assert "secret-canary" not in capsys.readouterr().out


def test_selected_fields_and_copies_are_immutable(delivered):
    client, items = delivered
    config = policy(content=True)
    config["consent"]["fields"] = ["input", "calls"]
    work = client.workload(**config)
    config["consent"]["fields"].append("output")
    result = {"hold": True}
    identifier = uuid4()
    with work.trace(trace_id=identifier, request_id=identifier) as trace:
        assert trace.input("Can it ship?")
        assert not trace.output("private-answer-canary")
        assert trace.tool(name="erp.order", description="Order state", arguments={}, result=result)
        result["hold"] = False
    assert not trace.finish()
    assert client.flush()
    assert len(items) == 1
    assert items[0]["trace_id"] == items[0]["request_id"] == str(identifier)
    assert items[0]["content"]["calls"][0]["result"] == {"hold": True}
    assert items[0]["content"]["output"] is None
    assert "private-answer-canary" not in json.dumps(items)


@pytest.mark.parametrize("bad", ["x" * 16001, {"not": "text"}])
def test_oversized_or_invalid_content_is_not_truncated_into_training_data(delivered, bad):
    client, items = delivered
    with client.workload(**policy(content=True)).trace() as trace:
        trace.output("valid answer")
        assert not trace.input(bad)
        assert not trace.input("later valid text")
    assert client.flush()
    assert items[0]["content"] is None
    assert client.stats()["suppressed_content"] == 1


def test_deep_cyclic_and_excess_calls_are_bounded(delivered):
    client, items = delivered
    cyclic = []
    cyclic.append(cyclic)
    for value in [cyclic, [None] * 5000]:
        with client.workload(**policy(content=True)).trace() as trace:
            assert not trace.tool(name="erp.order", description="Order", arguments={}, result=value)
    with client.workload(**policy(content=True)).trace() as trace:
        for _ in range(8):
            assert trace.tool(name="erp.order", description="Order", arguments={}, result=True)
        assert not trace.tool(name="erp.order", description="Order", arguments={}, result=True)
    assert client.flush()
    assert len(items) == 3 and all(i["content"] is None for i in items)


def test_queue_saturation_never_waits_for_delivery_and_close_is_bounded():
    entered, release = threading.Event(), threading.Event()

    def blocked(_):
        entered.set()
        release.wait(5)

    client = TraceClient(transport=blocked, capacity=1)
    work = client.workload(**policy())
    try:
        with work.trace():
            pass
        assert entered.wait(1)
        start = time.monotonic()
        for _ in range(20):
            with work.trace():
                pass
        assert time.monotonic() - start < 0.5
        assert client.stats()["accepted"] == 2
        assert client.stats()["dropped"] == 19
        start = time.monotonic()
        assert not client.close(timeout_seconds=0.02)
        assert time.monotonic() - start < 0.5
        assert client.stats()["dropped"] == 20
        with work.trace():
            pass
        assert client.stats()["dropped"] == 21
    finally:
        release.set()
        assert client.flush()


def test_uncertain_retry_uses_identical_bytes_and_one_persisted_record(settings):
    service, payloads = TraceService(settings), []

    def uncertain(payload):
        payloads.append(payload)
        service.record(TraceCapture.model_validate_json(payload))
        if len(payloads) == 1:
            raise DeliveryError(True)

    with TraceClient(transport=uncertain) as client:
        with client.workload(**policy()).trace():
            pass
        assert client.flush()
        assert client.stats()["delivered"] == 1
    assert len(payloads) == 2 and payloads[0] == payloads[1]
    assert len(service.list()["items"]) == 1


def test_queue_age_expires_without_dispatching_stale_content():
    entered, release = threading.Event(), threading.Event()
    payloads = []

    def blocked(payload):
        payloads.append(payload)
        entered.set()
        release.wait(5)

    with TraceClient(transport=blocked, max_age_seconds=0.1) as client:
        work = client.workload(**policy(content=True))
        with work.trace():
            pass
        assert entered.wait(1)
        with work.trace() as trace:
            trace.input("expired queued content")
        threading.Event().wait(0.15)
        release.set()
        assert client.flush()
        assert client.stats()["dropped"] == 1
    assert len(payloads) == 1


@pytest.mark.parametrize(
    "error,attempts", [(DeliveryError(), 1), (RuntimeError("private"), 1), (DeliveryError(True), 3)]
)
def test_only_transient_delivery_errors_are_retried(delivered, error, attempts):
    client, _ = delivered
    seen = []

    def fail(payload):
        seen.append(payload)
        raise error

    client._send = fail
    with client.workload(**policy()).trace():
        pass
    assert client.flush()
    assert len(seen) == attempts
    assert client.stats()["failed"] == 1


@pytest.fixture
def receiver(monkeypatch):
    state = {"status": 201, "requests": []}

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *_):
            pass

        def do_POST(self):
            body = self.rfile.read(int(self.headers["Content-Length"]))
            state["requests"].append((self.path, body, self.headers.get("Authorization")))
            self.send_response(state["status"])
            self.send_header("Location", state["url"] + "/redirect")
            self.end_headers()

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    state["url"] = f"http://127.0.0.1:{server.server_port}"
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    monkeypatch.setenv("TRACE_TEST_CREDENTIAL", "fixture-credential-canary-1234567890")
    try:
        yield state
    finally:
        server.shutdown()
        server.server_close()
        thread.join(2)


@pytest.mark.parametrize(
    "status,requests,delivered", [(201, 1, 1), (302, 1, 0), (401, 1, 0), (422, 1, 0), (503, 3, 0)]
)
def test_http_transport_auth_retry_and_no_redirect(receiver, status, requests, delivered):
    receiver["status"] = status
    with TraceClient(receiver["url"], token_env="TRACE_TEST_CREDENTIAL") as client:
        with client.workload(**policy()).trace():
            pass
        assert client.flush()
        assert client.stats()["delivered"] == delivered
    assert len(receiver["requests"]) == requests
    assert all(r[0] == "/v1/traces" for r in receiver["requests"])
    assert all(r[2] == "Bearer fixture-credential-canary-1234567890" for r in receiver["requests"])
    assert len({r[1] for r in receiver["requests"]}) == 1


@pytest.mark.parametrize(
    "url",
    [
        "http://example.com",
        "http://localhost",
        "https://user:pass@example.com",
        "https://example.com/api",
        "https://example.com?key=private",
        "https://example.com#private",
        "https://example.com\n",
        "https://example.com:invalid",
    ],
)
def test_transport_rejects_unsafe_origins_without_echoing_input(monkeypatch, url):
    monkeypatch.setenv("FARADAY_API_TOKEN", "a" * 32)
    with pytest.raises(ValueError) as exc:
        HTTPTraceTransport(url)
    assert url not in str(exc.value)


def test_unsafe_metadata_is_rejected_and_thread_start_failure_is_recoverable(
    delivered, monkeypatch
):
    client, items = delivered
    with pytest.raises(ValueError, match="Remove secrets"):
        client.workload(**{**policy(), "source_ref": "Bearer private-canary"})
    original = threading.Thread.start
    monkeypatch.setattr(threading.Thread, "start", lambda _: (_ for _ in ()).throw(RuntimeError()))
    with client.workload(**policy()).trace():
        pass
    assert client.stats()["dropped"] == 1
    monkeypatch.setattr(threading.Thread, "start", original)
    with client.workload(**policy()).trace():
        pass
    assert client.flush() and len(items) == 1


@pytest.mark.parametrize(
    "options", [{"capacity": 1.5}, {"max_attempts": 1.5}, {"capacity": 0}, {"max_attempts": 6}]
)
def test_queue_limits_are_validated_before_starting_a_worker(options):
    with pytest.raises(ValueError):
        TraceClient(transport=lambda _: None, **options)


def test_direct_submission_rejects_large_tool_results_before_serializing(delivered):
    client, items = delivered
    capture = TraceCapture(
        **policy(content=True),
        trace_id=uuid4(),
        content={
            "input": "Question",
            "calls": [
                {
                    "name": "erp.order",
                    "description": "Order",
                    "arguments": {},
                    "result": [None] * 5000,
                }
            ],
        },
    )
    assert not client.submit(capture)
    assert client.stats()["dropped"] == 1 and items == []


def test_forked_client_never_acquires_an_inherited_queue_lock():
    client = TraceClient(transport=lambda _: None)
    entered, release = threading.Event(), threading.Event()

    def hold():
        with client._condition:
            entered.set()
            release.wait(5)

    holder = threading.Thread(target=hold)
    holder.start()
    assert entered.wait(1)
    client._pid = -1  # Simulate the inherited client, without forking the test runner.
    try:
        assert client.stats()["forked"]
        assert not client.flush() and not client.close()
        with client.workload(**policy(content=True)).trace() as trace:
            assert not trace.input({"invalid": "text"})
        assert not client.submit(TraceCapture(**policy(), trace_id=uuid4()))
    finally:
        release.set()
        holder.join(2)
