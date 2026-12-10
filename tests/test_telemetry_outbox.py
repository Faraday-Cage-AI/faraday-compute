import json
import os
import sqlite3
import subprocess
import sys
import threading
import time
from dataclasses import replace
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from types import SimpleNamespace
from uuid import uuid4

import pytest
from test_telemetry import policy
from test_trace_outcomes import observation

from faraday_compute import telemetry_outbox
from faraday_compute.telemetry import DeliveryError, HTTPTraceTransport, TraceClient, TraceOutbox
from faraday_compute.telemetry_outbox import OutboxError
from faraday_compute.trace_context import TraceContext
from faraday_compute.trace_models import TraceCapture, TraceOutcome
from faraday_compute.traces import TraceService

pytestmark = pytest.mark.skipif(os.name != "posix", reason="Private outbox requires POSIX storage")


@pytest.fixture
def config(tmp_path):
    return TraceOutbox(tmp_path / "outbox", storage_ref="synthetic:local-fixture")


def sample():
    p = policy(content=True)
    p["consent"]["fields"].append("outcomes")
    return TraceCapture(**p, trace_id=uuid4(), content={"input": "Synthetic order?"})


def client(config, send=None, **kw):
    return TraceClient(
        transport=send or (lambda _: None), destination_id="synthetic:sink", outbox=config, **kw
    )


def parked(config, monkeypatch, **kw):
    with monkeypatch.context() as patch:
        patch.setattr(TraceClient, "_start_worker", lambda _: None)
        c = client(config, **kw)
    c._start_worker = lambda: None
    return c


def stop(c):
    result = c.close(0)
    if c._worker:
        c._worker.join(2)
        assert not c._worker.is_alive()
    return result


def test_restart_sends_sanitized_exact_payload_and_persistent_counts(config, monkeypatch):
    c = parked(config, monkeypatch)
    data = sample()
    data.content.input = "Authorization: Bearer private-token-canary"
    assert c.submit(data)
    assert c.submit(data)  # Pending retry does not consume another slot.
    before = c._outbox._db.execute("SELECT payload FROM pending").fetchone()[0]
    assert b"private-token-canary" not in before
    assert json.loads(before)["client_redactions"] > 0
    assert c.stats()["pending"] == 1
    assert not stop(c)
    sent = []
    with client(config, sent.append) as resumed:
        assert resumed.flush(2)
        assert resumed.stats()["accepted"] == 0  # Process counters do not imply new captures.
        assert resumed.stats()["outbox"]["recovered"] == 1
        assert resumed.stats()["outbox"]["delivered"] == 1
    assert sent == [before]
    resumed._worker.join(2)
    with client(config, sent.append) as reopened:
        assert reopened.flush()
        assert reopened.stats()["outbox"]["delivered"] == 1
    assert sent == [before]
    assert os.stat(config.directory).st_mode & 0o777 == 0o700
    assert all(p.stat().st_mode & 0o777 == 0o600 for p in config.directory.iterdir())


def test_restart_preserves_legacy_payload_and_linked_context_exactly(config, monkeypatch, settings):
    legacy, linked = sample(), sample()
    linked.context = TraceContext.new().child()
    c = parked(config, monkeypatch)
    assert c.submit(legacy) and c.submit(linked)
    before = [row[0] for row in c._outbox._db.execute("SELECT payload FROM pending")]
    bodies = [json.loads(payload) for payload in before]
    assert sum("context" in body for body in bodies) == 1
    assert (
        next(body["context"] for body in bodies if "context" in body) == linked.context.model_dump()
    )
    stop(c)
    delivered, inbox = [], TraceService(settings)

    def record(payload):
        delivered.append(payload)
        inbox.record(TraceCapture.model_validate_json(payload))

    with client(config, record) as resumed:
        assert resumed.flush(2)
        assert resumed.stats()["outbox"]["delivered"] == 2
    assert set(before) == set(delivered)
    assert len(inbox.list()["items"]) == 2


def test_capacity_bytes_and_changed_pending_payload_reject_without_evicting(config, monkeypatch):
    c = parked(replace(config, capacity=1), monkeypatch)
    data = sample()
    assert c.submit(data)
    modified = data.model_copy(deep=True)
    modified.content.input = "Different question"
    assert not c.submit(modified)
    assert not c.submit(sample())
    assert c.stats()["pending"] == 1 and c.stats()["dropped"] == 2
    stop(c)
    # A separate byte budget also applies, including content that passed SDK bounds.
    c = parked(
        replace(config, directory=config.directory.parent / "bytes", max_bytes=1024), monkeypatch
    )
    data.content.input = "a" * 2048
    assert not c.submit(data)
    assert c.stats()["pending"] == 0
    stop(c)


