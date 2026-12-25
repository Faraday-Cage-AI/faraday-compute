import json
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient

from faraday_compute.api import create_app
from faraday_compute.store import Conflict
from faraday_compute.telemetry import HTTPTraceTransport, TraceClient
from faraday_compute.trace_credentials import (
    TraceCredentialError,
    TraceCredentials,
    TraceCredentialSpec,
)
from faraday_compute.trace_models import CaptureConsent, TraceCapture
from faraday_compute.traces import TraceService


def specification(**changes):
    return TraceCredentialSpec.model_validate(
        dict(
            request_id=str(uuid4()),
            name="order-service",
            capture=dict(
                project="orders",
                workflow="shipment-review",
                evidence_kind="synthetic",
                source_kind="code",
                source_ref="synthetic:order-service",
            ),
            **changes,
        )
    )


def capture(key, **changes):
    return TraceCapture.model_validate({**key["capture"], "trace_id": str(uuid4()), **changes})


def auth(token):
    return {"Authorization": f"Bearer {token}"}


def content_policy():
    return dict(
        fields=["input", "output"],
        retention_days=1,
        redaction_ref="Synthetic fixture",
        policy=dict(
            tenant="demo",
            project="orders",
            principals=["operator"],
            approved_by="operator",
            rights_ref="Synthetic fixture",
            allowed_uses=["evaluation"],
        ),
    )


def test_secret_shown_once_hashed_at_rest_and_attributed(settings):
    svc = TraceCredentials(settings)
    spec = specification()
    key = svc.issue(spec, "operator@example.com")
    assert key["token"].startswith("fct_") and len(key["token"]) == 80
    assert svc.identify(key["token"]) == key["id"]
    record = svc.get(key["id"])
    assert record["created_by"] == "operator@example.com" and record["status"] == "active"
    assert record["events"][0]["actor"] == "operator@example.com"
    assert "token" not in record and "token_hash" not in record
    assert key["token"] not in json.dumps(svc.list())
    with svc.store.connection() as db:
        dump = "\n".join(db.iterdump())
    assert key["token"] not in dump and key["token"].split(".")[1] not in dump
    with pytest.raises(Conflict, match="already exists"):
        svc.issue(spec, "operator@example.com")
    assert len(svc.list()["items"]) == 1
    # The stored hash is not itself a usable credential.
    with pytest.raises(TraceCredentialError):
        svc.identify(dump)


def test_api_ingestion_is_write_only_and_duplicate_receipt_never_exposes_reviews(settings):
    with TestClient(create_app(settings)) as client:
        op = auth(settings.token)
        issued = client.post(
            "/v1/trace-credentials", headers=op, json=specification().model_dump(mode="json")
        )
        assert issued.status_code == 201 and issued.headers["cache-control"] == "no-store"
        key = issued.json()
        headers = auth(key["token"])
        body = capture(key).model_dump(mode="json")
        first = client.post("/v1/traces", headers=headers, json=body)
        assert first.status_code == 201
        assert set(first.json()) == {"id", "trace_id", "status", "digest"}
        second = client.post("/v1/traces", headers=headers, json=body)
        assert second.json() == first.json()
        stored = client.get("/v1/traces/" + first.json()["id"], headers=op).json()
        assert stored["events"][0]["actor"] == "trace-credential:" + key["id"]
        public = client.get("/v1/trace-credentials/" + key["id"], headers=op).json()
        assert public["used"] == 1 and public["last_used_at"]
        # Every other operational route rejects this credential before it can run.
        for path, methods in client.get("/openapi.json").json()["paths"].items():
            if not path.startswith("/v1/"):
                continue
            for method in methods:
                if (path, method) in {
                    ("/v1/traces", "post"),
                    ("/v1/trace-credentials/self", "get"),
                }:
                    continue
                response = client.request(method, path, headers=headers)
                assert response.status_code == 403, (path, method, response.text)


@pytest.mark.parametrize(
    "field,value",
    [
        ("project", "elsewhere"),
        ("workflow", "other"),
        ("source_kind", "erp"),
        ("source_ref", "synthetic:other-service"),
        ("evidence_kind", "customer"),
    ],
)
def test_scope_changes_rejected_without_writes(settings, field, value):
    svc = TraceService(settings)
    key = svc.credentials.issue(specification(), "operator")
    with pytest.raises(TraceCredentialError, match="workload"):
        svc.record(capture(key, **{field: value}), "trace-credential:" + key["id"], key["id"])
    assert svc.list()["items"] == [] and svc.credentials.get(key["id"])["used"] == 0


