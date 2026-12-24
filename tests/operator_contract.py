"""Explicitly run by the go-operator CI job. Requires Go and disposable Postgres."""

import hashlib
import re
import subprocess
import time
from collections import Counter
from contextlib import contextmanager
from dataclasses import replace
from pathlib import Path
from threading import Event

import httpx
import psycopg
import pytest
from fastapi.testclient import TestClient
from psycopg import sql

from faraday_compute import db
from faraday_compute.api import create_app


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
def go_client(binary, settings, draining):
    ready = settings.data_dir.parent / "ready"
    env = {
        "FARADAY_DATABASE_URL": settings.database_url,
        "FARADAY_DATA_DIR": str(settings.data_dir),
        "FARADAY_API_TOKEN": settings.token,
        "CONTRACT_READY_FILE": str(ready),
        "CONTRACT_DRAINING": str(int(draining)),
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
    """Exercise positive deltas until the Go operator has a write endpoint."""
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