def test_original_expiry_and_attempt_cap_survive_restart(config, monkeypatch):
    clock = SimpleNamespace(time=lambda: 1000)
    monkeypatch.setattr(telemetry_outbox, "time", clock)
    c = parked(replace(config, max_age_seconds=1), monkeypatch)
    assert c.submit(sample())
    stop(c)
    clock.time = lambda: 1002
    sends = []
    with client(replace(config, max_age_seconds=3600), sends.append) as resumed:
        assert resumed.flush()
        assert resumed.stats()["outbox"]["expired"] == 1
    resumed._worker.join(2)
    c = parked(replace(config, max_attempts=1), monkeypatch)
    assert c.submit(sample())
    assert c._outbox.claim()["attempts"] == 0  # The persisted counter is now one.
    stop(c)
    clock.time = lambda: 1004
    with client(replace(config, max_attempts=20), sends.append) as resumed:
        assert resumed.flush()
        assert resumed.stats()["outbox"]["exhausted"] == 1
    assert sends == []


def test_pending_parent_and_correction_precede_outcomes(config, monkeypatch, settings):
    service = TraceService(settings)
    data = sample()
    event = observation(data)
    corrected = event.model_copy(
        update={"outcome_id": uuid4(), "supersedes": event.outcome_id, "value": "success"}
    )
    c = parked(config, monkeypatch, outcome_transport=lambda _: None)
    # Deliberately insert in reverse dependency order while delivery is unavailable.
    assert c.submit_outcome(corrected)
    assert c.submit_outcome(event)
    assert c.submit(data)
    stop(c)
    sent = []

    def trace(payload):
        sent.append("trace")
        service.record(TraceCapture.model_validate_json(payload))

    def outcome(payload):
        sent.append("outcome")
        service.outcomes.record(TraceOutcome.model_validate_json(payload))

    with client(config, trace, outcome_transport=outcome) as resumed:
        assert resumed.flush()
    assert sent == ["trace", "outcome", "outcome"]
    saved = service.list()["items"][0]
    rows = service.get(saved["id"])["outcomes"]["items"]
    assert [row["body"]["value"] for row in rows] == ["failure", "success"]


@pytest.mark.parametrize("status", [302, 401, 403, 409, 422])
def test_terminal_rejections_are_not_retried(config, status):
    calls = []

    def reject(payload):
        calls.append(payload)
        raise DeliveryError(status=status)

    with client(config, reject) as c:
        assert c.submit(sample())
        assert c.flush()
        assert c.stats()["outbox"]["failed"] == 1
    assert len(calls) == 1


def test_retry_after_persists_without_network_during_wait(config, monkeypatch):
    calls = []
    attempted = threading.Event()

    def limited(payload):
        calls.append(payload)
        attempted.set()
        raise DeliveryError(True, status=429, retry_after=60)

    c = client(config, limited)
    assert c.submit(sample())
    assert attempted.wait(2)
    stop(c)
    c = client(config, calls.append)
    assert not c.flush(0.15)
    assert len(calls) == 1
    stop(c)
    clock = SimpleNamespace(time=lambda: time.time() + 61)
    monkeypatch.setattr(telemetry_outbox, "time", clock)
    with client(config, calls.append) as resumed:
        assert resumed.flush()
    assert len(calls) == 2 and calls[0] == calls[1]


def test_missing_parent_404_can_retry_but_still_expires(config, monkeypatch):
    clock = SimpleNamespace(time=lambda: 1000)
    monkeypatch.setattr(telemetry_outbox, "time", clock)
    calls = []

    def missing(payload):
        calls.append(payload)
        # Expire after the first attempt, independently of worker scheduling.
        clock.time = lambda: 1002
        raise DeliveryError(status=404)

    with client(replace(config, max_age_seconds=1), outcome_transport=missing) as c:
        assert c.submit_outcome(observation(sample()))
        assert c.flush(2)
        assert c.stats()["outbox"]["expired"] == 1
        assert c.stats()["outbox"]["failed"] == 0
    assert len(calls) == 1


def test_live_transport_keeps_ownership_after_close_timeout(config):
    entered, release = threading.Event(), threading.Event()

    def blocked(_):
        entered.set()
        release.wait(5)

    c = client(config, blocked)
    try:
        assert c.submit(sample()) and entered.wait(2)
        assert not c.close(0)
        with pytest.raises(OutboxError, match="exclusive ownership"):
            client(config)
    finally:
        release.set()
        c._worker.join(2)
    with client(config) as resumed:
        assert resumed.stats()["pending"] == 0


