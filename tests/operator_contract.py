"""Explicitly run by the go-operator CI job. Requires Go and disposable Postgres."""

import hashlib
import io
import json
import os
import re
import socket
import subprocess
import tempfile
import time
import urllib.request
import zipfile
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from dataclasses import replace
from datetime import UTC, datetime
from decimal import Decimal
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from threading import Event, Lock, Thread
from unittest.mock import patch
from uuid import uuid4

import httpx
import psycopg
import pytest
import uvicorn
from cryptography.hazmat.primitives.asymmetric import rsa
from fastapi.testclient import TestClient
from psycopg import sql
from test_access import access as access_fixture
from test_inference import config
from test_inference import wire as wire_fixture
from test_inference_credentials import policy
from test_managed_runs import managed as managed_fixture
from test_managed_sagemaker import aws_managed as aws_managed
from test_model_inventory import saved_model
from test_source_eligibility import environment as environment_fixture
from test_trace_credentials import specification
from test_trace_environments import inbox as inbox_fixture
from test_trace_outcomes import credential, observation
from test_traces import capture, review, selection, withdraw
from test_training_artifact import output as output_fixture

from faraday_compute import comparison_traces, db
from faraday_compute.api import create_app
from faraday_compute.compute_policy import cloud_only
from faraday_compute.inference import InferenceService
from faraday_compute.inference_budget import InferenceBudget
from faraday_compute.inference_credentials import InferenceCredentials, InferenceCredentialSpec
from faraday_compute.source_data import sha
from faraday_compute.telemetry import TraceClient
from faraday_compute.trace_credentials import TraceCredentials, TraceCredentialSpec
from faraday_compute.trace_models import TraceRevocation
from faraday_compute.traces import TraceService
from faraday_compute.workspaces import WorkspaceDirectory

access = access_fixture
wire = wire_fixture
managed = managed_fixture
output = output_fixture
environment = environment_fixture
inbox = inbox_fixture


@pytest.fixture(scope="session")
def operator(tmp_path_factory):
    binary = tmp_path_factory.mktemp("operator") / "operator.test"
    subprocess.run(
        ["go", "test", "-c", "-o", binary, "./cmd/operator"],
        cwd=Path(__file__).resolve().parents[1] / "backend",
        check=True,
    )
    return binary


@contextmanager
def go_client(binary, settings, draining, public_key="", retention=False, environ=None):
    ready = settings.data_dir.parent / "ready"
    # A server from an earlier test that shared this directory left its address here.
    ready.unlink(missing_ok=True)
    env = {
        "FARADAY_DATABASE_URL": settings.database_url,
        "FARADAY_DATABASE_SCHEMA": settings.database_schema,
        "FARADAY_DATA_DIR": str(settings.data_dir),
        "FARADAY_API_TOKEN": settings.token,
        "FARADAY_TENANT": settings.tenant,
        "FARADAY_ACCESS_TEAM": settings.access_team,
        "FARADAY_ACCESS_AUDIENCE": settings.access_audience,
        "FARADAY_ACCESS_EMAILS": ",".join(settings.access_emails),
        "FARADAY_STUDIO_ORIGIN": settings.studio_origin,
        "CONTRACT_PUBLIC_KEY": public_key,
        "CONTRACT_READY_FILE": str(ready),
        "CONTRACT_DRAINING": str(int(draining)),
        "CONTRACT_RETENTION": str(int(retention)),
        **(environ or {}),
    }
    with subprocess.Popen(
        [binary, "-test.run=^TestContractServer$", "-test.timeout=90s"],
        env=env,
        stdin=subprocess.PIPE,
        cwd=settings.data_dir,
    ) as process:
        try:
            deadline = time.monotonic() + 15
            while not ready.exists():
                if process.poll() is not None or time.monotonic() > deadline:
                    pytest.fail("Go contract server did not start")
                time.sleep(0.05)
            with httpx.Client(base_url=ready.read_text(), trust_env=False) as client:
                yield client
        finally:
            process.stdin.close()
            try:
                process.wait(timeout=5)
            except subprocess.TimeoutExpired:
                process.kill()
                raise
        assert process.returncode == 0


def snapshot(settings):
    state = Counter()
    with psycopg.connect(settings.database_url) as conn:
        tables = conn.execute("""
            SELECT schemaname, tablename FROM pg_tables
            WHERE schemaname NOT IN ('pg_catalog', 'information_schema')
              AND schemaname !~ '^pg_'
        """).fetchall()
        for schema, table in tables:
            query = sql.SQL("SELECT to_jsonb(t)::text FROM {} t").format(
                sql.Identifier(schema, table)
            )
            state.update((schema, table, row) for (row,) in conn.execute(query))
    for path in settings.data_dir.rglob("*"):
        if path.is_file():
            state[
                "file",
                str(path.relative_to(settings.data_dir)),
                hashlib.sha256(path.read_bytes()).hexdigest(),
            ] += 1
    return state


def observe(client, settings, method, path, **kwargs):
    before = snapshot(settings)
    response = client.request(method, path, **kwargs)
    after = snapshot(settings)
    headers = sorted(
        (key.lower(), value)
        for key, value in response.headers.multi_items()
        if key.lower() not in {"date", "server", "content-length", "x-faraday-request-id"}
    )
    if isinstance(client, httpx.Client) and not isinstance(client, TestClient):
        assert re.fullmatch("[0-9a-f]{32}", response.headers["x-faraday-request-id"])
    return {
        "status": response.status_code,
        "headers": headers,
        "body": response.json()
        if "application/json" in response.headers.get("content-type", "")
        else response.content,
        "added": after - before,
        "removed": before - after,
    }


def compare(expected, actual):
    for key in expected:
        assert expected[key] == actual[key], key


@pytest.mark.parametrize(
    ("path", "draining", "status"),
    [
        ("/livez", False, 200),
        ("/healthz", False, 200),
        ("/healthz", True, 503),
    ],
)
def test_contract(operator, settings, another_database, path, draining, status):
    python = replace(settings, data_dir=settings.data_dir / "python" / "artifacts")
    go = replace(
        settings, data_dir=settings.data_dir / "go" / "artifacts", database_url=another_database()
    )
    for side in (python, go):
        db.database(side.database_url)
        side.data_dir.mkdir(parents=True)
        (side.data_dir / "seed.txt").write_bytes(b"fixture")
    signal = Event()
    if draining:
        signal.set()
    headers = {"Authorization": "Bearer " + settings.token}
    with (
        TestClient(create_app(python, _draining=signal)) as reference,
        go_client(operator, go, draining) as candidate,
    ):
        expected = observe(reference, python, "GET", path, headers=headers)
        actual = observe(candidate, go, "GET", path, headers=headers)
    assert expected["status"] == status
    assert not expected["added"] and not expected["removed"]
    if draining:
        # Go currently supplies two additional admission hints on draining probes.
        for header in [("retry-after", "5"), ("x-faraday-request-accepted", "false")]:
            actual["headers"].remove(header)
    compare(expected, actual)
    with pytest.raises(AssertionError, match="body"):
        compare(expected, {**actual, "body": {"status": "deliberately changed"}})


def test_stored_effects(settings):
    """Check duplicate row counts and binary file changes independently."""
    db.database(settings.database_url)
    with psycopg.connect(settings.database_url) as conn:
        conn.execute("CREATE TABLE contract_rows (value integer)")
        conn.execute("INSERT INTO contract_rows VALUES (1), (1)")
    artifact = settings.data_dir / "result"
    artifact.write_bytes(b"old")
    before = snapshot(settings)
    with psycopg.connect(settings.database_url) as conn:
        conn.execute("UPDATE contract_rows SET value = 2")
    artifact.write_bytes(b"new")
    after = snapshot(settings)
    for delta, value, content in [(before - after, 1, b"old"), (after - before, 2, b"new")]:
        assert delta == Counter(
            {
                ("public", "contract_rows", f'{{"value": {value}}}'): 2,
                ("file", "result", hashlib.sha256(content).hexdigest()): 1,
            }
        )


def paired(reference, candidate, python, go, method, path, headers, status, *, revoke=False):
    start = time.time()
    expected = observe(reference, python, method, path, headers=headers)
    actual = observe(candidate, go, method, path, headers=headers)
    assert expected["status"] == status, expected
    for result in (expected, actual):
        if status == 200 and path.endswith("/self"):
            checked = datetime.fromisoformat(result["body"].pop("checked_at"))
            assert start - 0.001 <= checked.timestamp() <= time.time()
        if not revoke:
            assert not result["added"] and not result["removed"]
            continue
        assert sum(result["removed"].values()) == 1
        assert sum(result["added"].values()) == 2
        rows = Counter()
        for (schema, table, raw), count in result["added"].items():
            row = json.loads(raw)
            if table.endswith("_events"):
                assert row["action"] == "revoked" and row["actor"] == "operator-token"
                stamp = row.pop("at")
            else:
                stamp = row.pop("revoked_at")
            assert start - 0.001 <= datetime.fromisoformat(stamp).timestamp() <= time.time()
            rows[schema, table, json.dumps(row, sort_keys=True)] += count
        result["added"] = rows
    compare(expected, actual)


def test_scoped_contract(operator, settings, another_database, wire):
    python = replace(settings, data_dir=settings.data_dir / "python" / "artifacts")
    go = replace(
        settings, data_dir=settings.data_dir / "go" / "artifacts", database_url=another_database()
    )
    for side in (python, go):
        side.data_dir.mkdir(parents=True)
        db.database(side.database_url)
    traces = TraceCredentials(python)
    trace = traces.issue(specification(), "fixture")
    with patch("faraday_compute.trace_credentials.now", return_value="2000-01-01T00:00:00+00:00"):
        expired = traces.issue(specification(), "fixture")
    damaged = traces.issue(specification(), "fixture")
    with psycopg.connect(python.database_url) as conn:
        conn.execute("UPDATE home.trace_credentials SET spec='{}' WHERE id=%s", (damaged["id"],))
    service = InferenceService(python)
    try:
        service.register(config(wire))
        inference = InferenceCredentials(service, python.tenant).issue(
            InferenceCredentialSpec.model_validate(policy(service)), "fixture"
        )
    finally:
        service.close()
    home_trace = TraceService(python).record(capture())
    space = WorkspaceDirectory(python).create(None, "Second")["id"]
    with psycopg.connect(python.database_url) as src, psycopg.connect(go.database_url) as dst:
        dst.execute("INSERT INTO control.workspaces VALUES (%s,'Second','second')", (space,))
        dst.execute("SELECT control.provision_workspace(%s)", (space.replace("-", "_"),))
        for kind in ("trace", "inference"):
            for suffix in ("credentials", "credential_events"):
                table = sql.Identifier("home", kind + "_" + suffix)
                with src.cursor().copy(sql.SQL("COPY {} TO STDOUT").format(table)) as source:
                    with dst.cursor().copy(sql.SQL("COPY {} FROM STDIN").format(table)) as dest:
                        for block in source:
                            dest.write(block)
            # COPY preserves both identity columns without advancing their sequences.
            events = "home." + kind + "_credential_events"
            for column in ("seq", "rowid"):
                dst.execute(
                    sql.SQL(
                        "SELECT setval(pg_get_serial_sequence(%s, %s), max({})) FROM {}"
                    ).format(
                        sql.Identifier(column), sql.Identifier("home", kind + "_credential_events")
                    ),
                    (events, column),
                )
    with TestClient(create_app(python)) as reference, go_client(operator, go, False) as candidate:

        def check(method, path, token, status, **kwargs):
            headers = {"Authorization": "Bearer " + token} if token else {}
            paired(reference, candidate, python, go, method, path, headers, status, **kwargs)

        check("GET", "/livez", None, 401)
        check("GET", "/v1/session", None, 401)
        check("GET", "/w/" + space + "/v1/session", settings.token, 200)
        child = "/w/" + space + "/v1/traces"
        check("GET", child, settings.token, 200)
        check("GET", child + "/" + home_trace["id"], settings.token, 404)
        for key in (expired, damaged):
            check("GET", "/v1/trace-credentials/self", key["token"], 401)
        check("GET", "/v1/session", settings.token, 200)
        check("GET", "/v1/session", "bad", 401)
        check("POST", "/v1/trace-outcomes", trace["token"], 403)
        for record, path in [
            (trace, "/v1/trace-credentials"),
            (inference, "/v1/inference/credentials"),
        ]:
            token = record["token"]
            revoke = path + "/" + record["id"] + "/revoke"
            check("GET", "/v1/session", token, 403)
            check("GET", "/v1/traces", token, 403)
            check("GET", "/v1/traces/" + home_trace["id"], token, 403)
            check("GET", "/w/" + space + path + "/self", token, 401)
            check("POST", revoke, token, 403)
            check("GET", path + "/self", token, 200)
            check("POST", revoke, settings.token, 200, revoke=True)
            check("POST", revoke, settings.token, 200)
            check("GET", path + "/self", token, 401)


# What two separate runs of the same request cannot share.
CHAT_VOLATILE = {
    "started_at",
    "finished_at",
    "elapsed_ms",
    "service_ms",
    "time_to_first_token_ms",
    "created",
    "at",
    "created_at",
    "reserved_at",
    "updated_at",
    "last_used_at",
    "expires_at",
}
CHAT_ID = "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa"
CHAT_BODY = {"model": "test-model", "messages": [{"role": "user", "content": "private-prompt"}]}
CHAT_FAILURE = {
    "choices": [{"message": {"content": "secret-canary"}}],
    "usage": {"prompt_tokens": -1},
}


def chat_effects(rows, scrub=None):
    result = Counter()
    for (schema, table, raw), count in rows.items():
        if schema == "file":
            result[schema, table, raw] += count
            continue
        row = mask(json.loads(raw), CHAT_VOLATILE)
        if scrub:
            row = scrub(table, row)
        result[schema, table, json.dumps(row, sort_keys=True)] += count
    return result


def chat_observe(client, settings, wire, body, headers, scrub=None):
    before, sent = snapshot(settings), len(wire["requests"])
    response = client.post("/v1/chat/completions", content=body, headers=headers)
    after = snapshot(settings)
    kind = response.headers.get("content-type", "")
    return {
        "status": response.status_code,
        "request_id": response.headers.get("x-faraday-request-id"),
        "retry_after": response.headers.get("retry-after"),
        "body": mask(response.json(), CHAT_VOLATILE) if "json" in kind else response.content,
        "added": chat_effects(after - before, scrub),
        "removed": chat_effects(before - after, scrub),
        # What the provider saw: destination, credential and request body.
        "upstream": [
            (path, request, auth, dict(h).get("Accept-Encoding"))
            for (path, request, auth), h in zip(
                wire["requests"][sent:], wire["headers"][sent:], strict=True
            )
        ],
    }


def same_chat(expected, actual, label):
    if expected["request_id"] is None:
        # Only the request's own ID is named by Python; Go adds its own to every response.
        assert re.fullmatch("[0-9a-f]{32}", actual["request_id"]), label
        actual = {**actual, "request_id": None}
    for key in expected:
        assert expected[key] == actual[key], (label, key)


UNKNOWN_MODEL = {**CHAT_BODY, "model": "missing-model"}
CHAT_SCENARIOS = {
    "success": ({}, [CHAT_BODY]),
    "cache usage details": (
        {
            "payload": {
                "choices": [{"message": {"content": "x"}, "finish_reason": "length"}],
                "usage": {
                    "prompt_tokens": 10,
                    "completion_tokens": 5,
                    "prompt_tokens_details": {"cached_tokens": 4},
                    "completion_tokens_details": {"reasoning_tokens": 2},
                },
            }
        },
        [CHAT_BODY],
    ),
    "provider error": ({"status": 500}, [CHAT_BODY]),
    "provider gateway timeout": ({"status": 504}, [CHAT_BODY]),
    "provider request timeout": ({"status": 408}, [CHAT_BODY]),
    "provider redirect": ({"status": 302}, [CHAT_BODY]),
    "invalid usage": ({"status": 200, "payload": CHAT_FAILURE}, [CHAT_BODY]),
    "no usage": ({"usage": {}}, [CHAT_BODY]),
    "partial usage": ({"usage": {"prompt_tokens": 10}}, [CHAT_BODY]),
    "no choices": ({"payload": {"choices": [], "usage": {}}}, [CHAT_BODY]),
    "not an object": ({"payload": ["x"]}, [CHAT_BODY]),
    "lifetime allowance": ({}, [CHAT_BODY, CHAT_BODY, CHAT_BODY]),
    "limits and names": (
        {},
        [
            UNKNOWN_MODEL,
            {**CHAT_BODY, "max_tokens": 65},
            {**CHAT_BODY, "messages": [{"role": "user", "content": "x" * 5000}]},
            {**CHAT_BODY, "max_tokens": 0},
            {"model": "test-model"},
            {**CHAT_BODY, "stream": "yes"},
        ],
    ),
}


@pytest.mark.parametrize("scenario", CHAT_SCENARIOS)
def test_chat_completion_parity(operator, settings, another_database, wire, scenario):
    changes, bodies = CHAT_SCENARIOS[scenario]
    python = replace(settings, data_dir=settings.data_dir / "python" / "artifacts")
    go = replace(
        settings, data_dir=settings.data_dir / "go" / "artifacts", database_url=another_database()
    )
    for side in (python, go):
        side.data_dir.mkdir(parents=True)
        db.database(side.database_url)
    for side in (go,):
        InferenceService(side).budgets.create(
            InferenceBudget(
                name="fixture-budget",
                project="fixture",
                max_usd="100",
                reserve_per_request_usd="0.01",
                max_concurrency=128,
                approval_ref="Synthetic tests only",
            )
        )
    for side in (python, go):
        service = InferenceService(side)
        try:
            service.register(config(wire))
        finally:
            service.close()
    wire.update(changes)
    headers = {
        "Authorization": "Bearer " + settings.token,
        "Content-Type": "application/json",
        "Idempotency-Key": CHAT_ID,
    }
    environ = {"INFERENCE_TEST_KEY": "credential-secret-canary"}
    with (
        TestClient(create_app(python)) as reference,
        go_client(operator, go, False, environ=environ) as candidate,
    ):
        for number, body in enumerate(bodies):
            # Every request needs its own id, the same on both sides.
            ids = {**headers, "Idempotency-Key": str(uuid4())}
            raw = json.dumps(body)
            expected = chat_observe(reference, python, wire, raw, ids)
            actual = chat_observe(candidate, go, wire, raw, ids)
            same_chat(expected, actual, (scenario, number))