def test_content_cannot_be_enabled_or_expand_consent(settings):
    svc = TraceService(settings)
    key = svc.credentials.issue(specification(), "operator")
    content = dict(input="Synthetic request", output="Synthetic reply")
    with pytest.raises(TraceCredentialError, match="policy"):
        svc.record(
            capture(key, consent=content_policy(), content=content),
            "trace-credential:" + key["id"],
            key["id"],
        )
    spec = specification()
    spec.capture.consent = CaptureConsent.model_validate(content_policy())
    spec = TraceCredentialSpec.model_validate(spec.model_dump())
    allowed = svc.credentials.issue(spec, "operator")
    body = capture(allowed, content=content)
    for field, value in (("retention_days", 2), ("fields", ["input", "output", "calls"])):
        changed = body.model_dump(mode="json")
        changed["consent"][field] = value
        with pytest.raises(TraceCredentialError):
            svc.record(
                TraceCapture.model_validate(changed),
                "trace-credential:" + allowed["id"],
                allowed["id"],
            )
    changed = body.model_dump(mode="json")
    changed["consent"]["policy"]["allowed_uses"].append("training")
    with pytest.raises(TraceCredentialError):
        svc.record(
            TraceCapture.model_validate(changed), "trace-credential:" + allowed["id"], allowed["id"]
        )
    assert (
        svc.record(body, "trace-credential:" + allowed["id"], allowed["id"])["status"] == "pending"
    )
    assert (
        svc.record(
            capture(allowed, consent=None), "trace-credential:" + allowed["id"], allowed["id"]
        )["status"]
        == "metadata_only"
    )


def test_revoke_serializes_before_capture_and_retries(settings):
    svc = TraceService(settings)
    key = svc.credentials.issue(specification(), "operator")
    body = capture(key)
    identifier = svc.credentials.identify(key["token"])
    # Authentication occurred, but revocation committed before the write transaction.
    svc.credentials.revoke(identifier, "security@example.com")
    with pytest.raises(TraceCredentialError, match="revoked"):
        svc.record(body, "trace-credential:" + identifier, identifier)
    with pytest.raises(TraceCredentialError):
        svc.credentials.identify(key["token"])
    assert svc.list()["items"] == []
    svc.credentials.revoke(identifier, "another-operator")
    record = svc.credentials.get(identifier)
    assert record["revoked_by"] == "security@example.com"
    assert [e["action"] for e in record["events"]] == ["issued", "revoked"]


def test_expiry_fails_authentication_and_inflight_capture(settings, monkeypatch):
    svc = TraceService(settings)
    key = svc.credentials.issue(specification(), "operator")
    monkeypatch.setattr("faraday_compute.trace_credentials.now", lambda: key["expires_at"])
    assert svc.credentials.get(key["id"])["status"] == "expired"
    with pytest.raises(TraceCredentialError):
        svc.credentials.identify(key["token"])
    with pytest.raises(TraceCredentialError):
        svc.record(capture(key), "trace-credential:" + key["id"], key["id"])


def test_limits_are_atomic_and_retries_do_not_consume_capacity(settings):
    svc = TraceService(settings)
    key = svc.credentials.issue(specification(max_records=3, records_per_minute=3), "operator")
    actor = "trace-credential:" + key["id"]
    body = capture(key)
    with ThreadPoolExecutor(max_workers=8) as pool:
        receipts = list(pool.map(lambda _: svc.record(body, actor, key["id"]), range(16)))
    assert len({r["id"] for r in receipts}) == 1

    def attempt(_):
        try:
            svc.record(capture(key), actor, key["id"])
            return True
        except TraceCredentialError:
            return False

    with ThreadPoolExecutor(max_workers=8) as pool:
        assert sum(pool.map(attempt, range(16))) == 2
    assert svc.credentials.get(key["id"])["used"] == 3
    assert svc.credentials.get(key["id"])["status"] == "exhausted"
    assert len(svc.list()["items"]) == 3
    assert svc.record(body, actor, key["id"])["id"] == receipts[0]["id"]


@pytest.mark.parametrize(("second", "wait"), [(0, 60), (12, 48), (59, 1)])
def test_per_minute_limit_resets_and_returns_retry_hint(settings, monkeypatch, second, wait):
    monkeypatch.setattr(
        "faraday_compute.trace_credentials.now",
        lambda: f"2026-12-09T00:00:{second:02d}.999000+00:00",
    )
    with TestClient(create_app(settings)) as client:
        key = client.post(
            "/v1/trace-credentials",
            headers=auth(settings.token),
            json=specification(records_per_minute=1).model_dump(mode="json"),
        ).json()
        headers = auth(key["token"])
        assert (
            client.post(
                "/v1/traces", headers=headers, json=capture(key).model_dump(mode="json")
            ).status_code
            == 201
        )
        body = capture(key).model_dump(mode="json")
        denied = client.post("/v1/traces", headers=headers, json=body)
        assert denied.status_code == 429 and denied.headers["retry-after"] == str(wait)
        available = client.get("/v1/trace-credentials/self", headers=headers).json()
        assert available["retry_after_seconds"] == wait and available["minute_remaining"] == 0
        monkeypatch.setattr(
            "faraday_compute.trace_credentials.now", lambda: "2026-12-09T00:01:00+00:00"
        )
        assert client.post("/v1/traces", headers=headers, json=body).status_code == 201


