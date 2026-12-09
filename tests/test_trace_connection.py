"""Service-host checks use real HTTP and never turn browser access into application access."""

import json
import os
import subprocess
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient
from test_studio_trace_sdk import receiver as _receiver
from test_trace_credentials import auth, capture, content_policy, specification

from faraday_compute.api import create_app
from faraday_compute.portable_runtime import content_digest
from faraday_compute.trace_connection import check_trace_connection
from faraday_compute.trace_credentials import TraceCredentials
from faraday_compute.trace_models import CaptureConsent, TracePolicy
from faraday_compute.traces import TraceService

ROOT = Path(__file__).resolve().parents[1]
ROUTE = "/v1/trace-credentials/self"
receiver = _receiver


def test_own_access_reveals_only_receipt_and_does_not_consume_or_audit(settings):
    inbox = TraceService(settings)
    key = inbox.credentials.issue(specification(), "private-operator@example.com")
    original = inbox.credentials.get(key["id"])
    with TestClient(create_app(settings)) as client:
        for _ in range(3):
            response = client.get(ROUTE, headers=auth(key["token"]))
            assert response.status_code == 200
            assert response.headers["cache-control"] == "no-store"
            receipt = response.json()
            assert set(receipt) == {
                "kind",
                "version",
                "credential_id",
                "policy_sha256",
                "checked_at",
                "expires_at",
                "records_remaining",
                "records_per_minute",
                "minute_remaining",
                "retry_after_seconds",
            }
            assert receipt["policy_sha256"] == content_digest(key["capture"])
            assert receipt["records_remaining"] == 1000 and receipt["minute_remaining"] == 60
            assert key["token"] not in response.text and "private-operator" not in response.text
            assert "source_ref" not in response.text and "capture" not in receipt
        assert client.get(ROUTE, headers=auth(settings.token)).status_code == 403
        assert client.get(ROUTE).status_code == 401
        assert client.post(ROUTE, headers=auth(key["token"])).status_code == 405
        assert client.get(ROUTE + "/other", headers=auth(key["token"])).status_code == 404
        assert (
            client.get("/v1/trace-credentials/" + key["id"], headers=auth(key["token"])).status_code
            == 403
        )
        assert client.get("/v1/session", headers=auth(key["token"])).status_code == 403
    assert inbox.credentials.get(key["id"]) == original
    assert inbox.list()["items"] == []


def test_access_capacity_is_a_read_snapshot_and_minute_boundary_is_utc(settings, monkeypatch):
    clock = ["2026-12-09T20:00:12+00:00"]
    monkeypatch.setattr("faraday_compute.trace_credentials.now", lambda: clock[0])
    inbox = TraceService(settings)
    key = inbox.credentials.issue(specification(max_records=2, records_per_minute=1), "test")
    assert inbox.credentials.access_status(key["id"])["records_remaining"] == 2
    inbox.record(capture(key), "test", key["id"])
    before = inbox.credentials.get(key["id"])
    receipt = inbox.credentials.access_status(key["id"])
    assert (receipt["records_remaining"], receipt["minute_remaining"]) == (1, 0)
    assert receipt["retry_after_seconds"] == 48
    assert inbox.credentials.get(key["id"]) == before
    clock[0] = "2026-12-09T20:01:00+00:00"
    receipt = inbox.credentials.access_status(key["id"])
    assert receipt["minute_remaining"] == 1 and receipt["retry_after_seconds"] == 0
    inbox.record(capture(key), "test", key["id"])
    assert inbox.credentials.access_status(key["id"])["records_remaining"] == 0


@pytest.mark.parametrize("failure", ["expired", "revoked", "damaged"])
def test_own_check_rejects_inactive_or_damaged_credentials(settings, monkeypatch, failure):
    service = TraceCredentials(settings)
    key = service.issue(specification(), "test")
    if failure == "expired":
        monkeypatch.setattr("faraday_compute.trace_credentials.now", lambda: key["expires_at"])
    elif failure == "revoked":
        service.revoke(key["id"], "test")
    else:
        with service.store.connection() as db:
            db.execute("UPDATE trace_credentials SET spec='{}' WHERE id=?", (key["id"],))
    with TestClient(create_app(settings)) as client:
        response = client.get(ROUTE, headers=auth(key["token"]))
        assert response.status_code == 401 and key["token"] not in response.text