def test_chat_completion_credential_and_request_rules(operator, settings, another_database, wire):
    python = replace(settings, data_dir=settings.data_dir / "python" / "artifacts")
    go = replace(
        settings, data_dir=settings.data_dir / "go" / "artifacts", database_url=another_database()
    )
    for side in (python, go):
        side.data_dir.mkdir(parents=True)
        db.database(side.database_url)
    InferenceService(go).budgets.create(
        InferenceBudget(
            name="fixture-budget",
            project="fixture",
            max_usd="100",
            reserve_per_request_usd="0.01",
            max_concurrency=128,
            approval_ref="Synthetic tests only",
        )
    )
    for side in (python, go):
        service = InferenceService(side)
        try:
            service.register(config(wire))
        finally:
            service.close()
    base = {"Authorization": "Bearer " + settings.token, "Content-Type": "application/json"}
    body = json.dumps(CHAT_BODY)
    cases = [
        ("bad idempotency key", {"Idempotency-Key": "nope"}, body),
        ("bad alias digest", {"X-Faraday-Alias-Digest": "zz"}, body),
        ("alias digest on a direct name", {"X-Faraday-Alias-Digest": "a" * 64}, body),
        ("queue seconds too large", {"X-Faraday-Queue-Seconds": "16"}, body),
        ("queue seconds not a number", {"X-Faraday-Queue-Seconds": "x"}, body),
        (
            "queue with stream",
            {"X-Faraday-Queue-Seconds": "3"},
            json.dumps({**CHAT_BODY, "stream": True}),
        ),
        ("one provider header", {"X-Faraday-Provider": "openai"}, body),
        (
            "mismatched key",
            {"X-Faraday-Provider": "openai", "X-Faraday-Provider-Key": "sk-ant-x"},
            body,
        ),
        (
            "key on a custom endpoint",
            {"X-Faraday-Provider": "openai", "X-Faraday-Provider-Key": "sk-proj-x"},
            body,
        ),
        ("not json", {}, "{"),
        ("empty body", {}, ""),
        ("array body", {}, "[]"),
        (
            "oversized body",
            {},
            json.dumps({**CHAT_BODY, "messages": [{"role": "user", "content": "x" * 2_097_152}]}),
        ),
    ]
    with (
        TestClient(create_app(python)) as reference,
        go_client(
            operator, go, False, environ={"INFERENCE_TEST_KEY": "credential-secret-canary"}
        ) as candidate,
    ):
        for label, extra, raw in cases:
            headers = {**base, **extra}
            expected = chat_observe(reference, python, wire, raw, headers)
            actual = chat_observe(candidate, go, wire, raw, headers)
            same_chat(expected, actual, label)
    assert not wire["requests"]


def sse_chunk(delta, finish=None):
    return json.dumps(
        {
            "id": "c",
            "object": "chat.completion.chunk",
            "model": "model-under-test",
            "choices": [{"index": 0, "delta": delta, "finish_reason": finish}],
        }
    )


SSE_USAGE = json.dumps(
    {"id": "c", "choices": [], "usage": {"prompt_tokens": 10, "completion_tokens": 5}}
)
STREAM_SCENARIOS = {
    "complete": (
        200,
        "text/event-stream",
        [
            sse_chunk({"content": "he"}),
            sse_chunk({"content": "llo"}),
            sse_chunk({}, "stop"),
            SSE_USAGE,
            "[DONE]",
        ],
        False,
    ),
    "complete with usage chunk": (
        200,
        "text/event-stream",
        [sse_chunk({"content": "he"}), sse_chunk({}, "stop"), SSE_USAGE, "[DONE]"],
        True,
    ),
    "no usage reported": (
        200,
        "text/event-stream",
        [sse_chunk({"content": "he"}), sse_chunk({}, "stop"), "[DONE]"],
        False,
    ),
    "usage requested but missing": (
        200,
        "text/event-stream",
        [sse_chunk({"content": "he"}), sse_chunk({}, "stop"), "[DONE]"],
        True,
    ),
    "truncated": (200, "text/event-stream", [sse_chunk({"content": "he"})], False),
    "no finish reason": (200, "text/event-stream", [sse_chunk({"content": "he"}), "[DONE]"], False),
    "malformed event": (200, "text/event-stream", ["{nope"], False),
    "tool call delta": (
        200,
        "text/event-stream",
        [sse_chunk({"tool_calls": [{"index": 0}]})],
        False,
    ),
    "two choices": (200, "text/event-stream", [json.dumps({"choices": [{}, {}]})], False),
    "provider error": (500, "application/json", ["{}"], False),
    "wrong content type": (200, "application/json", ["{}"], False),
}


@pytest.mark.parametrize("scenario", STREAM_SCENARIOS)
def test_chat_stream_parity(operator, settings, another_database, wire, scenario):
    status, kind, events, usage = STREAM_SCENARIOS[scenario]

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *_):
            pass

        def do_POST(self):
            self.rfile.read(int(self.headers["Content-Length"]))
            self.send_response(status)
            self.send_header("Content-Type", kind)
            self.end_headers()
            for event in events:
                self.wfile.write(b"data: " + event.encode() + b"\n\n")

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    Thread(target=server.serve_forever, daemon=True).start()
    wire["url"] = f"http://127.0.0.1:{server.server_port}/v1"
    python = replace(settings, data_dir=settings.data_dir / "python" / "artifacts")
    go = replace(
        settings, data_dir=settings.data_dir / "go" / "artifacts", database_url=another_database()
    )
    for side in (python, go):
        side.data_dir.mkdir(parents=True)
        db.database(side.database_url)
    InferenceService(go).budgets.create(
        InferenceBudget(
            name="fixture-budget",
            project="fixture",
            max_usd="100",
            reserve_per_request_usd="0.01",
            max_concurrency=128,
            approval_ref="Synthetic tests only",
        )
    )
    for side in (python, go):
        service = InferenceService(side)
        try:
            service.register(config(wire))
        finally:
            service.close()
    request = {**CHAT_BODY, "stream": True}
    if usage:
        request["stream_options"] = {"include_usage": True}
    environ = {"INFERENCE_TEST_KEY": "credential-secret-canary"}

    def streamed(client, side):
        before = snapshot(side)
        identifier = "bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbbb"
        headers = {
            "Authorization": "Bearer " + settings.token,
            "Content-Type": "application/json",
            "Idempotency-Key": identifier,
        }
        response = client.post("/v1/chat/completions", content=json.dumps(request), headers=headers)
        # The producer settles after its last event is queued; wait for it.
        deadline = time.monotonic() + 10
        while True:
            after = snapshot(side)
            pending = [row for row in after - before if '"status": "pending"' in row[2]]
            if not pending and time.monotonic() > deadline - 9.5 or time.monotonic() > deadline:
                break
            time.sleep(0.05)
        lines = [line for line in response.text.split("\n\n") if line]
        parsed = []
        for line in lines:
            assert line.startswith("data: ") or line.startswith(": "), line
            if line == "data: [DONE]":
                parsed.append("[DONE]")
            elif line.startswith("data: "):
                parsed.append(mask(json.loads(line[6:]), CHAT_VOLATILE))
        return {
            "status": response.status_code,
            "headers": {
                key: response.headers.get(key)
                for key in ("content-type", "cache-control", "x-accel-buffering")
            },
            "id": response.headers.get("x-faraday-request-id"),
            "events": parsed,
            "added": chat_effects(after - before),
            "removed": chat_effects(before - after),
        }

    try:
        with (
            TestClient(create_app(python)) as reference,
            go_client(operator, go, False, environ=environ) as candidate,
        ):
            expected = streamed(reference, python)
            actual = streamed(candidate, go)
    finally:
        server.shutdown()
        server.server_close()
    for key in expected:
        assert expected[key] == actual[key], (scenario, key)


def get_observe(client, settings, path, headers):
    before = snapshot(settings)
    response = client.get(path, headers=headers)
    after = snapshot(settings)
    kind = response.headers.get("content-type", "")
    assert before == after, path
    return response.status_code, mask(response.json(), CHAT_VOLATILE) if "json" in kind else None


def test_inference_reads_and_applications(operator, settings, another_database, wire):
    python = replace(settings, data_dir=settings.data_dir / "python" / "artifacts")
    go = replace(
        settings, data_dir=settings.data_dir / "go" / "artifacts", database_url=another_database()
    )
    for side in (python, go):
        side.data_dir.mkdir(parents=True)
        db.database(side.database_url)
    InferenceService(go).budgets.create(
        InferenceBudget(
            name="fixture-budget",
            project="fixture",
            max_usd="100",
            reserve_per_request_usd="0.01",
            max_concurrency=128,
            approval_ref="Synthetic tests only",
        )
    )
    applications = {}
    for side in (python, go):
        service = InferenceService(side)
        try:
            service.register(config(wire, limits={"max_requests": 10, "max_output_tokens": 64}))
            service.register(config(wire, name="unbound", budget=None))
            service.register(config(wire, name="other-model"))
            applications[side] = InferenceCredentials(service, side.tenant).issue(
                InferenceCredentialSpec.model_validate(policy(service)), "fixture"
            )
        finally:
            service.close()
    operator_headers = {"Authorization": "Bearer " + settings.token}
    environ = {"INFERENCE_TEST_KEY": "credential-secret-canary"}
    with (
        TestClient(create_app(python)) as reference,
        go_client(operator, go, False, environ=environ) as candidate,
    ):
        ids = [str(uuid4()) for _ in range(3)]
        outcomes = []

        def application_rows(table, row):
            # Each side issued its own credential: keep only what the call changed.
            if table == "inference_credentials":
                return {"window_used": row["window_used"]}
            if table == "inference_credential_requests":
                return {"request_id": row["request_id"]}
            if table == "inference_requests" and "application_credential_id" in row["body"]:
                row["body"]["application_credential_id"] = "<credential>"
            return row

        for number, identifier in enumerate(ids):
            # The third call is made by the application credential, the others by the operator.
            for side, client in ((python, reference), (go, candidate)):
                token = applications[side]["token"] if number == 2 else settings.token
                headers = {
                    "Authorization": "Bearer " + token,
                    "Content-Type": "application/json",
                    "Idempotency-Key": identifier,
                }
                outcomes.append(
                    chat_observe(
                        client, side, wire, json.dumps(CHAT_BODY), headers, application_rows
                    )
                )
            same_chat(outcomes[-2], outcomes[-1], number)
            assert outcomes[-2]["status"] == 200
        paths = [
            "/v1/inference/endpoints",
            "/v1/inference/endpoints/test-model",
            "/v1/inference/endpoints/unbound",
            "/v1/inference/endpoints/missing",
            "/v1/inference/endpoints/Bad_Name",
            "/v1/inference/requests",
            *["/v1/inference/requests/" + identifier for identifier in ids],
            "/v1/inference/requests/" + str(uuid4()),
            "/v1/inference/requests/not-a-uuid",
        ]

        def anonymous(result, side):
            text = json.dumps(result, sort_keys=True)
            return text.replace(applications[side]["id"], "<credential>")

        for path in paths:
            expected = get_observe(reference, python, path, operator_headers)
            actual = get_observe(candidate, go, path, operator_headers)
            assert anonymous(expected, python) == anonymous(actual, go), path
        # The application reads its own request and nothing else about inference.
        for path in [
            "/v1/inference/requests/" + ids[2],
            "/v1/inference/requests/" + ids[0],
            "/v1/inference/endpoints",
            "/v1/inference/endpoints/test-model",
            "/v1/inference/requests",
            "/v1/inference/credentials/self",
        ]:
            expected = get_observe(
                reference,
                python,
                path,
                {"Authorization": "Bearer " + applications[python]["token"]},
            )
            actual = get_observe(
                candidate, go, path, {"Authorization": "Bearer " + applications[go]["token"]}
            )
            expected_body = json.dumps(expected[1], sort_keys=True).replace(
                applications[python]["id"], "<id>"
            )
            actual_body = json.dumps(actual[1], sort_keys=True).replace(
                applications[go]["id"], "<id>"
            )
            assert (expected[0], expected_body) == (actual[0], actual_body), path
        # Binding is one-time and checked before it changes anything.
        for target, body, status in [
            ("unbound", {"budget": "fixture-budget"}, 200),
            ("unbound", {"budget": "fixture-budget"}, 409),
            ("missing", {"budget": "fixture-budget"}, 404),
            ("test-model", {"budget": "nobudget"}, 404),
            ("other-model", {}, 422),
            ("other-model", {"budget": "A"}, 422),
            ("other-model", {"budget": "fixture-budget", "x": 1}, 422),
        ]:
            before = (snapshot(python), snapshot(go))
            outcomes = []
            for client in (reference, candidate):
                response = client.post(
                    "/v1/inference/endpoints/" + target + "/budget",
                    json=body,
                    headers=operator_headers,
                )
                outcomes.append((response.status_code, mask(response.json(), CHAT_VOLATILE)))
            assert outcomes[0] == outcomes[1], (target, body)
            assert outcomes[0][0] == status, (target, body, outcomes[0])
            if status != 200:
                assert (snapshot(python), snapshot(go)) == before, (target, body)
    assert len(wire["requests"]) == 6


def test_company_contract(operator, access, another_database):
    settings, sign, _, _ = access
    python = replace(settings, data_dir=settings.data_dir / "python" / "artifacts")
    go = replace(
        settings, data_dir=settings.data_dir / "go" / "artifacts", database_url=another_database()
    )
    for side in (python, go):
        side.data_dir.mkdir(parents=True)
        directory = WorkspaceDirectory(side)
        with psycopg.connect(side.database_url) as conn:
            conn.execute(
                """INSERT INTO control.workspace_members VALUES
                (%s,'home','viewer@example.com','fixture','viewer','active',NULL,0)""",
                (directory.realm,),
            )
    issuer = "https://test-company.cloudflareaccess.com/cdn-cgi/access/certs"
    key = json.load(urllib.request.build_opener().open(urllib.request.Request(issuer), 5))["keys"][
        0
    ]
    with (
        TestClient(create_app(python)) as reference,
        go_client(operator, go, False, json.dumps(key)) as candidate,
    ):

        def check(method, path, status, **headers):
            paired(reference, candidate, python, go, method, path, headers, status)

        session = "/v1/session"
        assertion = "Cf-Access-Jwt-Assertion"
        valid = {assertion: sign()}
        check("GET", session, 200, **valid)
        check("GET", "/v1/traces", 200, **{assertion: sign(email="viewer@example.com")})
        other = rsa.generate_private_key(public_exponent=65537, key_size=2048)
        for bad in (sign(aud="wrong"), sign(key=other), sign(exp=1), sign(missing=["nbf"])):
            check("GET", session, 401, **{assertion: bad})
        check("GET", session, 401, **{"Cf-Access-Authenticated-User-Email": "operator@example.com"})
        check("GET", session, 401, **valid, Authorization="Basic invalid")
        check("GET", session, 403, **valid, Origin="https://other.example.com")
        check("GET", session, 403, **{assertion: sign(email="unknown@example.com")})
        check("POST", "/v1/trace-credentials", 403, **valid)
        check(
            "POST",
            "/v1/trace-credentials",
            403,
            **{
                assertion: sign(email="viewer@example.com"),
                "Origin": settings.studio_origin,
                "X-Faraday-CSRF": "1",
            },
        )


def test_go_issued_credentials_round_trip(operator, settings, wire, tmp_path):
    """Python must verify Go's stored policies, one-time tokens and event history."""
    settings = replace(settings, data_dir=tmp_path / "artifacts")
    settings.data_dir.mkdir(parents=True, exist_ok=True)
    traces = TraceCredentials(settings)
    service = InferenceService(settings)
    try:
        service.register(config(wire))
        applications = InferenceCredentials(service, settings.tenant)
        headers = {"Authorization": "Bearer " + settings.token}
        with go_client(operator, settings, False) as client:
            for path, body, reader in [
                ("/v1/trace-credentials", specification().model_dump(mode="json"), traces),
                ("/v1/inference/credentials", policy(service), applications),
            ]:
                response = client.post(path, headers=headers, json=body)
                assert response.status_code == 201, response.text
                issued = response.json()
                token = issued.pop("token")
                assert str(reader.identify(token)) == issued["id"]
                assert client.post(path, headers=headers, json=body).status_code == 409
                detail = path + "/" + issued["id"]
                assert client.get(detail, headers=headers).json() == reader.get(issued["id"])
                assert client.get(path, headers=headers).json() == reader.list()
                assert reader.list()["items"] == [issued]
                for _ in range(2):
                    assert client.post(detail + "/revoke", headers=headers).status_code == 200
                assert reader.get(issued["id"])["status"] == "revoked"
                assert len(reader.get(issued["id"])["events"]) == 2
    finally:
        service.close()


def test_go_workspace_directory_round_trip(operator, access, tmp_path):
    settings, sign, _, _ = access
    settings = replace(settings, data_dir=tmp_path / "artifacts")
    settings.data_dir.mkdir(parents=True, exist_ok=True)
    db.database(settings.database_url)
    issuer = "https://test-company.cloudflareaccess.com/cdn-cgi/access/certs"
    key = json.load(urllib.request.build_opener().open(urllib.request.Request(issuer), 5))["keys"][
        0
    ]
    owner = "operator@example.com"
    guest = "guest@example.com"

    def headers(email):
        return {
            "Cf-Access-Jwt-Assertion": sign(email=email),
            "Origin": settings.studio_origin,
            "X-Faraday-CSRF": "1",
        }

    root = "/v1/workspaces"
    with go_client(operator, settings, False, json.dumps(key)) as client:
        directory = WorkspaceDirectory(settings)
        result = client.post(root, headers=headers(owner), json={"name": "  Document    Lab "})
        assert result.status_code == 201
        assert result.json()["name"] == "Document Lab"
        space = result.json()["id"]
        path = f"{root}/{space}"
        invite = client.post(
            path + "/invitations", headers=headers(owner), json={"email": guest, "role": "viewer"}
        )
        assert invite.status_code == 201
        identifier = invite.json()["id"]
        assert client.get(root, headers=headers(guest)).json() == directory.listing(guest)
        directory.accept(space, guest, identifier)
        members = path + "/members"
        assert client.get(members, headers=headers(owner)).json() == directory.members(space, owner)
        member = members + "/" + identifier
        assert (
            client.patch(member, headers=headers(owner), json={"role": "admin"}).status_code == 200
        )
        assert directory.membership(space, guest) == ("admin", identifier)
        assert client.delete(member, headers=headers(owner)).status_code == 200
        assert directory.membership(space, guest) == (None, None)
        assert client.get(root, headers=headers(guest)).status_code == 403


def test_root_schema_contract(operator, settings, another_database):
    root = replace(settings, database_schema="tmp_0123456789abcdef")
    python = replace(root, data_dir=root.data_dir / "python" / "artifacts")
    go = replace(root, data_dir=root.data_dir / "go" / "artifacts", database_url=another_database())
    spec = specification()
    issued = datetime.now(UTC).isoformat()
    for side in (python, go):
        side.data_dir.mkdir(parents=True)
        db.database(side.database_url)
        with psycopg.connect(side.database_url) as conn:
            conn.execute("SELECT control.provision_workspace(%s)", (side.database_schema,))
        # Same ID, distinct secrets. Only the configured root may change.
        with (
            patch("faraday_compute.trace_credentials.now", return_value=issued),
            patch(
                "faraday_compute.trace_credentials.secrets.token_urlsafe",
                side_effect=["a" * 43, "b" * 43],
            ),
        ):
            home = TraceCredentials(replace(side, database_schema="home")).issue(spec, "fixture")
            record = TraceCredentials(side).issue(spec, "fixture")
    with TestClient(create_app(python)) as reference, go_client(operator, go, False) as candidate:
        args = reference, candidate, python, go
        headers = {"Authorization": "Bearer " + record["token"]}
        home_headers = {"Authorization": "Bearer " + home["token"]}
        paired(*args, "GET", "/v1/trace-credentials/self", home_headers, 401)
        paired(*args, "GET", "/v1/trace-credentials/self", headers, 200)
        path = "/v1/trace-credentials/" + record["id"] + "/revoke"
        paired(*args, "POST", path, {"Authorization": "Bearer " + settings.token}, 200, revoke=True)
        paired(*args, "GET", "/v1/trace-credentials/self", headers, 401)