def test_forked_client_refuses_work_without_unlocking_parent(config, monkeypatch):
    c = parked(config, monkeypatch)
    read, write = os.pipe()
    pid = os.fork()
    if pid == 0:
        os.close(read)
        result = [c.submit(sample()), c.close(0), c.stats()["forked"]]
        os.write(write, json.dumps(result).encode())
        os._exit(0)
    os.close(write)
    try:
        assert json.loads(os.read(read, 1024)) == [False, False, True]
        assert os.waitpid(pid, 0)[1] == 0
        with pytest.raises(OutboxError):
            client(config)
        assert c.submit(sample())
    finally:
        os.close(read)
        stop(c)


@pytest.mark.parametrize("change", ["token", "origin", "approval", "access-id", "access-secret"])
def test_http_binding_rejects_changed_identity_without_storing_credentials(
    config, monkeypatch, change
):
    token, access_id, access_secret = "test-token-" + "x" * 40, "fixture-client", "fixture-secret"
    monkeypatch.setenv("TEST_TOKEN", token)
    monkeypatch.setenv("TEST_ACCESS_ID", access_id)
    monkeypatch.setenv("TEST_ACCESS_SECRET", access_secret)
    args = dict(
        token_env="TEST_TOKEN",
        access_client_id_env="TEST_ACCESS_ID",
        access_client_secret_env="TEST_ACCESS_SECRET",
    )
    with monkeypatch.context() as patch:
        patch.setattr(TraceClient, "_start_worker", lambda _: None)
        c = TraceClient("https://example.com", outbox=config, **args)
        assert c.submit(sample())
        stop(c)
    content = b"".join(p.read_bytes() for p in config.directory.iterdir())
    assert all(value.encode() not in content for value in (token, access_id, access_secret))
    origin = "https://example.com"
    if change == "token":
        monkeypatch.setenv("TEST_TOKEN", "changed-" + "a" * 40)
    elif change == "origin":
        origin = "https://different.example.com"
    elif change == "approval":
        config = replace(config, storage_ref="synthetic:different")
    elif change == "access-id":
        monkeypatch.setenv("TEST_ACCESS_ID", "different-client")
    else:
        monkeypatch.setenv("TEST_ACCESS_SECRET", "different-secret")
    with pytest.raises(OutboxError, match="changed"):
        TraceClient(origin, outbox=config, **args)


@pytest.mark.parametrize(
    "unsafe", ["directory-mode", "directory-link", "file-mode", "file-link", "hardlink"]
)
def test_unsafe_paths_fail_without_touching_the_target(config, unsafe):
    path = config.directory
    target = path.parent / "target"
    target.write_text("private-existing-file")
    target.chmod(0o600)
    path.mkdir(mode=0o700)
    if unsafe == "directory-mode":
        path.chmod(0o755)
    elif unsafe == "directory-link":
        path.rmdir()
        path.symlink_to(path.parent)
    elif unsafe == "file-mode":
        (path / "outbox.sqlite3").write_text("")
        (path / "outbox.sqlite3").chmod(0o644)
    elif unsafe == "file-link":
        (path / "outbox.sqlite3").symlink_to(target)
    else:
        os.link(target, path / "outbox.sqlite3")
    with pytest.raises(OutboxError):
        client(config)
    assert target.read_text() == "private-existing-file"


def test_storage_error_and_thread_failure_never_repeat_business_work(config, monkeypatch):
    c = parked(config, monkeypatch)
    calls = []

    @c.workload(**policy()).observe()
    def business():
        calls.append(1)
        return "business-result"

    def disk_full(*_):
        raise sqlite3.OperationalError("private filesystem canary")

    monkeypatch.setattr(c._outbox, "put", disk_full)
    assert business() == "business-result" and calls == [1]
    assert not c.stats()["outbox"]["storage_available"]
    assert "private filesystem canary" not in json.dumps(c.stats())
    stop(c)
    sends = []
    with monkeypatch.context() as patch:
        patch.setattr(threading.Thread, "start", lambda _: (_ for _ in ()).throw(RuntimeError()))
        c = client(config, sends.append)
        assert c.submit(sample())
        assert not c.stats()["outbox"]["worker_running"]
    assert c.flush(2) and len(sends) == 1
    stop(c)


