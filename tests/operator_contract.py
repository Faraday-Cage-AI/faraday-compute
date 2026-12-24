"""Explicitly run by the go-operator CI job. Requires Go and disposable Postgres."""

import hashlib
import json
import re
import subprocess
import time
import urllib.request
from collections import Counter
from contextlib import contextmanager
from dataclasses import replace
from datetime import UTC, datetime
from pathlib import Path
from threading import Event
from unittest.mock import patch

import httpx
import psycopg
import pytest
from cryptography.hazmat.primitives.asymmetric import rsa
from fastapi.testclient import TestClient
from psycopg import sql
from test_access import access as access_fixture
from test_inference import config
from test_inference import wire as wire_fixture
from test_inference_credentials import policy
from test_trace_credentials import specification
from test_trace_outcomes import observation
from test_traces import capture, review, selection, withdraw

from faraday_compute import comparison_traces, db
from faraday_compute.api import create_app
from faraday_compute.inference import InferenceService
from faraday_compute.inference_credentials import InferenceCredentials, InferenceCredentialSpec
from faraday_compute.trace_credentials import TraceCredentials
from faraday_compute.traces import TraceService
from faraday_compute.workspaces import WorkspaceDirectory

access = access_fixture
wire = wire_fixture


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
def go_client(binary, settings, draining, public_key=""):
    ready = settings.data_dir.parent / "ready"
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