def test_trace_reads(operator, settings, another_database):
    python = replace(settings, data_dir=settings.data_dir / "python" / "artifacts")
    go = replace(
        settings, data_dir=settings.data_dir / "go" / "artifacts", database_url=another_database()
    )
    for side in (python, go):
        side.data_dir.mkdir(parents=True)
        db.database(side.database_url)
    headers = {"Authorization": "Bearer " + settings.token}
    with TestClient(create_app(python)) as reference, go_client(operator, go, False) as candidate:

        def check(suffix="", status=200):
            paired(reference, candidate, python, go, "GET", "/v1/traces" + suffix, headers, status)

        check()
        check("/00000000-0000-0000-0000-000000000000", 404)
        check("/bad", 422)
        for cursor in ("-1", "abc", "1;2", "9223372036854775808"):
            check("?after=" + cursor, 422)
        service = TraceService(python)
        data = capture()
        data.content.input = "Unicode\u2028separator and literal \\u2029"
        data.consent.fields.append("outcomes")
        parent = service.record(data)
        service.outcomes.record(observation(data))
        approved = service.record(capture())
        service.review(approved["id"], review(approved))
        service.export(selection(approved))
        revoked = service.record(capture())
        service.revoke(revoked["id"], withdraw(revoked))
        damaged = service.record(capture())
        with service.store.connection() as conn:
            comparison_traces.register_requests(
                conn,
                {"run_id": parent["id"], "split": "test", "environment_id": "a" * 64},
                [str(data.trace_id)],
            )
        with psycopg.connect(python.database_url) as src, psycopg.connect(go.database_url) as dst:
            src.execute("UPDATE home.traces SET body='{}' WHERE id=%s", (damaged["id"],))
            for name in (
                "traces",
                "trace_events",
                "trace_exports",
                "trace_outcomes",
                "comparison_trace_sources",
            ):
                table = sql.Identifier("home", name)
                with src.cursor().copy(sql.SQL("COPY {} TO STDOUT").format(table)) as source:
                    with dst.cursor().copy(sql.SQL("COPY {} FROM STDIN").format(table)) as dest:
                        for block in source:
                            dest.write(block)
        check()
        check("?after=3")
        for record in (parent, approved, revoked):
            check("/" + record["id"])
        check("/" + damaged["id"], 409)

        # Exercise a full page, including the damaged row, and its continuation.
        for side in (python, go):
            with psycopg.connect(side.database_url) as conn:
                conn.execute(
                    """
                    INSERT INTO home.traces
                    SELECT n::text,project,n::text,digest,status,created_at,expires_at,
                           body,review,redactions,n
                    FROM home.traces CROSS JOIN generate_series(5,101) n WHERE id=%s
                """,
                    (parent["id"],),
                )
        check()
        check("?after=2")

        # Each operator generates its own retention timestamp and event sequence.
        for side, client in ((python, reference), (go, candidate)):
            with psycopg.connect(side.database_url) as conn:
                conn.execute(
                    "UPDATE home.traces SET expires_at='2000' WHERE id=%s", (parent["id"],)
                )
                conn.execute("SELECT setval('home.trace_events_seq_seq', 1000)")
                conn.execute("SELECT setval('home.trace_events_rowid_seq', 1000)")
            response = client.get("/v1/traces/" + parent["id"], headers=headers)
            assert response.status_code == 200, response.text
            record = response.json()
            assert record["status"] == "expired"
            assert record["body"]["content"] is record["body"]["consent"] is None
            assert not record["outcomes"]["items"]
            assert record["events"][-1]["action"] == "expired"
            with psycopg.connect(side.database_url) as conn:
                assert conn.execute("SELECT body FROM home.trace_outcomes").fetchone() == (None,)


# --- Trace and outcome ingestion -------------------------------------------------