def test_revocation_between_authentication_and_receipt_is_rechecked(settings, monkeypatch):
    service = TraceCredentials(settings)
    key = service.issue(specification(), "test")
    original = TraceCredentials.access_status

    def revoke_then_read(self, identifier):
        self.revoke(identifier, "test")
        return original(self, identifier)

    monkeypatch.setattr(TraceCredentials, "access_status", revoke_then_read)
    with TestClient(create_app(settings)) as client:
        assert client.get(ROUTE, headers=auth(key["token"])).status_code == 401


def generated(record, language, access=False):
    script = """
const fs=require('fs'),vm=require('vm');
const params=JSON.parse(fs.readFileSync(0,'utf8'));
const source=fs.readFileSync('src/faraday_compute/studio/trace-credentials.js','utf8');
process.stdout.write(vm.runInNewContext(source+';traceConnectionExample(record,fields)',params));
"""
    return subprocess.check_output(
        ["node", "-e", script],
        cwd=ROOT,
        text=True,
        input=json.dumps({"record": record, "fields": {"language": language, "access": access}}),
    )


@pytest.mark.parametrize("language", ["python", "node"])
def test_copied_check_uses_exact_policy_and_no_local_operator_store(receiver, tmp_path, language):
    origin, inbox = receiver
    spec = specification()
    # Exercise Python/Node canonicalization across defaults, Unicode and sorted permission lists.
    spec.capture.source_ref = "synthetic:contrôle-🚢"
    consent = content_policy()
    consent["policy"]["principals"] = ["🧠", "\ue000", "operator"]
    spec.capture.consent = CaptureConsent.model_validate(consent)
    key = inbox.credentials.issue(spec, "test")
    before = inbox.credentials.get(key["id"])
    source = generated(key, language)
    assert key["token"] not in source
    policy_file = tmp_path / (key["name"] + "-capture.json")
    policy_file.write_text(json.dumps(key["capture"]))
    package = tmp_path / "node_modules" / "@faraday-compute" / "telemetry"
    package.parent.mkdir(parents=True)
    package.symlink_to(ROOT / "packages/telemetry-node", target_is_directory=True)
    env = {
        **os.environ,
        "FARADAY_TRACE_ORIGIN": origin,
        "FARADAY_TRACE_TOKEN": key["token"],
        "FARADAY_DATA_DIR": str(tmp_path / "must-not-create"),
        "PATH": str(ROOT / ".venv/bin") + os.pathsep + os.environ["PATH"],
    }
    command = (
        ["bash", "-c", source]
        if language == "python"
        else ["node", "--input-type=module", "-e", source]
    )

    def run():
        return subprocess.run(
            command, cwd=tmp_path, env=env, text=True, capture_output=True, timeout=10
        )

    result = run()
    assert result.returncode == 0, result.stderr
    assert json.loads(result.stdout)["code"] == "ready"
    changed = {**key["capture"], "workflow": "wrong-workflow"}
    policy_file.write_text(json.dumps(changed))
    result = run()
    assert result.returncode == 1 and json.loads(result.stdout)["code"] == "policy_mismatch"
    assert not (tmp_path / "must-not-create").exists()
    assert inbox.list()["items"] == [] and inbox.credentials.get(key["id"]) == before
    inbox.credentials.revoke(key["id"], "test")
    result = run()
    assert result.returncode == 1 and json.loads(result.stdout)["code"] == "not_authorized"
    assert key["token"] not in result.stdout + result.stderr