@pytest.mark.parametrize("payload", [b"private-corrupted-canary", "private-corrupted-canary"])
def test_corrupt_payload_fails_closed_without_sending(config, monkeypatch, payload):
    c = parked(config, monkeypatch)
    assert c.submit(sample())
    with c._outbox._db:
        c._outbox._db.execute("UPDATE pending SET payload=?", (payload,))
    stop(c)
    sent = []
    with client(config, sent.append) as resumed:
        assert not resumed.flush(2)
        assert not resumed.stats()["outbox"]["storage_available"]
        assert "private-corrupted-canary" not in json.dumps(resumed.stats())
    assert sent == []


@pytest.mark.parametrize("crash_kind", ["trace", "outcome"])
def test_sigkill_after_http_acceptance_recovers_one_server_record(
    config, settings, monkeypatch, tmp_path, crash_kind
):
    service = TraceService(settings)
    accepted, release = threading.Event(), threading.Event()
    requests = []
    data = sample()
    event = observation(data)
    token = "test-crash-credential-" + "x" * 32
    monkeypatch.setenv("TEST_CRASH_TOKEN", token)

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *_):
            pass

        def do_POST(self):
            assert self.headers["Authorization"] == "Bearer " + token
            payload = self.rfile.read(int(self.headers["Content-Length"]))
            kind = "outcome" if self.path == "/v1/trace-outcomes" else "trace"
            requests.append((kind, payload))
            if kind == "trace":
                service.record(TraceCapture.model_validate_json(payload))
            else:
                service.outcomes.record(TraceOutcome.model_validate_json(payload))
            if kind == crash_kind and not accepted.is_set():
                accepted.set()
                release.wait(10)  # Server committed; the client has no acknowledgement.
            try:
                self.send_response(201)
                self.end_headers()
            except (BrokenPipeError, ConnectionResetError):
                pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    origin = f"http://127.0.0.1:{server.server_port}"
    marker = tmp_path / "business-calls"
    script = """
import json, sys, time
from pathlib import Path
from faraday_compute.telemetry import TraceClient, TraceOutbox
from faraday_compute.trace_models import TraceCapture, TraceOutcome
data = json.loads(sys.stdin.read())
client = TraceClient(data['origin'], token_env='TEST_CRASH_TOKEN', timeout_seconds=10,
    outbox=TraceOutbox(data['directory'], storage_ref='synthetic:local-fixture'))
Path(data['marker']).write_text('one application invocation')
assert client.submit(TraceCapture.model_validate(data['trace']))
assert client.submit_outcome(TraceOutcome.model_validate(data['event']))
time.sleep(30)
"""
    proc = subprocess.Popen(
        [sys.executable, "-c", script],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )
    try:
        proc.stdin.write(
            json.dumps(
                dict(
                    origin=origin,
                    directory=str(config.directory),
                    marker=str(marker),
                    trace=data.model_dump(mode="json"),
                    event=event.model_dump(mode="json"),
                )
            )
        )
        proc.stdin.close()
        assert accepted.wait(8), "Child never reached the synthetic HTTP receiver"
        proc.kill()
        assert proc.wait(3) < 0
        release.set()
        with TraceClient(origin, token_env="TEST_CRASH_TOKEN", outbox=config) as resumed:
            assert resumed.flush(5)
            assert resumed.stats()["outbox"]["delivered"] == 2
        saved = service.list()["items"]
        assert len(saved) == 1
        assert len(service.get(saved[0]["id"])["outcomes"]["items"]) == 1
        repeated = [payload for kind, payload in requests if kind == crash_kind]
        assert len(repeated) == 2 and repeated[0] == repeated[1]
        assert marker.read_text() == "one application invocation"
    finally:
        if proc.poll() is None:
            proc.kill()
            proc.wait(3)
        release.set()
        server.shutdown()
        server.server_close()
        thread.join(2)


def test_http_retry_after_is_sanitized(monkeypatch):
    import io
    import urllib.error
    from email.message import Message

    monkeypatch.setenv("TEST_TOKEN", "x" * 32)
    transport = HTTPTraceTransport("https://example.com", token_env="TEST_TOKEN")
    headers = Message()
    headers["Retry-After"] = "60"

    def limited(*_, **__):
        raise urllib.error.HTTPError(
            "https://example.com", 429, "private error", headers, io.BytesIO(b"private response")
        )

    monkeypatch.setattr(transport._opener, "open", limited)
    with pytest.raises(DeliveryError) as caught:
        transport(b"{}")
    assert caught.value.status == 429 and caught.value.retry_after == 60
    assert caught.value.retryable and "private" not in str(caught.value)