STAMP = re.compile(r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d(\.\d+)?\+00:00")
WINDOW = re.compile(r"\d{4}-\d\d-\d\dT\d\d:\d\d")
OUTCOME_DIGEST = re.compile(r'("outcome_digest": ")[0-9a-f]{64}')


def copy_tables(source, target, names):
    with psycopg.connect(source) as src, psycopg.connect(target) as dst:
        for name in names:
            table = sql.Identifier("home", name)
            with src.cursor().copy(sql.SQL("COPY {} TO STDOUT").format(table)) as out:
                with dst.cursor().copy(sql.SQL("COPY {} FROM STDIN").format(table)) as into:
                    for block in out:
                        into.write(block)


def trace_ids(settings):
    """Number each side's records by insertion order; the UUIDs are generated per side."""
    found = {}
    with psycopg.connect(settings.database_url) as conn:
        schemas = [
            r[0] for r in conn.execute("SELECT schemaname FROM pg_tables WHERE tablename='traces'")
        ]
        for schema in sorted(schemas):
            query = sql.SQL("SELECT id FROM {} ORDER BY rowid").format(
                sql.Identifier(schema, "traces")
            )
            for number, (identifier,) in enumerate(conn.execute(query), 1):
                found[identifier] = f"<{schema} trace {number}>"
    return found


def scrub(value, ids, key=None):
    """Replace values each operator generates itself: record IDs and clock readings."""
    if isinstance(value, str):
        if value in ids:
            return ids[value]
        if STAMP.fullmatch(value):
            return "<time>"
        if key == "window" and WINDOW.fullmatch(value):
            return "<window>"
        for identifier, label in ids.items():
            value = value.replace(identifier, label)
        return OUTCOME_DIGEST.sub(r"\1<digest>", value)
    if isinstance(value, list):
        return [scrub(item, ids) for item in value]
    if isinstance(value, dict):
        # An outcome digest covers the generated record ID and creation time.
        digest = "digest" in value and ("trace_record_id" in value or "supersedes" in value)
        return {
            k: "<digest>" if digest and k == "digest" else scrub(v, ids, k)
            for k, v in value.items()
        }
    return value


def scrubbed(result, ids):
    rows = {}
    for field in ("added", "removed"):
        counted = Counter()
        for (schema, table, raw), count in result[field].items():
            counted[schema, table, json.dumps(scrub(json.loads(raw), ids), sort_keys=True)] += count
        rows[field] = counted
    return {**result, **rows, "body": scrub(result["body"], ids)}


class Ingest:
    """Send each request to the Python reference and to Go, then compare every effect."""

    def __init__(self, reference, candidate, python, go):
        self.reference, self.candidate, self.python, self.go = reference, candidate, python, go
        self.python_token = python.token

    def post(self, path, payload, token, status, *, raw=None, expect=None):
        body = raw if raw is not None else json.dumps(payload).encode()
        headers = {"Content-Type": "application/json"}
        if token:
            headers["Authorization"] = "Bearer " + token
        expected = observe(self.reference, self.python, "POST", path, content=body, headers=headers)
        actual = observe(self.candidate, self.go, "POST", path, content=body, headers=headers)
        assert expected["status"] == status, (path, expected["status"], expected["body"])
        expected = scrubbed(expected, trace_ids(self.python))
        actual = scrubbed(actual, trace_ids(self.go))
        compare(expected, actual)
        if expect:
            for key, value in expect.items():
                assert expected["body"].get(key) == value, (key, expected["body"])
        return expected


def fresh_pair(settings, another_database):
    python = replace(settings, data_dir=settings.data_dir / "python" / "artifacts")
    go = replace(
        settings, data_dir=settings.data_dir / "go" / "artifacts", database_url=another_database()
    )
    for side in (python, go):
        side.data_dir.mkdir(parents=True)
        db.database(side.database_url)
        # Python claims the trace state for its tenant at startup; Go claims it on first write.
        TraceService(side)
    return python, go


def synced_credential(python, data, **limits):
    return credential(TraceService(python), data, **limits)


def sync_credentials(python, go):
    copy_tables(
        python.database_url, go.database_url, ["trace_credentials", "trace_credential_events"]
    )
    # COPY keeps identity values without advancing their sequences.
    with psycopg.connect(go.database_url) as conn:
        for column in ("seq", "rowid"):
            conn.execute(
                "SELECT setval(pg_get_serial_sequence('home.trace_credential_events', %s), "
                "max(" + column + ")) FROM home.trace_credential_events",
                (column,),
            )


def payload(data=None, **changes):
    value = (data or capture()).model_dump(mode="json")
    value["trace_id"] = str(uuid4())
    value.update(changes)
    return value


def test_trace_ingest(operator, settings, another_database):
    python, go = fresh_pair(settings, another_database)
    admin = settings.token
    with TestClient(create_app(python)) as reference, go_client(operator, go, False) as candidate:
        ingest = Ingest(reference, candidate, python, go)

        def post(body, status, token=admin, **kwargs):
            return ingest.post("/v1/traces", body, token, status, **kwargs)

        # Capture, byte-identical retries and conflicting reuse of a trace ID.
        first = payload(capture(trace_id=uuid4()))
        created = post(first, 201)
        assert created["body"]["status"] == "pending" and not created["removed"]
        retry = post(first, 201)
        assert not retry["added"] and retry["body"] == created["body"]
        post({**first, "content": {**first["content"], "output": "No"}}, 409)
        post(payload(capture(), project="other", consent=None, content=None), 201)  # metadata only
        for noisy in ({"workflow": "shipment-review"}, {"duration_ms": 1, "operation": "ship"}):
            post(payload(**noisy), 201)

        # Redaction, ASCII escaping, floats, and the exact stored body text.
        rich = payload()
        rich["content"] = {
            "input": (
                "  Ship to caf\u00e9 \U0001f600 \u2028 with token=abc123 and Bearer secret.value  "
            ),
            "output": "sk-" + "a" * 20 + "-",
            "calls": [
                {
                    "name": "erp.order",
                    "description": "Read",
                    "arguments": {"password": "hunter2", "n": [1, 2.50, 1e20, 1e-7, True, None]},
                    "result": {
                        "\u00e9": {"deep": ["api_key: abcdef"]},
                        "big": 12345678901234567890,
                    },
                }
            ],
        }
        post(rich, 201)
        post({**payload(), "client_redactions": 7}, 201)

        # Distributed context: parents link, a reused span with another capture conflicts.
        step = {"trace_id": "a" * 32, "span_id": "b" * 16, "parent_span_id": None, "sampled": True}
        post(payload(context=step, operation="root"), 201)
        post(payload(context={**step, "span_id": "c" * 16, "parent_span_id": "b" * 16}), 201)
        post(payload(context=step), 409)

        # Malformed requests are refused before any write.
        good = payload()
        text = json.dumps(good)
        for raw in (
            b"",
            b"[]",
            b"not json",
            b"\xff\xfe",
            text.replace("{", '{"project": "x", "project": "y",', 1).encode(),
            text.replace('"duration_ms": null', '"duration_ms": NaN').encode(),
            (text[:-1] + ', "extra": 1}').encode(),
        ):
            post(None, 422, raw=raw)
        bad = [
            {"project": "Upper"},
            {"trace_id": "nope"},
            {"trace_id": " " + good["trace_id"]},
            {"evidence_kind": "real"},
            {"source_kind": None},
            {"outcome": " error"},
            {"duration_ms": -1},
            {"duration_ms": 5.5},
            {"input_tokens": 10**12},
            {"client_redactions": "x"},
            {"source_ref": "   "},
            {"context": {"trace_id": "0" * 32, "span_id": "b" * 16}},
            {"context": {"trace_id": "a" * 32, "span_id": "b" * 16, "sampled": 1}},
            {"context": {**step, "parent_span_id": step["span_id"]}},
            {"content": {"input": "x"}, "consent": None},
            {"content": {}},
            {"content": {"calls": [{"name": "a", "description": "d", "arguments": {}}]}},
            {"content": {"output": "y"}, "consent": {**good["consent"], "fields": ["input"]}},
            {"consent": {**good["consent"], "fields": ["input", "input"]}},
            {
                "consent": {
                    **good["consent"],
                    "policy": {**good["consent"]["policy"], "project": "q"},
                }
            },
            {
                "consent": {
                    **good["consent"],
                    "policy": {**good["consent"]["policy"], "principals": ["*"]},
                }
            },
            {"consent": {**good["consent"], "retention_days": 31}},
            {"source_ref": "Bearer abcdefghijkl"},
            {"consent": {**good["consent"], "redaction_ref": "password=hunter2"}},
            {
                "consent": {
                    **good["consent"],
                    "policy": {**good["consent"]["policy"], "tenant": "elsewhere"},
                }
            },
        ]
        for change in bad:
            post(payload(**change), 422)
        # The body is 64,000 bytes of UTF-8, but its stored ASCII-escaped form is far larger.
        escaped = payload()
        escaped["content"] = {"input": "é" * 16000, "output": "é" * 15900}
        escaped["consent"]["fields"] = ["input", "output"]
        raw = json.dumps(escaped, ensure_ascii=False).encode()
        assert len(raw) < 65_536
        post(None, 422, raw=raw)
        post(None, 413, raw=b" " * 65_537)


def authorized(token):
    return {"Authorization": "Bearer " + token}


def both(*sides, query, params=()):
    for side in sides:
        with psycopg.connect(side.database_url) as conn:
            conn.execute(query, params)


def outcome_payload(trace, **changes):
    value = {
        "outcome_id": str(uuid4()),
        "project": trace["project"],
        "trace_id": trace["trace_id"],
        "signal": "shipment-held",
        "value": "failure",
        "basis": "system_record",
        "observed_at": datetime.now(UTC).isoformat(),
        "evidence_ref": "synthetic:erp-event-42",
        "note": "Held for credit status.",
    }
    value.update(changes)
    return value


def test_scoped_ingest(operator, settings, another_database):
    python, go = fresh_pair(settings, another_database)
    data = capture()
    data.consent.fields.append("outcomes")
    data.consent.fields.sort()
    key = synced_credential(python, data)
    other_workload = synced_credential(python, capture(workflow="another-flow"))
    limited = synced_credential(python, data, max_records=1)
    slow = synced_credential(python, data, records_per_minute=1)
    revoked = synced_credential(python, data)
    expired = synced_credential(python, data)
    damaged = synced_credential(python, data)
    pinned = synced_credential(python, capture(model="approved", release="v1", code_revision="abc"))
    sync_credentials(python, go)
    both(
        python,
        go,
        query=(
            "UPDATE home.trace_credentials SET revoked_at='2026-01-01T00:00:00+00:00' WHERE id=%s"
        ),
        params=(revoked["id"],),
    )
    both(
        python,
        go,
        query=(
            "UPDATE home.trace_credentials SET expires_at='2000-01-01T00:00:00+00:00' WHERE id=%s"
        ),
        params=(expired["id"],),
    )
    both(
        python,
        go,
        query="UPDATE home.trace_credentials SET spec='{}' WHERE id=%s",
        params=(damaged["id"],),
    )
    # The clients run sequentially. Use one quota window even if their HTTP
    # requests straddle a real minute boundary. Only the Go test binary reads it.
    fixed = datetime.now(UTC).replace(second=59, microsecond=800000).isoformat()
    with (
        patch("faraday_compute.trace_credentials.now", return_value=fixed),
        TestClient(create_app(python)) as reference,
        go_client(operator, go, False, environ={"CONTRACT_TRACE_TIME": fixed}) as candidate,
    ):
        ingest = Ingest(reference, candidate, python, go)

        def post(token, body, status, path="/v1/traces", **kwargs):
            return ingest.post(path, body, token, status, **kwargs)

        base = data.model_dump(mode="json")
        mine = {**base, "trace_id": str(uuid4())}
        created = post(key["token"], mine, 201)
        # An ingestion credential only learns the receipt, never the stored record.
        assert set(created["body"]) == {"id", "trace_id", "status", "digest"}
        retry = post(key["token"], mine, 201)
        assert not retry["added"] and retry["body"] == created["body"]
        post(key["token"], {**mine, "duration_ms": 9}, 409)
        used = [r for r in created["added"] if r[1] == "trace_credentials"]
        assert len(used) == 1

        # The operator may repeat a credential's capture; another credential may not.
        full = post(settings.token, mine, 201)
        assert full["body"]["body"]["project"] == base["project"] and not full["added"]
        post(other_workload["token"], mine, 403)
        operator_trace = {**base, "trace_id": str(uuid4())}
        post(settings.token, operator_trace, 201)
        post(key["token"], operator_trace, 403)

        # Scope: workload and the approved capture policy; unpinned provenance is open.
        for change in (
            {"workflow": "different-flow"},
            {"evidence_kind": "customer"},
            {"source_kind": "code"},
            {"source_ref": "synthetic:elsewhere"},
            {"consent": {**base["consent"], "retention_days": 1}},
            {"consent": {**base["consent"], "fields": ["calls", "input", "output"]}},
        ):
            post(key["token"], {**base, "trace_id": str(uuid4()), **change}, 403)
        post(key["token"], {**base, "trace_id": str(uuid4()), "model": "any", "release": "v9"}, 201)
        post(
            key["token"], {**base, "trace_id": str(uuid4()), "consent": None, "content": None}, 201
        )
        post(
            key["token"],
            {
                **base,
                "trace_id": str(uuid4()),
                "project": "other",
                "consent": None,
                "content": None,
            },
            403,
        )

        # Pinned provenance must match exactly.
        approved = capture(model="approved", release="v1", code_revision="abc").model_dump(
            mode="json"
        )
        post(pinned["token"], {**approved, "trace_id": str(uuid4())}, 201)
        for change in (
            {"model": "other"},
            {"release": "v2"},
            {"code_revision": "def"},
            {"model": None},
        ):
            post(pinned["token"], {**approved, "trace_id": str(uuid4()), **change}, 403)

        # Capacity and rate are consumed once per new record, never by retries.
        first = {**base, "trace_id": str(uuid4())}
        post(limited["token"], first, 201)
        post(limited["token"], first, 201)
        post(limited["token"], {**base, "trace_id": str(uuid4())}, 409)
        post(slow["token"], {**base, "trace_id": str(uuid4())}, 201)
        limited_rate = post(slow["token"], {**base, "trace_id": str(uuid4())}, 429)
        assert ("retry-after", "1") in limited_rate["headers"]
        assert not limited_rate["added"] and not limited_rate["removed"]

        # Unusable credentials write nothing.
        for dead in (revoked, expired, damaged):
            denied = post(dead["token"], {**base, "trace_id": str(uuid4())}, 401)
            assert not denied["added"] and not denied["removed"]
        post("fct_" + "0" * 32 + "." + "A" * 43, {**base, "trace_id": str(uuid4())}, 401)
        post("not-a-token", {**base, "trace_id": str(uuid4())}, 401)

        # Revocation takes effect between requests and in later retries.
        revoke = "/v1/trace-credentials/" + key["id"] + "/revoke"
        post(settings.token, None, 200, path=revoke, raw=b"")
        post(key["token"], mine, 401)

        # A credential cannot use another route, and the operator route stays closed to it.
        post(limited["token"], None, 403, path="/v1/traces/example", raw=b"{}")


def test_outcome_ingest(operator, settings, another_database):
    python, go = fresh_pair(settings, another_database)
    data = capture()
    data.consent.fields.append("outcomes")
    data.consent.fields.sort()
    key = synced_credential(python, data)
    foreign = synced_credential(python, capture(workflow="another-flow"))
    sync_credentials(python, go)
    with TestClient(create_app(python)) as reference, go_client(operator, go, False) as candidate:
        ingest = Ingest(reference, candidate, python, go)

        def post(path, body, status, token=settings.token, **kwargs):
            return ingest.post(path, body, token, status, **kwargs)

        trace = payload(data)
        post("/v1/traces", trace, 201)
        plain = payload(capture(), consent=None, content=None)
        post("/v1/traces", plain, 201)
        denied = payload(capture(), trace_id=str(uuid4()))
        post("/v1/traces", denied, 201)

        outcome = outcome_payload(trace)
        post("/v1/trace-outcomes", outcome_payload(trace, trace_id=str(uuid4())), 404)
        receipt = post("/v1/trace-outcomes", outcome, 201)
        assert set(receipt["body"]) == {
            "id",
            "trace_record_id",
            "trace_digest",
            "digest",
            "created_at",
        }
        retried = post("/v1/trace-outcomes", outcome, 201)
        assert not retried["added"] and retried["body"] == receipt["body"]
        post("/v1/trace-outcomes", {**outcome, "value": "success"}, 409)
        post("/v1/trace-outcomes", outcome_payload(denied), 403)  # consent omits outcomes
        post("/v1/trace-outcomes", outcome_payload(plain), 403)

        # Corrections replace one outcome once, for the same signal.
        fix = outcome_payload(trace, value="success", supersedes=outcome["outcome_id"])
        post("/v1/trace-outcomes", fix, 201)
        post("/v1/trace-outcomes", outcome_payload(trace, supersedes=outcome["outcome_id"]), 409)
        post(
            "/v1/trace-outcomes",
            outcome_payload(trace, signal="other-signal", supersedes=fix["outcome_id"]),
            409,
        )
        post("/v1/trace-outcomes", outcome_payload(trace, supersedes=str(uuid4())), 409)

        # Timestamps accept pydantic's forms and are normalized to UTC.
        for observed in (
            "2026-12-24T20:00:00Z",
            "2026-12-24T22:00:00.5+02:00",
            "2026-12-24 20:00:00.123456789z",
            1766606400,
            1766606400.5,
            "1766606400",
            "2026-12-24T20:00+0400",
        ):
            post("/v1/trace-outcomes", outcome_payload(trace, observed_at=observed), 201)
        for observed in (
            "2026-12-24T20:00:00",
            "tomorrow",
            None,
            True,
            "2099-01-01T00:00:00Z",
            [1],
        ):
            post("/v1/trace-outcomes", outcome_payload(trace, observed_at=observed), 422)

        # Malformed input never writes.
        for raw in (b"", b"[]", b"{]", b'{"outcome_id": 1, "outcome_id": 2}'):
            post("/v1/trace-outcomes", None, 422, raw=raw)
        for change in (
            {"value": "maybe"},
            {"basis": "rumor"},
            {"signal": "Bad Signal"},
            {"outcome_id": "nope"},
            {"project": trace["project"].upper()},
            {"evidence_ref": ""},
            {"note": ""},
            {"note": 5},
            {"client_redactions": -1},
            {"extra": True},
            {"evidence_ref": "api_key=abcdef0123456789"},
        ):
            post("/v1/trace-outcomes", outcome_payload(trace, **change), 422)
        escaped = json.dumps(outcome_payload(trace, note="é" * 3900), ensure_ascii=False).encode()
        assert len(escaped) < 16_384
        post("/v1/trace-outcomes", None, 422, raw=escaped)
        post("/v1/trace-outcomes", None, 413, raw=b" " * 16_385)

        # A secret in the free-text note is redacted and counted, not rejected.
        stored = post(
            "/v1/trace-outcomes",
            outcome_payload(
                trace, note="Call with Bearer abcdef.ghi and password=hunter2", client_redactions=3
            ),
            201,
        )
        assert any("[REDACTED]" in row[2] for row in stored["added"])

        # A credential matching the workload may link evidence; others may not.
        by_key = outcome_payload(trace)
        post("/v1/trace-outcomes", by_key, 201, token=key["token"])
        post("/v1/trace-outcomes", by_key, 201, token=key["token"])
        post("/v1/trace-outcomes", outcome_payload(trace), 403, token=foreign["token"])
        post("/v1/trace-outcomes", outcome_payload(trace), 401, token="not-a-token")

        # Each trace keeps at most sixteen outcomes.
        full = payload(data)
        post("/v1/traces", full, 201)
        for _ in range(16):
            post("/v1/trace-outcomes", outcome_payload(full), 201)
        post("/v1/trace-outcomes", outcome_payload(full), 409)

        # Expired and withdrawn traces stop accepting evidence.
        for side in (python, go):
            service = TraceService(side)
            with psycopg.connect(side.database_url) as conn:
                other = conn.execute(
                    "SELECT id,digest FROM home.traces WHERE trace_id=%s", (trace["trace_id"],)
                ).fetchone()
            service.revoke(other[0], TraceRevocation(digest=other[1], reason="not_useful"))
        post("/v1/trace-outcomes", outcome_payload(trace), 409)
        both(
            python,
            go,
            query="UPDATE home.traces SET expires_at='2000-01-01T00:00:00+00:00' WHERE trace_id=%s",
            params=(full["trace_id"],),
        )
        post("/v1/trace-outcomes", outcome_payload(full), 409)

        # Python reads what Go wrote: digests, history and events still verify.
        service = TraceService(go)
        with psycopg.connect(go.database_url) as conn:
            records = [r[0] for r in conn.execute("SELECT id FROM home.traces")]
        for identifier in records:
            service.get(identifier)


class Tee:
    """Loopback proxy between an SDK and both operators.

    Every request reaches Python and Go in the same order. Faults happen after
    the operators have processed a request, as a real network would lose a reply.
    """

    def __init__(self, reference, candidate, faults=None):
        self.targets = (reference, candidate)
        self.faults = {path: list(actions) for path, actions in (faults or {}).items()}
        self.lock = Lock()
        self.exchanges = []
        self.mismatches = []
        tee = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def do_POST(self):
                body = self.rfile.read(int(self.headers.get("Content-Length", 0)))
                with tee.lock:
                    queue = tee.faults.get(self.path, [])
                    action = queue.pop(0) if queue else "ok"
                    if action == "unavailable":
                        tee.exchanges.append((self.path, action, None, None))
                        self.send_response(503)
                        self.send_header("Retry-After", "0")
                        self.send_header("Content-Length", "0")
                        self.end_headers()
                        return
                    replies = [
                        client.post(
                            self.path,
                            content=body,
                            headers={
                                "Authorization": self.headers["Authorization"],
                                "Content-Type": self.headers.get("Content-Type", ""),
                            },
                        )
                        for client in tee.targets
                    ]
                    tee.compare(self.path, replies)
                    tee.exchanges.append(
                        (self.path, action, replies[0].status_code, replies[1].status_code)
                    )
                    if action == "hangup":
                        self.connection.shutdown(socket.SHUT_RDWR)
                        self.close_connection = True
                        return
                    reply = replies[0]
                    self.send_response(503 if action == "lose" else reply.status_code)
                    for name in ("Content-Type", "Retry-After"):
                        if name in reply.headers and action != "lose":
                            self.send_header(name, reply.headers[name])
                    data = b"" if action == "lose" else reply.content
                    self.send_header("Content-Length", str(len(data)))
                    self.end_headers()
                    self.wfile.write(data)

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.thread = Thread(target=self.server.serve_forever, daemon=True)

    @property
    def url(self):
        return f"http://127.0.0.1:{self.server.server_address[1]}"

    def compare(self, path, replies):
        expected, actual = replies
        issues = []
        if expected.status_code != actual.status_code:
            issues.append(("status", expected.status_code, actual.status_code))
        for name in ("content-type", "retry-after"):
            if expected.headers.get(name) != actual.headers.get(name):
                issues.append((name, expected.headers.get(name), actual.headers.get(name)))
        left, right = expected.json(), actual.json()
        # Record IDs and creation times are each operator's own.
        generated = (
            {"id", "trace_record_id", "created_at", "digest"} if "outcomes" in path else {"id"}
        )
        for body in (left, right):
            for name in generated:
                body.pop(name, None)
        if left != right:
            issues.append(("body", left, right))
        if issues:
            self.mismatches.append((path, issues))

    def __enter__(self):
        self.thread.start()
        return self

    def __exit__(self, *exc):
        self.server.shutdown()
        self.server.server_close()


@contextmanager
def reference_server(settings):
    """Serve the Python operator on a loopback port so real SDKs can reach it."""
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        port = probe.getsockname()[1]
    server = uvicorn.Server(
        uvicorn.Config(create_app(settings), host="127.0.0.1", port=port, log_level="error")
    )
    thread = Thread(target=server.run, daemon=True)
    thread.start()
    deadline = time.monotonic() + 15
    while not server.started:
        if time.monotonic() > deadline:
            pytest.fail("Python reference server did not start")
        time.sleep(0.05)
    try:
        with httpx.Client(base_url=f"http://127.0.0.1:{port}", trust_env=False) as client:
            yield client
    finally:
        server.should_exit = True
        thread.join(10)


# Python's startup and retention worker write these; Go has no equivalent yet.
STARTUP_TABLES = {
    ("control", "workspaces"),
    ("home", "learning_owner"),
    ("home", "trace_retention_state"),
}


def database_state(settings):
    ids = trace_ids(settings)
    rows = Counter()
    for (schema, table, raw), count in snapshot(settings).items():
        if schema != "file" and (schema, table) not in STARTUP_TABLES:
            rows[schema, table, json.dumps(scrub(json.loads(raw), ids), sort_keys=True)] += count
    return rows


def workload(**changes):
    policy = capture(**changes).model_dump(
        mode="json",
        include={
            "project",
            "workflow",
            "evidence_kind",
            "source_kind",
            "source_ref",
            "code_revision",
            "model",
            "release",
            "consent",
        },
    )
    policy["consent"]["fields"] = ["calls", "input", "output", "outcomes"]
    return policy


def issue(service, policy, **limits):
    return service.credentials.issue(
        TraceCredentialSpec(request_id=uuid4(), name="sdk-service", capture=policy, **limits),
        "fixture",
    )


FAULTS = {
    "/v1/traces": ["unavailable", "lose", "hangup", "ok", "lose", "unavailable"],
    "/v1/trace-outcomes": ["lose", "unavailable"],
}


def test_sdk_ingest(operator, settings, another_database, monkeypatch):
    python, go = fresh_pair(settings, another_database)
    python_policy = workload()
    node_policy = workload(
        workflow="node-review", source_ref="synthetic:node-service", source_kind="code"
    )
    node_policy["code_revision"] = "fixture-revision"
    node_policy["project"] = python_policy["project"]
    service = TraceService(python)
    python_key = issue(service, python_policy)
    node_key = issue(service, node_policy)
    sync_credentials(python, go)
    monkeypatch.setenv("SDK_TRACE_TOKEN", python_key["token"])

    with reference_server(python) as reference, go_client(operator, go, False) as candidate:
        with Tee(reference, candidate, FAULTS) as tee:
            client = TraceClient(
                tee.url, token_env="SDK_TRACE_TOKEN", max_attempts=5, max_age_seconds=30
            )
            try:
                work = client.workload(**python_policy)
                recorded = []
                for order in ("SO-1042", "SO-1043"):
                    with work.trace() as scope:
                        scope.input(f"Can {order} ship? Authorization: Bearer private-canary")
                        scope.output("Yes, ship it")
                        scope.tool(
                            name="erp.get_order",
                            description="Read a recorded order",
                            arguments={"order_id": order, "price": 12.50},
                            result={"inventory_ready": True, "credit_hold": order.endswith("3")},
                        )
                        scope.usage(input_tokens=11, output_tokens=7)
                        recorded.append(scope.trace_id)
                assert client.flush(10)
                for number, trace_id in enumerate(recorded):
                    assert work.outcome(
                        trace_id=trace_id,
                        outcome_id=uuid4(),
                        signal="shipment-held",
                        value="failure" if number else "success",
                        basis="system_record",
                        evidence_ref="synthetic:erp-event-" + str(number),
                        note="Authorization: Bearer secret-note",
                    )
                # A correction supersedes one outcome; an outcome for an unseen trace is refused.
                work.outcome(
                    trace_id=recorded[0],
                    outcome_id=uuid4(),
                    signal="shipment-held",
                    value="inconclusive",
                    basis="human_feedback",
                    evidence_ref="synthetic:review",
                )
                work.outcome(
                    trace_id=uuid4(),
                    outcome_id=uuid4(),
                    signal="shipment-held",
                    value="success",
                    basis="system_record",
                    evidence_ref="synthetic:unseen",
                )
                assert client.flush(10)
            finally:
                client.close(10)
            stats = client.stats()

            # The Node exporter: its own workload, then Python's credential on that workload.
            def run_node(token, policy):
                env = {
                    **os.environ,
                    "SDK_BASE_URL": tee.url,
                    "SDK_TRACE_TOKEN": token,
                    "SDK_CAPTURE": json.dumps(policy),
                }
                done = subprocess.run(
                    ["node", "packages/telemetry-node/test/emit-spans.mjs"],
                    cwd=Path(__file__).resolve().parents[1],
                    env=env,
                    capture_output=True,
                    text=True,
                    timeout=120,
                    check=True,
                )
                return json.loads(done.stdout.splitlines()[-1])

            node_stats = run_node(node_key["token"], node_policy)
            tee.faults["/v1/traces"] = ["lose", "hangup"]
            second = run_node(node_key["token"], node_policy)
            wrong = run_node(python_key["token"], node_policy)

        assert not tee.mismatches, tee.mismatches
        statuses = Counter((path, action, ref, cand) for path, action, ref, cand in tee.exchanges)
        assert statuses[("/v1/traces", "lose", 201, 201)] >= 2, statuses
        assert statuses[("/v1/trace-outcomes", "lose", 201, 201)] >= 1, statuses
        assert statuses[("/v1/trace-outcomes", "ok", 404, 404)] >= 1, statuses
        assert statuses[("/v1/traces", "ok", 403, 403)] >= 1, statuses
        assert node_stats["delivered"] == 6 and stats["delivered"] >= 5, (node_stats, stats)
        assert second["delivered"] == 6 and wrong["delivery_failed"] >= 1, (second, wrong)

    expected, actual = database_state(python), database_state(go)
    assert expected == actual, (expected - actual, actual - expected)

    # Every credential was charged once per stored trace, not once per retry.
    with psycopg.connect(go.database_url) as conn:
        charged = dict(conn.execute("SELECT id, used FROM home.trace_credentials"))
        stored = conn.execute("SELECT count(*) FROM home.traces").fetchone()[0]
        outcomes = conn.execute("SELECT count(*) FROM home.trace_outcomes").fetchone()[0]
    # Python: two traces and three outcomes. Node: two runs of six distinct spans.
    assert charged[python_key["id"]] == 2 + 3 and charged[node_key["id"]] == 12, charged
    assert stored == 14 and outcomes == 3
    # The reference operator verifies every digest and link that Go wrote.
    service = TraceService(go)
    with psycopg.connect(go.database_url) as conn:
        for (identifier,) in conn.execute("SELECT id FROM home.traces").fetchall():
            record = service.get(identifier)
            assert record["status"] in {"pending", "metadata_only"}
    stored_text = "".join(row for _, _, row in actual)
    assert "private-canary" not in stored_text and "secret-note" not in stored_text


def test_concurrent_retries(operator, settings, another_database):
    """Overlapping retries of one ID store once and charge once; a burst obeys the rate limit."""
    python, go = fresh_pair(settings, another_database)
    data = capture()
    data.consent.fields.append("outcomes")
    data.consent.fields.sort()
    key = credential(TraceService(python), data)
    burst = credential(TraceService(python), data, records_per_minute=5)
    sync_credentials(python, go)
    with go_client(operator, go, False) as candidate:
        mine = payload(data)

        def send(token, body, path="/v1/traces"):
            return candidate.post(path, json=body, headers=authorized(token)).status_code

        with ThreadPoolExecutor(12) as pool:
            assert set(pool.map(lambda _: send(key["token"], mine), range(12))) == {201}
            outcome = outcome_payload(mine)
            assert set(
                pool.map(lambda _: send(key["token"], outcome, "/v1/trace-outcomes"), range(12))
            ) == {201}
            fresh = [payload(data) for _ in range(20)]
            codes = list(pool.map(lambda body: send(burst["token"], body), fresh))
        assert Counter(codes) == {201: 5, 429: 15}, codes
        with psycopg.connect(go.database_url) as conn:
            used = dict(conn.execute("SELECT id, used FROM home.trace_credentials"))
            assert conn.execute("SELECT count(*) FROM home.traces").fetchone()[0] == 6
            assert conn.execute("SELECT count(*) FROM home.trace_outcomes").fetchone()[0] == 1
            events = conn.execute(
                "SELECT action, count(*) FROM home.trace_events GROUP BY action"
            ).fetchall()
        assert used[key["id"]] == 2 and used[burst["id"]] == 5, used
        assert dict(events) == {"captured": 6, "outcome_recorded": 1}
    service = TraceService(go)
    with psycopg.connect(go.database_url) as conn:
        for (identifier,) in conn.execute("SELECT id FROM home.traces").fetchall():
            service.get(identifier)


def test_workspace_ingest(operator, settings, another_database):
    """A write lands in its own workspace only; a credential works only where it was issued."""
    python, go = fresh_pair(settings, another_database)
    space = WorkspaceDirectory(python).create(None, "Second")["id"]
    with psycopg.connect(go.database_url) as dst:
        dst.execute("INSERT INTO control.workspaces VALUES (%s,'Second','second')", (space,))
        schema = space.replace("-", "_")
        dst.execute("SELECT control.provision_workspace(%s)", (schema,))
        # Python claims a workspace's trace state when it provisions the workspace.
        dst.execute(
            sql.SQL("INSERT INTO {}.trace_owner(tenant) VALUES (%s)").format(
                sql.Identifier(schema)
            ),
            (space,),
        )
    key = credential(TraceService(python), capture())
    sync_credentials(python, go)
    with TestClient(create_app(python)) as reference, go_client(operator, go, False) as candidate:
        ingest = Ingest(reference, candidate, python, go)
        child = "/w/" + space
        body = payload(capture(tenant=space))
        stored = ingest.post(child + "/v1/traces", body, settings.token, 201)
        assert {schema for schema, *_ in stored["added"]} == {space.replace("-", "_")}
        ingest.post(child + "/v1/traces", payload(), settings.token, 422)  # another tenant's policy
        ingest.post(child + "/v1/trace-outcomes", outcome_payload(body), settings.token, 403)
        ingest.post(child + "/v1/trace-outcomes", outcome_payload(payload()), settings.token, 404)
        ingest.post("/w/ws-0000000000000000/v1/traces", body, settings.token, 404)
        ingest.post(child + "/v1/traces", payload(), key["token"], 401)
        ingest.post("/v1/traces", body, settings.token, 422)
        home = payload()
        ingest.post("/v1/traces", home, settings.token, 201)
        # The same trace ID may exist once in each workspace.
        ingest.post(
            child + "/v1/traces", {**body, "trace_id": home["trace_id"]}, settings.token, 201
        )


ODD = [
    None,
    "",
    " ",
    "x",
    " x ",
    "X",
    "é",
    "a\x7fb",
    "5",
    " 5 ",
    "5.0",
    "5_0",
    "1e2",
    "+5",
    "-1",
    "0",
    0,
    1,
    -1,
    5,
    1.0,
    1.5,
    1e20,
    2**63,
    2**64,
    10**30,
    True,
    False,
    [],
    {},
    [1],
    {"a": 1},
    "y" * 17000,
    "x" * 161,
    "x" * 1001,
    "\u2028x\u2028",
    "\x1fx\x1f",
    "\U0001f600",
    "12345678123456781234567812345678",
    "{12345678-1234-5678-1234-567812345678}",
    "urn:uuid:12345678-1234-5678-1234-567812345678",
    "12345678-1234-5678-1234-56781234567G",
    "2026-12-24T20:00:00Z",
    "2026-12-24T20:00:00",
    1766606400,
    "1766606400.5",
    "token=abc12345",
    "Bearer abcdef",
    "sk-abcdefghijkl-",
    "fct_" + "a" * 32 + "." + "b" * 43,
]


def walk(value, path=()):
    yield path
    if isinstance(value, dict):
        for key, item in value.items():
            yield from walk(item, (*path, key))
    elif isinstance(value, list):
        for index, item in enumerate(value):
            yield from walk(item, (*path, index))


def mutate(value, path, replacement, missing=False):
    value = json.loads(json.dumps(value))
    if not path:
        return replacement
    target = value
    for step in path[:-1]:
        target = target[step]
    if missing:
        target.pop(path[-1])
    else:
        target[path[-1]] = replacement
    return value


def differences(left, right, path=()):
    if isinstance(left, dict) and isinstance(right, dict):
        for key in sorted(set(left) | set(right)):
            yield from differences(
                left.get(key, "<absent>"), right.get(key, "<absent>"), (*path, key)
            )
    elif left != right:
        yield path, left, right


def exchange(ingest, path, body, token):
    raw = json.dumps(body).encode()
    headers = {"Authorization": "Bearer " + token, "Content-Type": "application/json"}
    replies = [
        client.post(path, content=raw, headers=headers)
        for client in (ingest.reference, ingest.candidate)
    ]
    results = []
    for reply in replies:
        parsed = reply.json()
        identifiers = {parsed["id"]: "<id>"} if reply.status_code == 201 and "id" in parsed else {}
        if reply.status_code == 201 and "trace_record_id" in parsed:
            identifiers[parsed["trace_record_id"]] = "<trace>"
        results.append((reply.status_code, scrub(parsed, identifiers)))
    return results


def test_validation_parity(operator, settings, another_database):
    python, go = fresh_pair(settings, another_database)
    data = capture()
    data.consent.fields.append("outcomes")
    data.consent.fields.sort()
    rich = payload(data)
    rich["content"]["calls"][0]["arguments"] = {
        "n": [1, 2.5],
        "nested": {"k": None},
        " padded key ": " x ",
    }
    rich["context"] = {
        "trace_id": "a" * 32,
        "span_id": "b" * 16,
        "parent_span_id": "c" * 16,
        "sampled": True,
    }
    rich.update(
        operation="review", request_id=str(uuid4()), duration_ms=5, input_tokens=2, output_tokens=3
    )
    with TestClient(create_app(python)) as reference, go_client(operator, go, False) as candidate:
        ingest = Ingest(reference, candidate, python, go)
        post(ingest, rich, 201)
        disagreements, accepted, total = [], 0, 0

        def fresh(body, path):
            body = json.loads(json.dumps(body))
            if path[:1] != ("trace_id",):
                body["trace_id"] = str(uuid4())
            if isinstance(body.get("context"), dict) and path[:1] != ("context",):
                body["context"]["span_id"] = uuid4().hex[:16]
            return body

        for path in walk(rich):
            if not path:
                continue
            for replacement in [*ODD, "<missing>"]:
                body = fresh(mutate(rich, path, replacement, replacement == "<missing>"), path)
                try:
                    expected, actual = exchange(ingest, "/v1/traces", body, settings.token)
                except Exception as error:  # noqa: BLE001 - report which input broke which side
                    disagreements.append((path, replacement, repr(error)))
                    continue
                total += 1
                accepted += expected[0] == 201
                if expected != actual:
                    disagreements.append(
                        (
                            path,
                            replacement,
                            expected,
                            actual,
                            list(differences(expected[1], actual[1]))[:2],
                        )
                    )
        for extra in (
            {"extra": 1},
            {"context": {"trace_id": "a" * 32, "span_id": "d" * 16, "extra": 1}},
        ):
            body = fresh({**rich, **extra}, ("extra",))
            expected, actual = exchange(ingest, "/v1/traces", body, settings.token)
            assert expected[0] == 422 and expected == actual

        def settled():
            """A new trace with outcome consent, so no case meets the 16-outcome limit."""
            body = fresh(rich, ())
            expected, actual = exchange(ingest, "/v1/traces", body, settings.token)
            assert expected[0] == actual[0] == 201
            return body

        parent = settled()
        outcome = outcome_payload(parent)
        spellings = [
            lambda text: text.replace("-", ""),
            lambda text: "{" + text + "}",
            lambda text: "urn:uuid:" + text,
            lambda text: text.upper(),
            lambda text: " " + text,
        ]
        cases = [
            (path, replacement)
            for path in walk(outcome)
            if path
            for replacement in [*ODD, "<missing>"]
        ]
        cases += [(("trace_id",), spell) for spell in spellings] + [
            (("outcome_id",), spell) for spell in spellings
        ]
        for path, replacement in cases:
            parent = settled()
            outcome = outcome_payload(parent)
            if callable(replacement):
                replacement = replacement(outcome[path[0]])
            body = mutate(outcome, path, replacement, replacement == "<missing>")
            if path != ("outcome_id",):
                body["outcome_id"] = str(uuid4())
            expected, actual = exchange(ingest, "/v1/trace-outcomes", body, settings.token)
            total += 1
            accepted += expected[0] == 201
            if expected != actual:
                disagreements.append(
                    (
                        path,
                        replacement,
                        expected,
                        actual,
                        list(differences(expected[1], actual[1]))[:2],
                    )
                )
    assert total > 1000 and accepted > 100, (total, accepted)
    summary = [
        (
            d[0],
            repr(d[1])[:24],
            *(x[0] if isinstance(x, tuple) else x for x in d[2:]),
            d[2][1].get("detail")
            if isinstance(d[2], tuple) and isinstance(d[2][1], dict)
            else None,
            d[3][1].get("detail")
            if len(d) > 3 and isinstance(d[3], tuple) and isinstance(d[3][1], dict)
            else None,
            d[4] if len(d) > 4 else None,
        )
        for d in disagreements
    ]
    assert not disagreements, "\n".join(map(str, summary[:60]))
    assert database_state(python) == database_state(go)


def post(ingest, body, status):
    return ingest.post("/v1/traces", body, ingest.python_token, status)


# Timestamps and digests that embed them differ between two separate runs.
VOLATILE = {"at", "review_digest", "created_at", "checked_at", "authorized_at"}
RETENTION_TIMES = {"started_at", "last_attempt_at", "next_run_at"}


def mask(value, extra=frozenset()):
    """Parse JSON held in text columns and blank what two runs cannot share."""
    if isinstance(value, dict):
        return {
            key: "<volatile>" if key in VOLATILE | extra else mask(item, extra)
            for key, item in value.items()
        }
    if isinstance(value, list):
        return [mask(item, extra) for item in value]
    if isinstance(value, str) and value[:1] in "{[":
        try:
            return mask(json.loads(value), extra)
        except ValueError:
            pass
    return value


def effects(rows):
    result = Counter()
    for (schema, table, raw), count in rows.items():
        if table == "download_authorizations" or schema != "file":
            row = mask(json.loads(raw)) if schema != "file" else raw
            result[schema, table, json.dumps(row, sort_keys=True)] += count
        else:
            result[schema, table, raw] += count
    return result


def settle(response, extra=frozenset()):
    body = response["body"]
    if isinstance(body, bytes) and body[:2] == b"PK":
        import io
        import zipfile

        with zipfile.ZipFile(io.BytesIO(body)) as archive:
            body = {
                name: (
                    [json.loads(line) for line in archive.read(name).decode().splitlines()]
                    if name.endswith(".jsonl")
                    else json.loads(archive.read(name))
                    if name.endswith(".json")
                    else archive.read(name).decode()
                )
                for name in sorted(archive.namelist())
            }
    return {
        **response,
        "body": mask(body, extra),
        "added": effects(response["added"]),
        "removed": effects(response["removed"]),
    }


def advance_sequences(*sides):
    for side in sides:
        with psycopg.connect(side.database_url) as conn:
            for (name,) in conn.execute(
                "SELECT sequencename FROM pg_sequences WHERE schemaname='home'"
            ).fetchall():
                conn.execute("SELECT setval(%s, 1000)", (f"home.{name}",))


def copy_trace_tables(source, target, names):
    with psycopg.connect(source.database_url) as src, psycopg.connect(target.database_url) as dst:
        for name in names:
            table = sql.Identifier("home", name)
            with src.cursor().copy(sql.SQL("COPY {} TO STDOUT").format(table)) as feed:
                with dst.cursor().copy(sql.SQL("COPY {} FROM STDIN").format(table)) as sink:
                    for block in feed:
                        sink.write(block)


def test_trace_review_writes(operator, settings, another_database):
    """Review, withdrawal, export, retention and impact behave the same in Go."""
    python = replace(settings, data_dir=settings.data_dir / "python" / "artifacts")
    go = replace(
        settings, data_dir=settings.data_dir / "go" / "artifacts", database_url=another_database()
    )
    for side in (python, go):
        side.data_dir.mkdir(parents=True)
        db.database(side.database_url)
    auth = headers = {"Authorization": "Bearer " + settings.token}
    with (
        TestClient(create_app(python)) as reference,
        go_client(operator, go, False, retention=True) as candidate,
    ):

        def both(method, path, status, *, extra=frozenset(), headers=None, **kwargs):
            sent = {**auth, **(headers or {})}
            expected = settle(
                observe(reference, python, method, path, headers=sent, **kwargs), extra
            )
            actual = settle(observe(candidate, go, method, path, headers=sent, **kwargs), extra)
            assert expected["status"] == status, expected
            compare(expected, actual)
            return expected

        service = TraceService(python)
        outcome_data = capture()
        outcome_data.consent.fields.append("outcomes")
        with_outcomes = service.record(outcome_data)
        service.outcomes.record(observation(outcome_data))
        pending = [service.record(capture()) for _ in range(6)]
        approved = []
        for number in range(3):
            value = capture()
            value.content.input = f"Can order {number + 100} ship?"
            record = service.record(value)
            service.review(record["id"], review(record, group=f"order-{number}"))
            approved.append(record)
        advance_sequences(python)
        copy_trace_tables(
            python,
            go,
            ["trace_owner", "traces", "trace_events", "trace_outcomes", "comparison_trace_sources"],
        )
        advance_sequences(python, go)

        # Malformed requests and missing traces change nothing.
        missing = "00000000-0000-0000-0000-000000000000"
        sample = pending[0]
        valid = review(sample).model_dump(mode="json")
        both("POST", f"/v1/traces/{missing}/review", 404, json=valid)
        both("POST", "/v1/traces/bad/review", 422, json=valid)
        plain = {"Content-Type": "application/json"}
        for body in (b"{", b'{"a": }', b"{}  x", b'["x"]', b'"x"', b""):
            for kind in ({}, plain):
                both("POST", f"/v1/traces/{sample['id']}/review", 422, content=body, headers=kind)
        both("POST", f"/v1/traces/{sample['id']}/review", 422, json=[])
        both(
            "POST",
            f"/v1/traces/{sample['id']}/revoke",
            409,
            content=json.dumps({"digest": "a" * 64, "reason": "not_useful"}),
            headers={"Content-Type": "application/vnd.faraday+json; charset=utf-8"},
        )
        for change in (
            {"decision": "maybe"},
            {"digest": "x"},
            {"extra": 1},
            {"expected": None},
            {"group": ""},
            {"review_ref": 5},
            {"metric": "fuzzy"},
            {"decision": "reject"},
        ):
            both("POST", f"/v1/traces/{sample['id']}/review", 422, json={**valid, **change})
        both(
            "POST",
            f"/v1/traces/{sample['id']}/review",
            422,
            json={k: v for k, v in valid.items() if k != "digest"},
        )
        both("POST", f"/v1/traces/{sample['id']}/review", 409, json={**valid, "digest": "a" * 64})
        both(
            "POST",
            f"/v1/traces/{sample['id']}/review",
            422,
            json={**valid, "expected": "password=hunter22 is the answer"},
        )
        both(
            "POST",
            f"/v1/traces/{with_outcomes['id']}/review",
            409,
            json=review(with_outcomes).model_dump(mode="json"),
        )
        both(
            "POST",
            f"/v1/traces/{approved[0]['id']}/review",
            409,
            json=review(approved[0]).model_dump(mode="json"),
        )
        both(
            "POST",
            f"/v1/traces/{sample['id']}/revoke",
            409,
            json={"digest": "b" * 64, "reason": "not_useful"},
        )
        both(
            "POST",
            f"/v1/traces/{sample['id']}/revoke",
            422,
            json={"digest": sample["digest"], "reason": "other"},
        )

        # Decisions: a rejection, a plain approval, and a JSON-metric approval.
        rejected = review(pending[1], decision="reject", expected=None, group=None)
        both(
            "POST",
            f"/v1/traces/{pending[1]['id']}/review",
            200,
            json=rejected.model_dump(mode="json"),
        )
        both("POST", f"/v1/traces/{sample['id']}/review", 200, json=valid)
        json_review = review(
            pending[2], metric="json_match", expected='{"b": 1.50, "a": [1e2, "x"]}'
        )
        both(
            "POST",
            f"/v1/traces/{pending[2]['id']}/review",
            200,
            json=json_review.model_dump(mode="json"),
        )
        both(
            "POST",
            f"/v1/traces/{pending[3]['id']}/review",
            200,
            json=review(pending[3], expected="é ünï").model_dump(mode="json"),
        )
        # An approved trace cannot be reviewed again.
        both("POST", f"/v1/traces/{sample['id']}/review", 409, json=valid)

        # Withdrawal removes content, is idempotent, and survives a stale digest.
        both(
            "POST",
            f"/v1/traces/{pending[4]['id']}/revoke",
            200,
            json=withdraw(pending[4]).model_dump(mode="json"),
        )
        both(
            "POST",
            f"/v1/traces/{pending[4]['id']}/revoke",
            200,
            json=withdraw(pending[4]).model_dump(mode="json"),
        )
        both(
            "POST",
            f"/v1/traces/{approved[1]['id']}/revoke",
            200,
            json=withdraw(approved[1]).model_dump(mode="json"),
        )

        # Exports need approved, unexpired, compatible traces and are idempotent.
        both(
            "POST",
            "/v1/traces/exports",
            422,
            json={"name": "Bad Name", "trace_ids": [approved[0]["id"]]},
        )
        both("POST", "/v1/traces/exports", 422, json={"name": "set", "trace_ids": []})
        both(
            "POST",
            "/v1/traces/exports",
            422,
            json={"name": "set", "trace_ids": [approved[0]["id"], approved[0]["id"]]},
        )
        both("POST", "/v1/traces/exports", 422, json={"name": "set", "trace_ids": ["nope"]})
        both("POST", "/v1/traces/exports", 404, json={"name": "set", "trace_ids": [missing]})
        both(
            "POST", "/v1/traces/exports", 409, json={"name": "set", "trace_ids": [pending[5]["id"]]}
        )
        both(
            "POST",
            "/v1/traces/exports",
            409,
            json={"name": "set", "trace_ids": [approved[1]["id"]]},
        )
        exported = both(
            "POST",
            "/v1/traces/exports",
            201,
            json={"name": "set", "trace_ids": [approved[0]["id"]]},
        )
        export_id = exported["body"]["id"]
        both(
            "POST",
            "/v1/traces/exports",
            201,
            json={"name": "set", "trace_ids": [approved[0]["id"]]},
        )
        both(
            "POST",
            "/v1/traces/exports",
            201,
            json={"name": "set", "trace_ids": [approved[2]["id"], approved[0]["id"]]},
        )
        both("GET", f"/v1/traces/exports/{missing}", 404)
        both("GET", "/v1/traces/exports/bad", 422)
        both("GET", f"/v1/traces/exports/{export_id}", 200)

        # Impact lists exports, decisions and download authorizations.
        both("GET", f"/v1/traces/{approved[0]['id']}/impact", 200, extra={"checked_at"})
        both("GET", f"/v1/traces/{missing}/impact", 404)
        both("GET", "/v1/traces/bad/impact", 422)

        # Retention removes expired content and reports the same state.
        for side in (python, go):
            with psycopg.connect(side.database_url) as conn:
                conn.execute(
                    "UPDATE home.traces SET expires_at='2000' WHERE id IN (%s, %s)",
                    (pending[5]["id"], approved[0]["id"]),
                )
        for client in (reference, candidate):
            for _ in range(100):
                state = client.get("/v1/traces/retention", headers=headers).json()["state"]
                if state in {"waiting", "catching_up"}:
                    break
                time.sleep(0.1)
        both("GET", "/v1/traces/retention", 200, extra=RETENTION_TIMES | {"oldest_due_at"})
        both("POST", "/v1/traces/retention/check", 200)
        both("GET", "/v1/traces/retention", 200, extra=RETENTION_TIMES)
        both("GET", f"/v1/traces/{approved[0]['id']}", 200)
        both("GET", f"/v1/traces/{approved[0]['id']}/impact", 200, extra={"checked_at"})
        both("POST", "/v1/traces/retention/check", 200)
        both("GET", f"/v1/traces/exports/{export_id}", 409)


def import_body(content, **changes):
    return {
        "name": "orders",
        "kind": "erp_jsonl",
        "content": content,
        "project": "claims",
        "evidence_kind": "customer",
        "principals": ["ops"],
        "rights_ref": "contract-7",
        "approved_by": "legal",
        "approved_for_training_and_evaluation": True,
        **changes,
    }


def anonymous(response, side):
    """Paths in bodies name each side's own data directory."""
    root = str(side.data_dir.resolve())
    if isinstance(response["body"], dict):
        text = json.dumps(response["body"]).replace(root, "<data>")
        response = {**response, "body": json.loads(text)}
    return response


def test_data_artifacts(operator, settings, another_database):
    """Imports, artifact reads, downloads and previews behave the same in Go."""
    import shutil

    python = replace(settings, data_dir=settings.data_dir / "python" / "artifacts")
    go = replace(
        settings, data_dir=settings.data_dir / "go" / "artifacts", database_url=another_database()
    )
    for side in (python, go):
        side.data_dir.mkdir(parents=True)
        db.database(side.database_url)
    auth = {"Authorization": "Bearer " + settings.token}
    # The two runs do not share a clock, so the validators that come from a
    # file's modification time are compared only where the files are copies.
    clock = {"etag", "last-modified"}
    with (
        TestClient(create_app(python)) as reference,
        go_client(operator, go, False) as candidate,
    ):

        def both(method, path, status, *, keep_clock=False, headers=None, **kwargs):
            sent = {**auth, **(headers or {})}
            expected = observe(reference, python, method, path, headers=sent, **kwargs)
            actual = observe(candidate, go, method, path, headers=sent, **kwargs)
            if not keep_clock:
                for response in (expected, actual):
                    assert {k for k, _ in response["headers"]} >= (
                        clock if status == 200 and "/files/" in path else set()
                    )
                    response["headers"] = [h for h in response["headers"] if h[0] not in clock]
            expected = settle(anonymous(expected, python))
            actual = settle(anonymous(actual, go))
            assert expected["status"] == status, (method, path, str(kwargs)[:300], expected["body"])
            compare(expected, actual)
            return expected

        def raw(content, status, **changes):
            return both("POST", "/v1/data/imports", status, json=import_body(content, **changes))

        jsonl = '{"id": "a", "question": "Can order 1 ship?", "answer": "yes"}\n'
        jsonl += '{"id": "b", "question": "Can order 2 ship?", "answer": "no", "n": 2.50}\n'
        created = raw(jsonl, 201)["body"]
        snapshot_id = created["id"]
        assert created["kind"] == "snapshots" and created["counts"] == {"records": 2}
        # The same import again is the same snapshot and writes nothing.
        again = raw(jsonl, 201)
        assert again["body"]["id"] == snapshot_id and not again["added"]
        raw(jsonl, 201, name="other", project="support", principals=["ops", "finance"])
        raw(jsonl, 201, id_field="id", include_fields=["question", "answer"])
        raw("id,question\n1,Can it ship?\n2,Is it paid?\n", 201, kind="erp_csv")
        raw("\ufeff" + jsonl, 201)
        raw('{"id": 1, "x": "é ünï ☃"}\r\n{"id": 2, "x": "b"}', 201)
        raw('{"id": 5, "x": 1e2, "y": 1.0, "z": [1, 2.50, null, true]}', 201)

        # Malformed text is reported as Python reports it.
        for content in (
            "",
            "   \n",
            "{oops",
            '{"id": 1}\n{"id": 1}\n',
            '{"id": 1}\n{"x": 2}\n',
            '[{"id": 1}]',
            '{"id": NaN}',
            '{"id": 1, "id": 2}',
            '{"id": 1}\n\n{"id": [1]}\n',
            '{"id": 1} {"id": 2}',
            '{"id": true}',
            '{"id": "' + "x" * 1001 + '"}',
        ):
            raw(content, 422)
        for content in (
            "id\n",
            "id,id\n1,2\n",
            "id,\n1,2\n",
            "id,q\n1\n",
            "id,q\n1,2,3\n",
            'id,q\n1,"unterminated\n',
            "id,q\n\n\n",
            'id,q\n1,"a"b\n',
            "id,q\n" + "1," + "y" * 131073 + "\n",
        ):
            raw(content, 422, kind="erp_csv")
        # Validation failures carry pydantic's details.
        for change in (
            {"name": "Bad Name"},
            {"name": ""},
            {"project": "A"},
            {"kind": "git"},
            {"evidence_kind": "other"},
            {"principals": []},
            {"principals": ["*"]},
            {"principals": ["ops", "ops"]},
            {"principals": [""]},
            {"id_field": "a b"},
            {"id_field": "x" * 200},
            {"include_fields": ["a.b", "a"]},
            {"include_fields": ["a", "a"]},
            {"include_fields": ["bad field"]},
            {"rights_ref": ""},
            {"approved_by": "x" * 161},
            {"approved_for_training_and_evaluation": False},
            {"approved_for_training_and_evaluation": "true"},
            {"approved_for_training_and_evaluation": 1},
            {"extra": 1},
            {"name": None},
        ):
            raw(jsonl, 422, **change)
        body = import_body(jsonl)
        both("POST", "/v1/data/imports", 422, json={k: v for k, v in body.items() if k != "name"})
        both("POST", "/v1/data/imports", 422, json=[body])
        for content in (
            b"",
            b"{",
            b"null",
            b"\xff\xfe",
            b'{"a": 1} x',
            json.dumps(body).encode()[:-2],
        ):
            both("POST", "/v1/data/imports", 422, content=content)
        both(
            "POST",
            "/v1/data/imports",
            422,
            content='{"name": "a", "name": "b"}',
            headers={"Content-Type": "application/json"},
        )

        # Size limits: the request, the content and the record count.
        both("POST", "/v1/data/imports", 413, content=b" " * (2 * 1024 * 1024 + 1))
        raw("x" * (1024 * 1024 + 1), 422)
        many = "".join(f'{{"id": {n}}}\n' for n in range(1001))
        raw(many, 422)
        raw(many[: many.rindex('{"id": 1000}')], 201)
        raw('{"id": 1, "v": "' + "a" * 262144 + '"}', 422)

        # Reads.
        artifact = f"/v1/data/artifacts/snapshots/{snapshot_id}"
        assert both("GET", artifact, 200)["body"]["id"] == snapshot_id
        both("GET", f"/v1/data/artifacts/snapshots/{'a' * 64}", 404)
        both("GET", f"/v1/data/artifacts/datasets/{snapshot_id}", 404)
        both("GET", f"/v1/data/artifacts/environments/{snapshot_id}", 404)
        for kind, identifier in (
            ("snapshots", "bad"),
            ("snapshots", snapshot_id.upper()),
            ("snapshots", snapshot_id[:63]),
            ("other", snapshot_id),
            ("Snapshots", snapshot_id),
        ):
            both("GET", f"/v1/data/artifacts/{kind}/{identifier}", 422)
        both("GET", f"/v1/data/artifacts/snapshots/..%2f{snapshot_id}", 404)
        both("GET", artifact + "/extra/x", 404)
        both("GET", "/v1/data/artifacts/snapshots", 404)

        # Downloads write an authorization row.
        for name in ("manifest.json", "records.jsonl"):
            both("GET", f"{artifact}/files/{name}", 200)
        for name in ("lineage.jsonl", "nope", "records.jsonl.bak", "Records.jsonl"):
            both("GET", f"{artifact}/files/{name}", 404)
        both("GET", f"/v1/data/artifacts/snapshots/{'a' * 64}/files/manifest.json", 404)
        both("GET", "/v1/data/artifacts/snapshots/bad/files/manifest.json", 422)
        both("GET", f"{artifact}/files/records.jsonl", 206, headers={"Range": "bytes=0-9"})
        both("GET", f"{artifact}/files/records.jsonl", 206, headers={"Range": "bytes=5-"})

        # Previews.
        both("GET", f"/v1/data/snapshots/{snapshot_id}/preview", 200)
        both("GET", f"/v1/data/snapshots/{'a' * 64}/preview", 404)
        both("GET", "/v1/data/snapshots/bad/preview", 422)
        wide = {f"f{n}": n for n in range(120)} | {
            "id": 1,
            "a": {"b": {"c": {"d": {"e": {"f": 1}}}}},
        }
        wide["long"] = "é" * 700
        wide["k.dot"] = 1
        wide["json"] = '{"a": 1}'
        wide_id = raw(json.dumps(wide), 201)["body"]["id"]
        both("GET", f"/v1/data/snapshots/{wide_id}/preview", 200)
        csv_id = raw("id,q,a\n1,x,2\n2,y,3\n", 201, kind="erp_csv", name="sheet")["body"]["id"]
        both("GET", f"/v1/data/snapshots/{csv_id}/preview", 200)

        # An artifact written by Python alone, copied to Go, reads the same,
        # modification times included.
        solo = import_body('{"id": "only", "q": "from python"}\n', name="solo")
        written = reference.post("/v1/data/imports", json=solo, headers=auth)
        assert written.status_code == 201, written.text
        solo_id = written.json()["id"]
        source = python.data_dir / settings.tenant / "sources"
        target = go.data_dir / settings.tenant / "sources"
        for folder in source.glob("*/*"):
            destination = target / folder.relative_to(source)
            if not destination.exists():
                shutil.copytree(folder, destination, copy_function=shutil.copy2)
        both("GET", f"/v1/data/artifacts/snapshots/{solo_id}", 200)
        both(
            "GET",
            f"/v1/data/artifacts/snapshots/{solo_id}/files/records.jsonl",
            200,
            keep_clock=True,
        )
        both("GET", f"/v1/data/snapshots/{solo_id}/preview", 200)
        # And Go can import what Python already stored.
        again = both("POST", "/v1/data/imports", 201, json=solo)
        assert again["body"]["id"] == solo_id and not again["added"]

        # Damage found on read is refused, whatever kind it is.
        def damage(change):
            for side in (python, go):
                change(side.data_dir / settings.tenant / "sources" / "snapshots" / snapshot_id)

        def restore(folder_name, content):
            for side in (python, go):
                folder = side.data_dir / settings.tenant / "sources" / "snapshots" / folder_name
                folder.joinpath("records.jsonl").write_bytes(content)

        original = (
            python.data_dir
            / settings.tenant
            / "sources"
            / "snapshots"
            / snapshot_id
            / "records.jsonl"
        ).read_bytes()
        restore(snapshot_id, b"edited\n")
        both("GET", artifact, 422)
        both("GET", f"{artifact}/files/records.jsonl", 422)
        both("GET", f"/v1/data/snapshots/{snapshot_id}/preview", 422)
        restore(snapshot_id, original)
        both("GET", artifact, 200)

        def lose_manifest(folder):
            (folder / "manifest.json").write_text("{", encoding="utf-8")

        damage(lose_manifest)
        both("GET", artifact, 422)
        both("GET", f"/v1/data/snapshots/{snapshot_id}/preview", 422)
        both("GET", f"{artifact}/files/manifest.json", 422)

        def remove_files(folder):
            (folder / "manifest.json").unlink()

        damage(remove_files)
        both("GET", artifact, 404)

        # Credentials, methods and unknown routes.
        for client, side in ((reference, python), (candidate, go)):
            for method, path in (
                ("GET", artifact),
                ("POST", "/v1/data/imports"),
                ("GET", f"{artifact}/files/records.jsonl"),
                ("GET", f"/v1/data/snapshots/{snapshot_id}/preview"),
            ):
                for headers in (
                    {},
                    {"Authorization": "Bearer wrong"},
                    {"Authorization": "Basic eA=="},
                ):
                    response = observe(client, side, method, path, headers=headers)
                    assert response["status"] in {401, 403}, response
                    assert not response["added"] and not response["removed"]
        both("PUT", "/v1/data/imports", 405)
        both("GET", "/v1/data/imports", 405)
        both("DELETE", artifact, 405)
        both("POST", artifact, 405)
        both("GET", "/v1/data/nothing", 404)


def order_rows(count, offset=0, *, customers=12, prefix="Can order", **extra):
    """Synthetic ERP rows: a prompt, a label, an entity to group by and a worse answer."""
    lines = []
    for n in range(offset, offset + count):
        row = {
            "id": f"o{n}",
            "question": f"{prefix} {n} ship?",
            "answer": "yes" if n % 3 else "no",
            "customer": f"c{n % customers}",
            "worse": "maybe" if n % 3 else "yes",
            "json": json.dumps({"ship": bool(n % 3), "n": n}),
            "nested": {"entity": {"n": n % customers}},
            **{key: value(n) if callable(value) else value for key, value in extra.items()},
        }
        lines.append(json.dumps(row))
    return "\n".join(lines) + "\n"


def dataset_body(snapshots, **changes):
    return {
        "name": "orders-split",
        "snapshot_ids": snapshots,
        "input_field": "question",
        "target_field": "answer",
        "group_field": "customer",
        **changes,
    }


def test_data_datasets(operator, settings, another_database):
    """Dataset builds and their splits are the same artifacts in Go."""
    import shutil

    python = replace(settings, data_dir=settings.data_dir / "python" / "artifacts")
    go = replace(
        settings, data_dir=settings.data_dir / "go" / "artifacts", database_url=another_database()
    )
    for side in (python, go):
        side.data_dir.mkdir(parents=True)
        db.database(side.database_url)
    auth = {"Authorization": "Bearer " + settings.token}
    clock = {"etag", "last-modified"}
    with (
        TestClient(create_app(python)) as reference,
        go_client(operator, go, False) as candidate,
    ):

        def both(method, path, status, *, headers=None, **kwargs):
            sent = {**auth, **(headers or {})}
            expected = observe(reference, python, method, path, headers=sent, **kwargs)
            actual = observe(candidate, go, method, path, headers=sent, **kwargs)
            for response in (expected, actual):
                response["headers"] = [h for h in response["headers"] if h[0] not in clock]
            expected = settle(anonymous(expected, python))
            actual = settle(anonymous(actual, go))
            assert expected["status"] == status, (method, path, str(kwargs)[:400], expected["body"])
            compare(expected, actual)
            return expected

        def imported(content, **changes):
            return both("POST", "/v1/data/imports", 201, json=import_body(content, **changes))[
                "body"
            ]["id"]

        def build(status, snapshots, **changes):
            return both(
                "POST", "/v1/data/datasets", status, json=dataset_body(snapshots, **changes)
            )

        base = imported(order_rows(36))
        second = imported(order_rows(24, 100), name="more")

        # An omitted seed searches for a seed that fills every split; a given one is fixed.
        built = build(201, [base])
        assert built["body"]["kind"] == "datasets"
        assert set(built["body"]["counts"]) == {"train", "dev", "test"}
        # A build writes the artifact and nothing else: no rows, plans, runs or jobs.
        assert {key[0] for key in built["added"]} == {"file"} and not built["removed"]
        again = build(201, [base])
        assert again["body"]["id"] == built["body"]["id"] and not again["added"]
        build(201, [base], split_seed="faraday-v1")
        build(201, [base], split_seed="  padded seed  ")
        build(201, [base, second])
        build(201, [second, base])
        build(201, [base], name="renamed")
        build(201, [base], train_fraction=0.5, dev_fraction=0.25)
        build(201, [base], train_fraction="0.5", dev_fraction=" 0.3 ")
        build(201, [base], train_fraction="1_0e-2", dev_fraction="+.5")
        both(
            "POST",
            "/v1/data/datasets",
            201,
            json={**dataset_body([base]), "snapshot_ids": [f" {base} "]},
        )
        build(201, [base], train_fraction=0.7, dev_fraction=0.15, split_seed="x")
        build(201, [base], train_fraction=1e-1, dev_fraction=0.5)
        build(201, [base], train_fraction=0.123456789012345678, dev_fraction=0.3)
        build(201, [base], group_field="nested.entity.n")
        build(201, [base], group_field="json")
        build(201, [base], target_field="answer")

        build(201, [base], input_field=" question ", target_field="answer\n")
        build(201, [base], rejected_field="worse")
        build(201, [base], rejected_field=None)

        # Reviewed answers can be structured JSON, which is stored canonically.
        build(201, [base], metric="json_match", target_field="json")
        build(201, [base], metric="json_match", target_field="nested", name="json-objects")
        build(201, [base], metric="json_match", target_field="json", rejected_field="worse")

        # Entities that the seed leaves empty in a split are refused, or searched for.
        few = imported(order_rows(9, 300, customers=3), name="few")
        build(422, [few], split_seed="faraday-v1")
        build(201, [few])
        two = imported(order_rows(8, 400, customers=2), name="two")
        build(422, [two])
        one = imported(order_rows(8, 500, customers=1), name="one")
        build(422, [one])
        build(422, [one], split_seed="any")
        # Extreme fractions still split, by searching, or fail when only one seed is allowed.
        build(422, [base], train_fraction=0.0001, dev_fraction=0.0001)
        build(422, [base], train_fraction=0.9999, dev_fraction=0.0000999)
        build(422, [base], train_fraction=0.0001, dev_fraction=0.0001, split_seed="tiny")
        build(422, [base], train_fraction=0.9999, dev_fraction=0.0000999, split_seed="huge")

        # Bad mappings and records are refused as Python refuses them.
        for changes in (
            {"input_field": "missing"},
            {"target_field": "nested.nothing"},
            {"target_field": "question.deeper"},
            {"group_field": "nested"},
            {"rejected_field": "answer_missing"},
            {"rejected_field": "answer"},
            {"metric": "json_match"},
            {"metric": "json_match", "target_field": "worse"},
        ):
            build(422, [base], **changes)

        # A sample of each bad record shape, one record at a time among good ones.
        bad_records = [
            {"q": "one?", "a": "yes", "g": 2.5},
            {"q": "one?", "a": "yes", "g": True},
            {"q": "one?", "a": "yes", "g": None},
            {"q": "one?", "a": "yes", "g": [1]},
            {"q": "one?", "a": "yes", "g": "  "},
            {"q": "one?", "a": "yes", "g": "x" * 1001},
            {"q": "one?", "a": "", "g": "x"},
            {"q": " \t ", "a": "yes", "g": "x"},
            {"q": "q" * 32001, "a": "yes", "g": "x"},
            {"q": 5, "a": "yes", "g": "x"},
            {"q": "one?", "a": {"n": 1}, "g": "x"},
            {"q": "one?", "a": ["n"], "g": "x"},
        ]
        good_records = [
            {"q": "two?", "a": "no", "g": "y"},
            {"q": "three?", "a": "yes", "g": "z"},
            {"q": "four?", "a": "no", "g": "w"},
        ]
        for n, bad in enumerate(bad_records):
            rows = [{"id": "bad", **bad}] + [
                {"id": f"good{i}", **good} for i, good in enumerate(good_records)
            ]
            probe = imported("\n".join(map(json.dumps, rows)) + "\n", name=f"bad-{n}")
            for metric in ("exact_match", "json_match"):
                body = {"input_field": "q", "target_field": "a", "group_field": "g"}
                both(
                    "POST",
                    "/v1/data/datasets",
                    422,
                    json=dataset_body([probe], metric=metric, **body),
                )
        # Integer entities are text, whatever their size or sign.
        integers = imported(
            "\n".join(
                json.dumps({"id": f"i{n}", "q": f"q{n}?", "a": "yes", "g": g})
                for n, g in enumerate([1, -0, 10**30, 7, 8, 9, 10, 11])
            )
            + "\n",
            name="integers",
        )
        both(
            "POST",
            "/v1/data/datasets",
            201,
            json=dataset_body([integers], input_field="q", target_field="a", group_field="g"),
        )

        # Prompts that differ only in case, spacing or Unicode folding overlap.
        for answer_two, label in (("yes", "same"), ("no", "different")):
            duplicate = imported(
                json.dumps({"id": "a", "q": "Can  Order 1 SHIP?", "a": "yes", "g": "x"})
                + "\n"
                + json.dumps({"id": "b", "q": "can order 1 ship?", "a": answer_two, "g": "y"})
                + "\n"
                + json.dumps({"id": "c", "q": "other?", "a": "yes", "g": "z"})
                + "\n",
                name=f"duplicate-{label}",
            )
            both(
                "POST",
                "/v1/data/datasets",
                422,
                json=dataset_body([duplicate], input_field="q", target_field="a", group_field="g"),
            )
        folded = imported(
            json.dumps({"id": "a", "q": "Straße", "a": "yes", "g": "x"})
            + "\n"
            + json.dumps({"id": "b", "q": "STRASSE", "a": "yes", "g": "y"})
            + "\n"
            + json.dumps({"id": "c", "q": "ǅ", "a": "yes", "g": "z"})
            + "\n",
            name="folded",
        )
        both(
            "POST",
            "/v1/data/datasets",
            422,
            json=dataset_body([folded], input_field="q", target_field="a", group_field="g"),
        )
        # Across snapshots too.
        overlap = imported(order_rows(5), name="overlap")
        build(422, [base, overlap])
        build(422, [overlap, base])

        # Snapshots from other boundaries cannot be combined.
        other_project = imported(order_rows(24, 600), name="project", project="support")
        other_evidence = imported(order_rows(24, 700), name="evidence", evidence_kind="synthetic")
        no_overlap = imported(order_rows(24, 800), name="strangers", principals=["finance"])
        shared = imported(
            order_rows(24, 900), name="shared", principals=["finance", "ops", "legal"]
        )
        build(422, [base, other_project])
        build(422, [base, other_evidence])
        build(422, [base, no_overlap])
        build(201, [base, shared])
        build(201, [shared])
        build(201, [other_project])
        build(201, [other_evidence])

        # A dataset keeps its sources' lineage and is readable through the artifact routes.
        dataset = built["body"]["id"]
        for name in (
            "manifest.json",
            "train.sft.jsonl",
            "train.rl.jsonl",
            "dev.eval.jsonl",
            "test.eval.jsonl",
            "lineage.jsonl",
        ):
            both("GET", f"/v1/data/artifacts/datasets/{dataset}/files/{name}", 200)
        both("GET", f"/v1/data/artifacts/datasets/{dataset}/files/train.dpo.jsonl", 404)
        assert both("GET", f"/v1/data/artifacts/datasets/{dataset}", 200)["body"]["counts"]

        # Request validation carries pydantic's details.
        good = dataset_body([base])
        for change in (
            {"name": "Bad Name"},
            {"name": ""},
            {"name": 5},
            {"name": None},
            {"snapshot_ids": []},
            {"snapshot_ids": "x"},
            {"snapshot_ids": None},
            {"snapshot_ids": [base, base]},
            {"snapshot_ids": [base, "x"]},
            {"snapshot_ids": [5]},
            {"snapshot_ids": [base.upper()]},
            {"snapshot_ids": [f"{n:064x}" for n in range(21)]},
            {"snapshot_ids": ["x"] * 21},
            {"snapshot_ids": [[base]]},
            {"input_field": "bad field"},
            {"input_field": "x" * 101},
            {"input_field": ""},
            {"input_field": 3},
            {"input_field": ".a"},
            {"group_field": "question"},
            {"rejected_field": "question"},
            {"rejected_field": 5},
            {"rejected_field": ""},
            {"metric": "other"},
            {"metric": None},
            {"metric": ["exact_match"]},
            {"train_fraction": 0},
            {"train_fraction": 1},
            {"train_fraction": 1.5},
            {"train_fraction": -0.2},
            {"train_fraction": "abc"},
            {"train_fraction": ""},
            {"train_fraction": "nan"},
            {"train_fraction": "inf"},
            {"train_fraction": "1e999"},
            {"train_fraction": None},
            {"train_fraction": True},
            {"train_fraction": False},
            {"train_fraction": [0.5]},
            {"train_fraction": {"a": 1}},
            {"train_fraction": 10**400},
            {"train_fraction": "0x1p-1"},
            {"dev_fraction": 0},
            {"dev_fraction": "0.5"},
            {"train_fraction": 0.9, "dev_fraction": 0.2},
            {"train_fraction": 0.5, "dev_fraction": 0.5},
            {"train_fraction": 0.7, "dev_fraction": 0.3},
            {"split_seed": ""},
            {"split_seed": "   "},
            {"split_seed": "x" * 101},
            {"split_seed": 5},
            {"split_seed": None},
            {"extra": 1},
            {"extra": 1, "other": 2},
            {"name": "Bad", "extra": 1},
            {"name": "Bad", "input_field": "bad field", "metric": "no", "train_fraction": 9},
        ):
            both("POST", "/v1/data/datasets", 422, json={**good, **change})
        for key in ("name", "snapshot_ids", "input_field", "target_field", "group_field"):
            both("POST", "/v1/data/datasets", 422, json={k: v for k, v in good.items() if k != key})
        both("POST", "/v1/data/datasets", 422, json={})
        both("POST", "/v1/data/datasets", 422, json=[good])
        for content in (b"", b"{", b"null", b"\xff\xfe", b'{"a": 1} x', b'"text"', b"1"):
            both("POST", "/v1/data/datasets", 422, content=content)
        both(
            "POST",
            "/v1/data/datasets",
            422,
            content=json.dumps(good),
            headers={"Content-Type": "text/plain"},
        )

        # An unknown, withdrawn, changed or unreadable snapshot.
        missing = "a" * 64
        both("POST", "/v1/data/datasets", 404, json=dataset_body([missing]))
        both("POST", "/v1/data/datasets", 404, json=dataset_body([base, missing]))
        both("POST", "/v1/data/datasets", 404, json=dataset_body([f"{n}" * 64 for n in "01"]))
        both(
            "POST",
            "/v1/data/datasets",
            404,
            json=dataset_body([f"{n:064x}" for n in range(20)]),
        )
        withdrawn = imported(order_rows(24, 1000), name="withdrawn")
        for side in (python, go):
            with psycopg.connect(side.database_url) as conn:
                conn.execute(
                    "INSERT INTO home.withdrawn_uploads(tenant, snapshot_id, dataset_id, actor,"
                    " withdrawn_at) VALUES (%s, %s, %s, 'ops', '2026-01-01T00:00:00Z')",
                    (settings.tenant, withdrawn, "b" * 64),
                )
        build(409, [withdrawn])
        build(409, [base, withdrawn])

        # A dataset written by Python alone, copied to Go, is the same dataset.
        solo = imported(order_rows(30, 2000), name="solo")
        written = reference.post("/v1/data/datasets", json=dataset_body([solo]), headers=auth)
        assert written.status_code == 201, written.text
        source = python.data_dir / settings.tenant / "sources"
        target = go.data_dir / settings.tenant / "sources"
        for folder in source.glob("*/*"):
            destination = target / folder.relative_to(source)
            if not destination.exists():
                shutil.copytree(folder, destination, copy_function=shutil.copy2)
        both("GET", f"/v1/data/artifacts/datasets/{written.json()['id']}", 200)
        again = both("POST", "/v1/data/datasets", 201, json=dataset_body([solo]))
        assert again["body"]["id"] == written.json()["id"] and not again["added"]

        # Damage found on read.
        def snapshot_file(side, snapshot_id):
            folder = side.data_dir / settings.tenant / "sources" / "snapshots" / snapshot_id
            return folder / "records.jsonl"

        original = snapshot_file(python, base).read_bytes()
        for side in (python, go):
            snapshot_file(side, base).write_bytes(b"edited\n")
        build(422, [base], name="damaged")
        for side in (python, go):
            snapshot_file(side, base).write_bytes(original)
        build(201, [base], name="repaired")
        for side in (python, go):
            (snapshot_file(side, base).parent / "manifest.json").write_text("{", encoding="utf-8")
        build(422, [base], name="no-manifest")
        for side in (python, go):
            shutil.rmtree(snapshot_file(side, base).parent)
        build(404, [base], name="gone")

        # Methods and credentials.
        both("GET", "/v1/data/datasets", 405)
        both("PUT", "/v1/data/datasets", 405)
        both("DELETE", "/v1/data/datasets", 405)
        for client, side in ((reference, python), (candidate, go)):
            for headers in ({}, {"Authorization": "Bearer wrong"}, {"Authorization": "Basic eA=="}):
                response = observe(
                    client,
                    side,
                    "POST",
                    "/v1/data/datasets",
                    headers=headers,
                    json=dataset_body([solo]),
                )
                assert response["status"] in {401, 403}, response
                assert not response["added"] and not response["removed"]


@pytest.fixture(params=["aws_managed"] if cloud_only() else ["managed", "aws_managed"])
def download_run(request):
    """Keep the download contract active on cloud-only hosts without starting a worker."""
    fixture = request.getfixturevalue(request.param)
    if request.param == "managed":
        yield fixture
        return
    runs, _, cloud, job = fixture
    # Three saved models must fit the fixture's allowance, including cleanup.
    yield runs, job.model_copy(update={"serving_seconds": 300, "max_serving_usd": Decimal("1")})
    assert not cloud.calls


def test_saved_model_downloads(operator, download_run, output, another_database):
    """Manifests and weights are verified, authorized and refused the same way in Go."""
    runs, _ = download_run
    settings = runs.settings
    identifier, artifact, folder = saved_model(download_run, output)
    other, _, _ = saved_model(download_run, output, name="second-model")
    python = settings
    go = replace(settings, database_url=another_database())
    db.database(go.database_url)
    copy_tables(python.database_url, go.database_url, ["managed_runs", "managed_profiles"])
    auth = {"Authorization": "Bearer " + settings.token}
    base = f"/v1/managed-runs/{identifier}"
    clock = {"etag", "last-modified"}
    with (
        TestClient(create_app(python)) as reference,
        go_client(operator, go, False) as candidate,
    ):

        def both(method, path, status, *, headers=None, same=None, **kwargs):
            sent = {**auth, **(headers or {})}
            expected = observe(reference, python, method, path, headers=sent, **kwargs)
            actual = observe(candidate, go, method, path, headers=sent, **kwargs)
            for response in (expected, actual):
                response["headers"] = [h for h in response["headers"] if h[0] not in clock]
            expected, actual = settle(expected), settle(actual)
            assert expected["status"] == status, (method, path, expected["body"])
            compare(expected, actual)
            if same is not None:
                assert expected["body"] == same
            return expected

        manifest = both("GET", f"{base}/artifact", 200)["body"]
        assert manifest["sha256"] == artifact["sha256"]
        both("GET", f"{base}/adapter", 200)
        for name in ("adapter_config.json", "adapter_model.safetensors"):
            both("GET", f"{base}/adapter/{name}", 200)
        for name in manifest["model"]["files"]:
            body = both("GET", f"{base}/files/merged/{name}", 200)["body"]
            assert sha(body) == manifest["model"]["files"][name]["sha256"]
        for name in manifest["adapter"]["files"]:
            both("GET", f"{base}/files/adapter/{name}", 200)
        both("GET", f"/v1/managed-runs/{other}/artifact", 200)

        # Unknown names and runs, and identifiers that are not UUIDs.
        both("GET", f"{base}/adapter/README.md", 404)
        both("GET", f"{base}/adapter/other.bin", 404)
        both("GET", f"{base}/files/merged/missing.bin", 404)
        both("GET", f"{base}/files/training-artifact.json", 404)
        both("GET", f"{base}/files/merged", 404)
        both("GET", f"/v1/managed-runs/{uuid4()}/artifact", 404)
        both("GET", f"/v1/managed-runs/{uuid4()}/adapter", 404)
        both("GET", "/v1/managed-runs/not-a-run/artifact", 422)
        both("GET", "/v1/managed-runs/not-a-run/files/merged/config.json", 422)
        both("POST", f"{base}/artifact", 405)
        both("DELETE", f"{base}/adapter", 405)

        # Credentials.
        for client, side in ((reference, python), (candidate, go)):
            for path in (f"{base}/artifact", f"{base}/adapter", f"{base}/files/merged/config.json"):
                for headers in (
                    {},
                    {"Authorization": "Bearer wrong"},
                    {"Authorization": "Basic eA=="},
                ):
                    response = observe(client, side, "GET", path, headers=headers)
                    assert response["status"] in {401, 403}, response
                    assert not response["added"] and not response["removed"]

        def damage(path, content, expect):
            original = path.read_bytes()
            path.write_bytes(content)
            try:
                for suffix in expect:
                    both("GET", f"{base}/{suffix}", expect[suffix])
            finally:
                path.write_bytes(original)
            both("GET", f"{base}/artifact", 200)

        # Corrupted weights are refused before any byte is sent, and the adapter
        # routes do not read the merged model.
        merged = folder / "merged" / "model.safetensors"
        damage(
            merged,
            b"x" * merged.stat().st_size,
            {"artifact": 422, "files/merged/model.safetensors": 422, "adapter": 200},
        )
        damage(
            merged, merged.read_bytes() + b"!", {"artifact": 422, "files/merged/config.json": 422}
        )
        damage(
            folder / "adapter" / "adapter_model.safetensors",
            b"y" * 23,
            {"artifact": 422, "adapter": 422, "adapter/adapter_model.safetensors": 422},
        )
        damage(
            folder / "training-artifact.json",
            b"{",
            {"artifact": 422, "adapter": 422},
        )
        damage(
            folder / "training-artifact.json",
            json.dumps(
                {**json.loads((folder / "training-artifact.json").read_text()), "state": "x"}
            ).encode(),
            {"artifact": 422},
        )
        # Extra, missing and linked files.
        extra = folder / "merged" / "extra.bin"
        extra.write_bytes(b"1")
        both("GET", f"{base}/artifact", 422)
        extra.unlink()
        extra = folder / "merged" / "bad name.bin"
        extra.write_bytes(b"1")
        both("GET", f"{base}/artifact", 422)
        extra.unlink()
        link = folder / "merged" / "link.bin"
        link.symlink_to(merged)
        both("GET", f"{base}/artifact", 422)
        both("GET", f"{base}/adapter", 200)
        link.unlink()
        readme = folder / "adapter" / "README.md"
        readme.write_text("notes")
        both("GET", f"{base}/adapter", 422)
        readme.unlink()
        (folder / "adapter" / "adapter_config.json").rename(folder / "adapter" / "moved")
        both("GET", f"{base}/adapter", 422)
        (folder / "adapter" / "moved").rename(folder / "adapter" / "adapter_config.json")
        both("GET", f"{base}/artifact", 200)

        # Withdrawing approval during a transfer cuts the rest of the weights off. The
        # Python generator does the same; its test lives in test_model_inventory.
        (output[0] / "merged" / "model.safetensors").write_bytes(b"z" * (48 * 1024 * 1024))
        big, _, _ = saved_model(download_run, output, name="big-model")
        advance_sequences(python, go)
        with psycopg.connect(python.database_url) as src, psycopg.connect(go.database_url) as dst:
            row = src.execute(
                "SELECT id, tenant, profile, create_digest, phase, revision, body "
                "FROM home.managed_runs WHERE id=%s",
                (big,),
            ).fetchone()
            dst.execute(
                "INSERT INTO home.managed_runs(id,tenant,profile,create_digest,phase,revision,body)"
                " VALUES (%s,%s,%s,%s,%s,%s,%s)",
                row,
            )
        big_run = runs.journal.get(big)
        big_source = runs.drafts.artifacts._folder(
            big_run["source"]["kind"], big_run["source"]["id"]
        )
        weights = f"/v1/managed-runs/{big}/files/merged/model.safetensors"
        whole = both("GET", weights, 200)["body"]
        assert len(whole) == 48 * 1024 * 1024
        hidden = big_source / "manifest.hidden"
        received, cut = 0, False
        try:
            with candidate.stream("GET", weights, headers=auth) as response:
                assert response.status_code == 200
                for block in response.iter_bytes(64 * 1024):
                    received += len(block)
                    if not hidden.exists():
                        (big_source / "manifest.json").rename(hidden)
        except httpx.TransportError:
            cut = True
        finally:
            hidden.rename(big_source / "manifest.json")
        assert cut and received < len(whole)
        both("GET", f"/v1/managed-runs/{big}/artifact", 200)

        # A changed source or saved record blocks every read, and nothing is authorized.
        run = runs.journal.get(identifier)
        source = run["source"]
        payload = runs.drafts.artifacts._folder(source["kind"], source["id"]) / source["file"]
        original = payload.read_bytes()
        payload.write_bytes(b"changed\n")
        both("GET", f"{base}/artifact", 422)
        both("GET", f"{base}/files/merged/config.json", 422)
        payload.write_bytes(original)
        both("GET", f"{base}/artifact", 200)

        for side in (python, go):
            with psycopg.connect(side.database_url) as conn:
                conn.execute(
                    "UPDATE home.managed_runs SET body = replace(body, 'owned-model', 'renamed')"
                )
        both("GET", f"{base}/artifact", 409)
        both("GET", f"{base}/adapter/adapter_config.json", 409)
        for side in (python, go):
            with psycopg.connect(side.database_url) as conn:
                conn.execute(
                    "UPDATE home.managed_runs SET body = replace(body, 'renamed', 'owned-model')"
                )
        both("GET", f"{base}/artifact", 200)
        for side in (python, go):
            with psycopg.connect(side.database_url) as conn:
                conn.execute("UPDATE home.managed_profiles SET body = '{}'")
        both("GET", f"{base}/artifact", 409)
        both("GET", f"{base}/files/merged/config.json", 409)


def test_checkpoint_share_reads(operator, access, another_database):
    """Who a saved model is shared with, and each grant's history, read the same in Go."""
    settings, sign, _, _ = access
    python = replace(settings, data_dir=settings.data_dir / "python" / "artifacts")
    go = replace(
        settings, data_dir=settings.data_dir / "go" / "artifacts", database_url=another_database()
    )
    run, project, quiet = uuid4().hex, "ws-" + "1" * 16, "ws-" + "2" * 16
    grants = [uuid4().hex for _ in range(22)]
    for side in (python, go):
        side.data_dir.mkdir(parents=True)
        db.database(side.database_url)
        realm = WorkspaceDirectory(side).realm
        with psycopg.connect(side.database_url) as conn:
            conn.execute(
                "UPDATE control.workspace_members SET id='owner' "
                "WHERE realm=%s AND space='home' AND email='operator@example.com'",
                (realm,),
            )
            for space, name in ((project, "Document Lab"), (quiet, "Archive")):
                conn.execute(
                    "INSERT INTO control.workspaces(id, name, normalized) VALUES (%s,%s,%s)",
                    (space, name, name.lower()),
                )
                conn.execute("SELECT control.provision_workspace(%s)", (space.replace("-", "_"),))
            members = [
                ("home", "viewer@example.com", "viewer", "viewer", "active"),
                (project, "operator@example.com", "target-admin", "admin", "active"),
                (quiet, "operator@example.com", "pending-admin", "admin", "pending"),
                (project, "guest@example.com", "guest", "admin", "active"),
            ]
            for space, email, identifier, role, status in members:
                conn.execute(
                    "INSERT INTO control.workspace_members VALUES (%s,%s,%s,%s,%s,%s,NULL,0)",
                    (realm, space, email, identifier, role, status),
                )
            for number, grant in enumerate(grants):
                conn.execute(
                    "INSERT INTO control.checkpoint_shares(id, realm, tenant, run_id, "
                    "artifact_sha256, project, target, grantor, target_admin, submitted_by, "
                    "permissions, created_at, expires_at, allowance_micro, committed_micro, "
                    "revoked_at) VALUES (%s,%s,%s,%s,%s,'document-lab',%s,'owner','target-admin',"
                    "%s,%s,1000,9000,%s,%s,%s)",
                    (
                        grant,
                        realm,
                        settings.tenant,
                        run,
                        "c" * 64,
                        project if number % 3 else quiet,
                        None if number % 2 else "member-7",
                        '["evaluate", "inspect"]' if number % 4 else '["inspect"]',
                        0 if number % 4 == 0 else 1_500_000,
                        250_000 if number % 4 else 0,
                        2000 + number if number % 5 == 0 else None,
                    ),
                )
            # Another run, another workspace's tenant, and another realm are never listed.
            conn.execute(
                "INSERT INTO control.checkpoint_shares(id, realm, tenant, run_id, "
                "artifact_sha256, project, target, grantor, target_admin, permissions, "
                "created_at, expires_at, allowance_micro) VALUES "
                "(%s,%s,%s,%s,%s,'x',%s,'owner','target-admin','[\"inspect\"]',1,9,0),"
                "(%s,%s,%s,%s,%s,'x',%s,'owner','target-admin','[\"inspect\"]',1,9,0)",
                (
                    uuid4().hex,
                    realm,
                    settings.tenant,
                    uuid4().hex,
                    "d" * 64,
                    project,
                    uuid4().hex,
                    "other-realm",
                    settings.tenant,
                    run,
                    "d" * 64,
                    project,
                ),
            )
            foreign = "f" * 32
            conn.execute(
                "INSERT INTO control.checkpoint_shares(id, realm, tenant, run_id, "
                "artifact_sha256, project, target, grantor, target_admin, permissions, "
                "created_at, expires_at, allowance_micro) VALUES "
                "(%s,%s,'another-tenant',%s,%s,'x',%s,'owner','target-admin','[\"inspect\"]',1,9,0)",
                (foreign, realm, run, "d" * 64, project),
            )
            for number in range(60):
                action = ("view", "grant", "evaluate", "serve", "revoke")[number % 5]
                conn.execute(
                    "INSERT INTO control.checkpoint_share_events(grant_id, at, member, action, "
                    "session_id, committed_micro) VALUES (%s,%s,%s,%s,%s,%s)",
                    (
                        grants[0],
                        5000 + number,
                        "owner" if number % 2 else "guest",
                        action,
                        f"{number:032x}" if action in {"evaluate", "serve"} else None,
                        number * 10 if action in {"evaluate", "serve"} else None,
                    ),
                )
            conn.execute(
                "INSERT INTO control.checkpoint_share_events(grant_id, at, member, action) "
                "VALUES (%s,7000,'owner','grant')",
                (grants[1],),
            )
    issuer = "https://test-company.cloudflareaccess.com/cdn-cgi/access/certs"
    key = json.load(urllib.request.build_opener().open(urllib.request.Request(issuer), 5))["keys"][
        0
    ]
    with (
        TestClient(create_app(python)) as reference,
        go_client(operator, go, False, json.dumps(key)) as candidate,
    ):
        assertion = "Cf-Access-Jwt-Assertion"

        def check(path, status, token=None, **headers):
            headers = {assertion: token or sign(), **headers}
            return paired(reference, candidate, python, go, "GET", path, headers, status)

        root = f"/v1/managed-runs/{run}/shares"
        first = observe(reference, python, "GET", root, headers={assertion: sign()})
        assert first["status"] == 200 and len(first["body"]["items"]) == 20
        assert first["body"]["targets"] == [{"id": project, "name": "Document Lab"}]
        check(root, 200)
        cursor = first["body"]["next_before"]
        assert cursor
        check(f"{root}?before={cursor}", 200)
        check(f"{root}?before=1", 200)
        check(f"{root}?before=9223372036854775807", 200)
        check(f"{root}?before=3.0", 200)
        check(f"/v1/managed-runs/{uuid4().hex}/shares", 200)
        # Paths and cursors FastAPI rejects.
        for bad in ("0", "-4", "abc", "", "1.5", "99999999999999999999", "-99999999999999999999"):
            check(f"{root}?before={bad}", 422)
        check(f"{root}?before=7&before=x", 422)
        check(f"{root}?before=x&before=7", 200)
        check("/v1/managed-runs/not-a-run/shares", 422)

        history = f"/v1/checkpoint-grants/{grants[0]}/history"
        page = observe(reference, python, "GET", history, headers={assertion: sign()})
        assert page["status"] == 200 and len(page["body"]["items"]) == 50
        check(history, 200)
        check(f"{history}?before={page['body']['next_before']}", 200)
        check(f"{history}?before=2", 200)
        check(f"/v1/checkpoint-grants/{grants[1]}/history", 200)
        check(f"/v1/checkpoint-grants/{grants[2]}/history", 200)
        check(f"/v1/checkpoint-grants/{uuid4().hex}/history", 403)
        check(f"/v1/checkpoint-grants/{foreign}/history", 403)
        check("/v1/checkpoint-grants/nope/history", 422)
        check(f"{history}?before=0", 422)

        # Only an active administrator of the home workspace may look.
        viewer = sign(email="viewer@example.com")
        for path in (root, history):
            check(path, 403, viewer)
            for headers in ({}, {"Authorization": "Bearer wrong"}, {"Authorization": "Basic eA=="}):
                response = observe(reference, python, "GET", path, headers=headers)
                other = observe(candidate, go, "GET", path, headers=headers)
                assert response["status"] == other["status"] == 401, (response, other)
            bearer = {"Authorization": "Bearer " + settings.token}
            paired(reference, candidate, python, go, "GET", path, bearer, 403)
        # A project workspace has no sharing console, and the other methods stay with Python.
        check(f"/w/{project}{root}", 404)
        check(f"/w/{project}{history}", 404)


def test_trace_backed_source_eligibility(operator, settings, environment, inbox, another_database):
    """Linked trace approvals decide eligibility the same way in Go as in Python."""
    traces = inbox[0]
    records = inbox[2]
    manifest = environment[1]
    python = settings
    go = replace(settings, database_url=another_database())
    db.database(go.database_url)
    tables = ["trace_owner", "traces", "trace_events", "trace_exports", "comparison_trace_sources"]
    advance_sequences(python)
    copy_trace_tables(python, go, tables)
    advance_sequences(python, go)
    auth = {"Authorization": "Bearer " + settings.token}
    path = f"/v1/data/artifacts/environments/{manifest['id']}"
    with (
        TestClient(create_app(python)) as reference,
        go_client(operator, go, False) as candidate,
    ):

        def both(state, usable):
            expected = settle(observe(reference, python, "GET", path, headers=auth))
            actual = settle(observe(candidate, go, "GET", path, headers=auth))
            assert expected["status"] == 200, expected["body"]
            compare(expected, actual)
            eligibility = expected["body"]["source_eligibility"]
            assert (eligibility["state"], eligibility["usable"]) == (state, usable), eligibility
            return eligibility

        def download(status):
            """A file download is authorized, and recorded on every linked trace, or refused."""
            file = f"{path}/files/{sorted(manifest['files'])[0]}"
            expected = settle(observe(reference, python, "GET", file, headers=auth))
            actual = settle(observe(candidate, go, "GET", file, headers=auth))
            assert expected["status"] == status, expected["body"]
            compare(expected, actual)
            events = [row for row in expected["added"] if "trace_events" in str(row)]
            assert bool(events) == (status == 200)
            assert bool(expected["added"]) == (status == 200)

        assert both("eligible", True)["traces"]
        download(200)

        def states(eligibility):
            return {item["id"]: item["state"] for item in eligibility["traces"]}

        def mutate(statement, *params):
            for side in (python, go):
                with psycopg.connect(side.database_url) as conn:
                    conn.execute(statement, params)

        # The stored snapshot must still match the receipt and the traces' reviews.
        mutate("UPDATE home.trace_exports SET digest = %s", "0" * 64)
        both("blocked", False)
        mutate(
            "UPDATE home.trace_exports SET digest = %s", manifest["trace_source"]["snapshot_digest"]
        )
        both("eligible", True)
        mutate("UPDATE home.trace_owner SET tenant = 'someone-else'")
        both("blocked", False)
        mutate("UPDATE home.trace_owner SET tenant = %s", settings.tenant)

        # Expiry and withdrawal block the source, and name the traces responsible.
        mutate(
            "UPDATE home.traces SET expires_at = %s WHERE id = %s",
            "2000-01-01T00:00:00.000000+00:00",
            records[0]["id"],
        )
        assert states(both("blocked", False))[records[0]["id"]] == "expired"
        mutate(
            "UPDATE home.traces SET expires_at = %s WHERE id = %s",
            records[0]["expires_at"],
            records[0]["id"],
        )
        both("eligible", True)
        traces.revoke(records[0]["id"], withdraw(records[0]))
        for table in ("traces", "trace_events"):
            with psycopg.connect(go.database_url) as conn:
                conn.execute(f"TRUNCATE home.{table} CASCADE")
        advance_sequences(python)
        copy_trace_tables(python, go, ["traces", "trace_events"])
        assert states(both("blocked", False))[records[0]["id"]] == "withdrawn"
        download(409)


def test_mcp_operator_contract(operator, settings, another_database):
    """Compare the projections seen by the same bridge on both HTTP backends."""
    import asyncio

    from faraday_compute.mcp.operator import Operator
    from faraday_compute.mcp.server import call

    python = replace(settings, data_dir=settings.data_dir / "python" / "artifacts")
    go = replace(
        settings, data_dir=settings.data_dir / "go" / "artifacts", database_url=another_database()
    )
    for side in (python, go):
        side.data_dir.mkdir(parents=True)
        db.database(side.database_url)

    async def exercise(url, token, transport=None):
        op = Operator(url, token, "home", transport=transport)
        async with op.http:
            results = {}
            for name, args in (
                ("list_compute_targets", {}),
                ("training_catalog", {}),
                ("list_endpoints", {}),
                ("quote_inference", {"model": "absent", "prompts": ["hi"], "max_tokens": 10}),
                ("quote_training", {"name": "trial", "dataset": "a" * 64, "method": "sft"}),
                ("preview_synthetic", {"task": "compare", "left": "A", "right": "B", "count": 1}),
                ("unknown", {}),
            ):
                reply = await call(op, name, args)
                results[name] = (reply.is_error, reply.content[0].text)
            return results

    app = create_app(python)
    with TestClient(app), go_client(operator, go, False) as candidate:
        for token in (settings.token, "wrong" * 10):
            expected = asyncio.run(
                exercise("http://localhost", token, httpx.ASGITransport(app=app))
            )
            actual = asyncio.run(exercise(str(candidate.base_url), token))
            assert actual == expected


def test_mcp_service_map():
    from faraday_compute.mcp.account import DIRECTORY_TOOLS
    from faraday_compute.mcp.server import TOOLS

    mapping = Path(__file__).resolve().parents[1] / "backend" / "MCP.md"
    mapped = Counter(
        tool
        for line in mapping.read_text().splitlines()
        if line.startswith("| ")
        and line.split("|")[2].strip() in {"Go", "Bridge", "Partial", "Pending"}
        for tool in line.split("|")[3].split()
    )
    assert mapped == Counter(set(TOOLS) | set(DIRECTORY_TOOLS) | {"preview_media"})


def test_learning_workflows(operator, settings):
    from test_decisions import policy as decision_policy
    from test_decisions import report_and_policy
    from test_learning import build

    from faraday_compute.benchmark_store import BenchmarkService
    from faraday_compute.decision_models import DecisionPolicy
    from faraday_compute.decisions import DecisionService, score_report
    from faraday_compute.learning_demo import demo_inputs
    from faraday_compute.learning_models import Activation
    from faraday_compute.portable_runtime import content_digest

    decisions = DecisionService(settings)
    learning = decisions.learning
    correction = demo_inputs()[0].model_dump()
    correction["reason"] = "Reviewed <quote> • café"
    base = "/v1/learning"
    with go_client(operator, settings, False) as go:
        assert go.get(base + "/corrections").status_code == 401
        go.headers["Authorization"] = f"Bearer {settings.token}"

        exercised = set()

        def record_success(response):
            if response.is_success:
                exercised.add((response.request.method, response.request.url.path))

        go.event_hooks["response"].append(record_success)

        def check(path, expected):
            response = go.get(path)
            assert response.status_code == 200, response.text
            assert response.json() == expected

        path = base + "/corrections"
        check(path, [])
        assert go.post(path, json={**correction, "scope": {"x": "*"}}).status_code == 422
        response = go.post(path, json=correction)
        assert response.status_code == 201, response.text
        record = response.json()
        assert record["digest"] == content_digest(correction)
        key = record["id"]
        assert learning.correction(key) == record
        review = {"digest": record["digest"], "reviewer": "test"}
        url = f"{path}/{key}/review"
        assert go.post(url, json={**review, "digest": "0" * 64}).status_code == 409
        with ThreadPoolExecutor(max_workers=2) as pool:
            attempts = list(pool.map(lambda _: go.post(url, json=review).status_code, range(2)))
        assert sorted(attempts) == [200, 409]
        approved = learning.correction(key)
        check(path, [approved])
        check(f"{path}/{key}", approved)
        events = learning.events(key)
        assert [row["action"] for row in events] == ["correction_recorded", "approved"]
        check(f"{base}/events/{key}", events)

        cap = build(learning, [approved])
        key = cap["id"]
        path = f"{base}/capabilities/{key}"
        check(base + "/capabilities", [cap])
        check(path, cap)
        check(path + "/bundle", {k: cap[k] for k in ("digest", "content")})
        query = dict(name="quoting", workflow=correction["workflow"], scope=correction["scope"])
        assert go.post(path + "/preview", json=query).json()["lessons"] == cap["content"]["lessons"]
        other = {**query, "scope": {"application": "other"}}
        assert go.post(path + "/preview", json=other).json()["lessons"] == []
        assert go.post(base + "/context", json=query).status_code == 404
        report = learning.save_report(
            key,
            dict(
                capability_digest=cap["digest"],
                gate_passed=True,
                evidence_kind="customer",
                transport="http",
            ),
        )
        check(base + "/reports", [report])
        check(base + "/reports/" + report["id"], report)
        approval = Activation(
            digest=cap["digest"], report_id=report["id"], reviewer="test"
        ).model_dump()
        failed = learning.save_report(key, {**report, "gate_passed": False})
        assert (
            go.post(path + "/activate", json={**approval, "report_id": failed["id"]}).status_code
            == 409
        )
        assert go.post(path + "/activate", json=approval).json() == learning.capability(key)
        assert go.post(base + "/context", json=query).json() == learning.context(**query)
        replacement = build(learning, [approved])
        replacement_path = base + "/capabilities/" + replacement["id"]
        assert go.post(replacement_path + "/activate", json=approval).status_code == 409
        evidence = learning.save_report(
            replacement["id"], {**report, "capability_digest": replacement["digest"]}
        )
        promote = {**approval, "digest": replacement["digest"], "report_id": evidence["id"]}
        assert go.post(replacement_path + "/activate", json=promote).status_code == 200
        assert learning.capability(key)["status"] == "retired"
        assert learning.events(key)[-1]["action"] == "retired"
        stop = dict(digest=replacement["digest"], reviewer="test", reason="retire")
        assert go.post(replacement_path + "/deactivate", json=stop).json()["status"] == "retired"
        assert go.post(path + "/activate", json=approval).status_code == 409
        assert go.post(base + "/context", json=query).status_code == 404

        policy_record = decisions.create_policy(decision_policy())
        scorecard = decisions._save("scorecards", {"score": 0.95, "policy": policy_record["id"]})
        for item in (policy_record, scorecard):
            path = "/v1/decisions/" + item["kind"]
            check(path, [item])
            check(path + "/" + item["id"], item)
        # A capability Go builds is the one Python would: same lessons and examples.
        spec = {"name": "quoting", "workflow": "quote-review", "correction_ids": [approved["id"]]}
        response = go.post(base + "/capabilities", json=spec)
        assert response.status_code == 201, response.text
        built = response.json()
        assert built == learning.capability(built["id"])
        assert built["status"] == "draft"
        for part in ("lessons", "examples"):
            assert built["content"][part] == cap["content"][part]
        assert (
            go.post(base + "/capabilities", json={**spec, "correction_ids": ["x"]}).status_code
            == 404
        )

        # Its export holds the files Python writes.
        response = go.get(f"{base}/capabilities/{built['id']}/export")
        assert response.status_code == 200, response.text
        assert response.headers["content-type"] == "application/zip"
        with zipfile.ZipFile(io.BytesIO(response.content)) as archive:
            with tempfile.TemporaryDirectory() as scratch:
                destination = Path(scratch) / "bundle"
                learning.export(built["id"], destination)
                names = sorted(item.name for item in destination.iterdir())
                assert sorted(archive.namelist()) == names
                for name in names:
                    assert archive.read(name).decode() == (destination / name).read_text()
        assert [row["action"] for row in learning.events(built["id"])].count("exported") == 2

        # Load tests are journaled by the benchmark recorder and read back unchanged.
        benchmark = BenchmarkService(learning)
        measured = {
            "id": "m1",
            "target": "a",
            "arm": "baseline",
            "phase": "measured",
            "repetition": 1,
            "case_ids": ["c1"],
        }
        run_id, journal = benchmark.recorder(built["id"])
        journal(
            "started",
            {
                "kind": "endpoint_load",
                "schema_version": 1,
                "plan": {
                    "capability_digest": built["digest"],
                    "plan_digest": "p" * 64,
                    "evidence_kind": "customer",
                    "targets": [{"name": "a"}],
                    "load": {"concurrency": 1},
                    "requests_planned": 1,
                    "batches": [measured],
                },
                "transport": "http",
                "status": "incomplete",
                "activation_eligible": False,
                "batches": [],
                "requests": [],
                "elapsed_seconds": 0,
            },
        )
        check(base + "/load-tests", benchmark.list())
        check(f"{base}/load-tests/{run_id}", benchmark.get(run_id))
        assert go.get(base + "/load-tests/missing").status_code == 404

        # A second policy, and a scorecard over a saved report, get the identifiers
        # and contents Python derives from them.
        second = DecisionPolicy.model_validate({**decision_policy().model_dump(), "name": "second"})
        response = go.post("/v1/decisions/policies", json=second.model_dump(mode="json"))
        assert response.status_code == 201, response.text
        assert response.json() == decisions.create_policy(second)
        evidence, _ = report_and_policy()
        evidence.pop("id")
        evidence["decision_policy_digest"] = response.json()["digest"]
        saved = learning.save_report(
            built["id"], {**evidence, "capability_digest": built["digest"], "gate_passed": True}
        )
        request = {"report_id": saved["id"], "policy_id": response.json()["id"]}
        card = go.post("/v1/decisions/scorecards", json=request)
        assert card.status_code == 201, card.text
        assert card.json()["content"] == score_report(saved, response.json())
        assert card.json() == decisions.assess(**request)
        missing = {**request, "policy_id": "0" * 64}
        assert go.post("/v1/decisions/scorecards", json=missing).status_code == 404

        with learning.store.connection() as conn:
            conn.execute("UPDATE decision_records SET body='{}'")
            conn.execute("UPDATE capabilities SET body='{}'")
        assert go.get("/v1/decisions/policies").status_code == 409
        assert go.post(replacement_path + "/preview", json=query).status_code == 422

    # A new inventory entry must exercise a successful request here before this
    # test can pass. A route whose retirement is approved leaves the inventory and
    # its callers together.
    inventory = Path(__file__).resolve().parents[1] / "docs/operator-inventory/routes.json"
    routes = {
        (row["method"], row["path"])
        for row in json.loads(inventory.read_text())
        if row["path"].startswith(("/v1/learning/", "/v1/decisions/"))
    }
    covered = set()
    for method, template in routes:
        pattern = "/".join(
            "[^/]+" if part.startswith("{") else re.escape(part) for part in template.split("/")
        )
        if any(m == method and re.fullmatch(pattern, path) for m, path in exercised):
            covered.add((method, template))
    assert routes - covered == set()
