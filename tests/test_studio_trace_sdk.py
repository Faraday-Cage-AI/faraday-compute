"""Execute Studio's copied Python against the real, scoped HTTP capture routes."""

import ast
import json
import os
import socket
import subprocess
import sys
import threading
import time
from pathlib import Path
from uuid import uuid4

import pytest
import uvicorn
from test_telemetry import policy

from faraday_compute.api import create_app
from faraday_compute.trace_credentials import TraceCredentialSpec
from faraday_compute.traces import TraceService

ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture
def receiver(settings):
    sock = socket.socket()
    sock.bind(("127.0.0.1", 0))
    server = uvicorn.Server(uvicorn.Config(create_app(settings), log_level="error"))
    thread = threading.Thread(target=server.run, kwargs={"sockets": [sock]}, daemon=True)
    thread.start()
    deadline = time.monotonic() + 5
    try:
        while not server.started and time.monotonic() < deadline:
            time.sleep(0.01)
        assert server.started
        yield f"http://127.0.0.1:{sock.getsockname()[1]}", TraceService(settings)
    finally:
        server.should_exit = True
        thread.join(5)
        sock.close()


def generated_example(mode, capture, recover, inline):
    expression = (
        "credentialSdkExample({capture}, recover)"
        if inline
        else "traceSdkExample(mode, null, recover)"
    )
    generator = r"""
const fs = require('fs'), vm = require('vm');
const params = JSON.parse(fs.readFileSync(0, 'utf8'));
const source = fs.readFileSync('src/faraday_compute/studio/traces.js', 'utf8') + '\n' +
    fs.readFileSync('src/faraday_compute/studio/trace-credentials.js', 'utf8');
process.stdout.write(vm.runInNewContext(source + '\n' + params.expression, params));
"""
    return subprocess.run(
        ["node", "-e", generator],
        cwd=ROOT,
        check=True,
        capture_output=True,
        text=True,
        input=json.dumps(dict(mode=mode, capture=capture, recover=recover, expression=expression)),
        timeout=10,
    ).stdout


@pytest.mark.parametrize("recover", [False, True])
@pytest.mark.parametrize("mode", ["metadata", "tools", "outcomes"])
@pytest.mark.parametrize("inline", [False, True])
def test_copied_setup_submits_only_approved_fields(receiver, tmp_path, mode, recover, inline):
    origin, inbox = receiver
    capture = policy(content=mode != "metadata")
    if mode == "outcomes":
        capture["consent"]["fields"].append("outcomes")
    issued = inbox.credentials.issue(
        TraceCredentialSpec(request_id=uuid4(), name="synthetic-sdk", capture=capture), "test"
    )
    source = generated_example(mode, capture, recover, inline)
    (tmp_path / "application-capture.json").write_text(json.dumps(capture))
    result = subprocess.run(
        [sys.executable, "-c", source],
        cwd=tmp_path,
        timeout=10,
        check=True,
        capture_output=True,
        text=True,
        env={
            **os.environ,
            "FARADAY_TRACE_ORIGIN": origin,
            "FARADAY_TRACE_TOKEN": issued["token"],
            "FARADAY_TRACE_OUTBOX": str(tmp_path / "outbox"),
            "FARADAY_TRACE_STORAGE_REF": "synthetic:approved-fixture-storage",
        },
    )
    stats = ast.literal_eval(result.stdout)
    assert stats["pending"] == 0 and stats["dropped"] == stats["failed"] == 0
    assert stats["delivered"] == (2 if mode == "outcomes" else 1)
    assert ("outbox" in stats) is recover
    assert (tmp_path / "outbox").exists() is recover
    rows = inbox.list()["items"]
    assert len(rows) == 1
    row = inbox.get(rows[0]["id"])
    assert row["body"]["content"] is None if mode == "metadata" else row["body"]["content"]["input"]
    if mode == "tools":
        assert row["body"]["content"]["calls"][0]["name"] == "erp.get_order"
    assert len(row["outcomes"]["items"]) == (1 if mode == "outcomes" else 0)
    assert issued["token"] not in source + result.stdout


@pytest.mark.parametrize("recover", [False, True])
def test_customer_policy_never_runs_synthetic_business_fixture(receiver, tmp_path, recover):
    origin, inbox = receiver
    capture = {**policy(content=True), "evidence_kind": "customer"}
    capture["consent"]["fields"].append("outcomes")
    # This is an isolated fixture store; no customer grant is issued on a real operator.
    issued = inbox.credentials.issue(
        TraceCredentialSpec(request_id=uuid4(), name="guard-fixture", capture=capture), "test"
    )
    source = generated_example("outcomes", capture, recover, True)
    result = subprocess.run(
        [sys.executable, "-c", source],
        cwd=tmp_path,
        timeout=10,
        check=True,
        capture_output=True,
        text=True,
        env={
            **os.environ,
            "FARADAY_TRACE_ORIGIN": origin,
            "FARADAY_TRACE_TOKEN": issued["token"],
            "FARADAY_TRACE_OUTBOX": str(tmp_path / "outbox"),
            "FARADAY_TRACE_STORAGE_REF": "synthetic:guard-fixture",
        },
    )
    stats = ast.literal_eval(result.stdout)
    assert stats["accepted"] == stats["delivered"] == 0
    assert inbox.list()["items"] == []