@pytest.fixture
def http_receipt(monkeypatch):
    policy = TracePolicy.model_validate(specification().capture).model_dump(mode="json")
    state = {
        "status": 200,
        "type": "application/json",
        "paths": [],
        "bodies": [],
        "body": json.dumps(
            {
                "kind": "faraday_trace_access",
                "version": 1,
                "credential_id": str(uuid4()),
                "policy_sha256": content_digest(policy),
                "checked_at": "2026-12-09T20:00:00Z",
                "expires_at": "2026-12-09T21:00:00Z",
                "records_remaining": 10,
                "records_per_minute": 60,
                "minute_remaining": 60,
                "retry_after_seconds": 0,
            }
        ).encode(),
    }

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            state["paths"].append(self.path)
            state["bodies"].append(self.rfile.read(int(self.headers.get("Content-Length", "0"))))
            self.send_response(state["status"])
            self.send_header("Content-Type", state["type"])
            self.send_header("Location", "/must-not-follow/PRIVATE-REDIRECT")
            self.end_headers()
            try:
                self.wfile.write(state["body"])
            except (BrokenPipeError, ConnectionResetError):
                pass

        def log_message(self, *args):
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    monkeypatch.setenv("FARADAY_TRACE_TOKEN", "synthetic-connection-token-123456789")
    try:
        yield f"http://127.0.0.1:{server.server_port}", policy, state
    finally:
        server.shutdown()
        server.server_close()
        thread.join(2)


@pytest.mark.parametrize(
    "status,code",
    [
        (302, "redirected"),
        (401, "not_authorized"),
        (403, "not_authorized"),
        (404, "not_supported"),
        (429, "temporarily_unavailable"),
        (503, "temporarily_unavailable"),
    ],
)
def test_check_never_follows_redirects_retries_or_prints_error_bodies(http_receipt, status, code):
    origin, policy, state = http_receipt
    state.update(status=status, body=b"PRIVATE-UPSTREAM-RESPONSE")
    checked = check_trace_connection(origin, policy)
    assert checked["code"] == code and not checked["ready"]
    assert "PRIVATE" not in json.dumps(checked)
    assert state["paths"] == [ROUTE] and state["bodies"] == [b""]


@pytest.mark.parametrize(
    "failure", ["html", "malformed", "oversize", "extra", "counter", "expired"]
)
def test_check_rejects_invalid_receipts_without_echoing_content(http_receipt, failure):
    origin, policy, state = http_receipt
    value = json.loads(state["body"])
    if failure == "html":
        state["type"] = "text/html"
    elif failure == "malformed":
        state["body"] = b"PRIVATE-MALFORMED"
    elif failure == "oversize":
        state["body"] = b"x" * 8193
    else:
        if failure == "extra":
            value["unexpected"] = "PRIVATE-CONTENT"
        elif failure == "counter":
            value["records_remaining"] = True
        else:
            value["expires_at"] = value["checked_at"]
        state["body"] = json.dumps(value).encode()
    checked = check_trace_connection(origin, policy)
    assert checked["code"] == "invalid_response" and "PRIVATE" not in json.dumps(checked)
    assert state["paths"] == [ROUTE]


def test_checked_capacity_does_not_turn_full_credentials_into_ready(http_receipt):
    origin, policy, state = http_receipt
    receipt = json.loads(state["body"])
    receipt.update(minute_remaining=0, retry_after_seconds=30)
    state["body"] = json.dumps(receipt).encode()
    assert check_trace_connection(origin, policy)["code"] == "rate_limited"
    receipt["records_remaining"] = 0
    state["body"] = json.dumps(receipt).encode()
    assert check_trace_connection(origin, policy)["code"] == "exhausted"


def test_missing_config_never_connects_and_copied_service_headers_are_opt_in(
    http_receipt, monkeypatch
):
    origin, policy, state = http_receipt
    monkeypatch.delenv("FARADAY_TRACE_TOKEN")
    assert check_trace_connection(origin, policy)["code"] == "invalid_configuration"
    assert state["paths"] == []
    record = {"name": "synthetic-service", "capture": policy}
    for language in ["python", "node"]:
        assert "CF_ACCESS_CLIENT_SECRET" not in generated(record, language)
        assert "CF_ACCESS_CLIENT_SECRET" in generated(record, language, True)