def test_cannot_impersonate_other_producer_or_read_its_receipt(settings):
    svc = TraceService(settings)
    first = svc.credentials.issue(specification(), "operator")
    second = svc.credentials.issue(specification(), "operator")
    body = capture(first)
    svc.record(body, "trace-credential:" + first["id"], first["id"])
    with pytest.raises(TraceCredentialError, match="producer"):
        svc.record(body, "trace-credential:" + second["id"], second["id"])
    assert svc.credentials.get(second["id"])["used"] == 0


def test_token_redaction_and_wrong_tenant_and_corrupt_policy(settings):
    svc = TraceService(settings)
    key = svc.credentials.issue(specification(), "operator")
    with pytest.raises(Conflict, match="another tenant"):
        TraceCredentials(replace(settings, tenant="other"))
    body = capture(key, consent=content_policy(), content={"input": key["token"]})
    record = svc.record(body)  # Trusted operator confirms new token format is sanitized.
    assert record["redactions"] and key["token"] not in json.dumps(record)
    with svc.store.connection() as db:
        db.execute("UPDATE trace_credentials SET spec='{}' WHERE id=?", (key["id"],))
    with pytest.raises(TraceCredentialError):
        svc.credentials.identify(key["token"])
    assert svc.credentials.list()["errors"]
    assert svc.credentials.revoke(key["id"], "operator")["status"] == "revoked"


def test_sdk_uses_scoped_token_and_optional_access_headers(monkeypatch):
    monkeypatch.setenv("TRACE_KEY", "synthetic-key-only" * 3)
    monkeypatch.setenv("CF_ID", "fixture.access")
    monkeypatch.setenv("CF_SECRET", "fixture-secret")
    sent = []

    class Response:
        status = 201

        def __enter__(self):
            return self

        def __exit__(self, *_):
            pass

    class Opener:
        def open(self, request, timeout):
            sent.append(request)
            return Response()

    monkeypatch.setattr("urllib.request.build_opener", lambda *args: Opener())
    with TraceClient(
        "https://operator.example.com",
        token_env="TRACE_KEY",
        access_client_id_env="CF_ID",
        access_client_secret_env="CF_SECRET",
    ) as client:
        with client.workload(**specification().capture.model_dump()).trace():
            pass
        assert client.flush() and client.stats()["delivered"] == 1
    headers = dict((k.lower(), v) for k, v in sent[0].header_items())
    assert headers["cf-access-client-id"] == "fixture.access"
    assert headers["cf-access-client-secret"] == "fixture-secret"
    assert headers["authorization"] == "Bearer " + "synthetic-key-only" * 3
    assert "fixture-secret" not in sent[0].full_url and b"fixture-secret" not in sent[0].data
    for url, id_env, secret_env in (
        ("http://127.0.0.1:8080", "CF_ID", "CF_SECRET"),
        ("https://operator.example.com", "CF_ID", None),
        ("https://operator.example.com", "CF_ID", "MISSING"),
    ):
        with pytest.raises(ValueError):
            HTTPTraceTransport(
                url, "TRACE_KEY", access_client_id_env=id_env, access_client_secret_env=secret_env
            )


@pytest.mark.parametrize(
    "field,value",
    [
        ("expires_in_hours", 0),
        ("expires_in_hours", 721),
        ("max_records", True),
        ("records_per_minute", 1.5),
        ("records_per_minute", 1001),
    ],
)
def test_credential_limits_are_bounded_integers(field, value):
    with pytest.raises(ValueError):
        specification(**{field: value})


@pytest.mark.parametrize("field", ["code_revision", "model", "release"])
def test_pinned_provenance_enforced(settings, field):
    svc = TraceService(settings)
    spec = specification()
    setattr(spec.capture, field, "approved-version")
    key = svc.credentials.issue(spec, "operator")
    with pytest.raises(TraceCredentialError, match="provenance"):
        svc.record(
            capture(key, **{field: "other-version"}), "trace-credential:" + key["id"], key["id"]
        )


def test_changed_expiry_is_detected_and_creation_body_is_bounded(settings):
    svc = TraceCredentials(settings)
    key = svc.issue(specification(), "operator")
    with svc.store.connection() as db:
        db.execute("UPDATE trace_credentials SET expires_at='2999-01-01' WHERE id=?", (key["id"],))
    with pytest.raises(TraceCredentialError):
        svc.identify(key["token"])
    with TestClient(create_app(settings)) as client:
        response = client.post(
            "/v1/trace-credentials", headers=auth(settings.token), content="x" * 65537
        )
        assert response.status_code == 413


def test_revocation_blocks_retry_but_does_not_withdraw_existing_trace(settings):
    svc = TraceService(settings)
    key = svc.credentials.issue(specification(), "operator")
    body = capture(key)
    row = svc.record(body, "trace-credential:" + key["id"], key["id"])
    svc.credentials.revoke(key["id"], "operator")
    with pytest.raises(TraceCredentialError):
        svc.record(body, "trace-credential:" + key["id"], key["id"])
    assert svc.get(row["id"])["status"] == "metadata_only"
