import asyncio
import io
import json
import zipfile
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient
from pydantic import ValidationError
from test_traces import capture, review, selection, withdraw

from faraday_compute.api import create_app
from faraday_compute.db import DatabaseUnavailable
from faraday_compute.store import Conflict
from faraday_compute.telemetry import DeliveryError, TraceClient
from faraday_compute.trace_credentials import TraceCredentialError, TraceCredentialSpec
from faraday_compute.trace_models import TraceCapture, TraceOutcome
from faraday_compute.traces import TraceService


@pytest.fixture
def inbox(settings):
    service = TraceService(settings)
    data = capture()
    data.consent.fields.append("outcomes")
    data = TraceCapture.model_validate(data.model_dump())
    parent = service.record(data)
    return service, data, parent


def observation(data, **changes):
    return TraceOutcome.model_validate(
        dict(
            outcome_id=str(uuid4()),
            project=data.project,
            trace_id=str(data.trace_id),
            signal="shipment-held",
            value="failure",
            basis="system_record",
            observed_at=datetime.now(UTC).isoformat(),
            evidence_ref="synthetic:erp-event-42",
            note="The order was held because of its credit status.",
            **changes,
        )
    )


def replace_outcome(event, **changes):
    return TraceOutcome.model_validate({**event.model_dump(), **changes})


def credential(service, data, **limits):
    policy = data.model_dump(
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
        }
    )
    return service.credentials.issue(
        TraceCredentialSpec(
            request_id=uuid4(),
            name="synthetic-events",
            capture=policy,
            **limits,
        ),
        "operator",
    )


def auth(token):
    return {"Authorization": "Bearer " + token}


def test_later_outcome_binds_original_without_changing_it(inbox):
    service, data, parent = inbox
    result = service.outcomes.record(observation(data), "outcome-operator")
    saved = service.get(parent["id"])
    assert (saved["body"], saved["digest"], saved["status"], saved["expires_at"]) == (
        parent["body"],
        parent["digest"],
        parent["status"],
        parent["expires_at"],
    )
    item = saved["outcomes"]["items"][0]
    assert item["actor"] == "outcome-operator" and item["trace_digest"] == parent["digest"]
    assert item["body"]["basis"] == "system_record"
    assert item["body"]["note"] and "note" not in json.dumps(result)
    assert saved["review"] is None
    assert saved["events"][-1]["action"] == "outcome_recorded"
    assert "credit status" not in json.dumps(saved["events"])
    assert "outcomes" not in service.list()["items"][0]


def test_idempotent_retry_concurrent_recording_and_different_evidence(inbox):
    service, data, parent = inbox
    event = observation(data)
    with ThreadPoolExecutor(max_workers=4) as pool:
        receipts = list(pool.map(lambda _: service.outcomes.record(event), range(8)))
    assert all(r == receipts[0] for r in receipts)
    assert len(service.get(parent["id"])["outcomes"]["items"]) == 1
    with pytest.raises(Conflict, match="different evidence"):
        service.outcomes.record(replace_outcome(event, value="success"))


def test_correction_retains_original_and_rejects_forks_or_wrong_signal(inbox):
    service, data, parent = inbox
    original = service.outcomes.record(observation(data))
    replacement = replace_outcome(observation(data), value="success", supersedes=original["id"])
    corrected = service.outcomes.record(replacement, "reviewer")
    with pytest.raises(Conflict, match="already replaced"):
        service.outcomes.record(replace_outcome(replacement, outcome_id=uuid4()))
    with pytest.raises(Conflict, match="same signal"):
        service.outcomes.record(
            replace_outcome(observation(data), signal="another-signal", supersedes=corrected["id"])
        )
    rows = service.get(parent["id"])["outcomes"]["items"]
    assert [r["body"]["value"] for r in rows] == ["failure", "success"]
    assert rows[1]["supersedes"] == rows[0]["id"]


@pytest.mark.parametrize("condition", ["expired", "revoked", "no-permission"])
def test_parent_retention_and_permission_cannot_be_extended(inbox, condition):
    service, data, parent = inbox
    if condition == "no-permission":
        data.consent.fields.remove("outcomes")
        data.trace_id = uuid4()
        parent = service.record(data)
    else:
        service.outcomes.record(observation(data))
        if condition == "revoked":
            service.revoke(parent["id"], withdraw(parent))
        else:
            with service.store.connection() as db:
                db.execute("UPDATE traces SET expires_at='2000-01-01' WHERE id=?", (parent["id"],))
            service.purge()
    with pytest.raises((Conflict, TraceCredentialError)):
        service.outcomes.record(observation(data))
    saved = service.get(parent["id"])
    assert saved["outcomes"]["items"] == []
    if condition != "no-permission":
        with service.store.connection() as db:
            assert db.execute("SELECT body FROM trace_outcomes").fetchone()[0] is None
        assert "credit status" not in json.dumps(saved)


def test_review_requires_seen_outcomes_and_exports_only_the_human_target(inbox):
    service, data, parent = inbox
    initial = service.get(parent["id"])
    event = service.outcomes.record(observation(data))
    for digest in [None, initial["outcomes"]["digest"]]:
        with pytest.raises(Conflict, match="New outcomes"):
            service.review(parent["id"], review(parent, outcomes_digest=digest))
    current = service.get(parent["id"])
    approved = service.review(
        parent["id"], review(parent, outcomes_digest=current["outcomes"]["digest"])
    )
    assert approved["review"]["outcome_references"] == [
        {"id": event["id"], "digest": event["digest"]}
    ]
    exported = service.export(selection(approved))
    archive = service.download(exported["id"])
    with zipfile.ZipFile(io.BytesIO(archive)) as zipped:
        tasks = zipped.read("tasks.jsonl").decode()
        assert "credit status" not in tasks and "system_record" not in tasks
        assert event["digest"] in zipped.read("lineage.json").decode()
    before = approved["review"]
    service.outcomes.record(replace_outcome(observation(data), value="success"))
    after = service.get(parent["id"])
    assert after["review"] == before and after["status"] == "approved"
    assert after["outcomes"]["digest"] != after["review"]["outcomes_digest"]
    assert service.export(selection(approved))["id"] == exported["id"]


def test_legacy_trace_and_review_retry_remain_readable(inbox):
    service, _, _ = inbox
    data = capture()
    parent = service.record(data)
    approved = service.review(parent["id"], review(parent))
    # Existing review JSON lacks the new optional field; hashes are checked as stored.
    from faraday_compute.portable_runtime import content_digest

    legacy = dict(approved["review"])
    legacy.pop("outcomes_digest")
    legacy.pop("review_digest")
    legacy["review_digest"] = content_digest(legacy)
    with service.store.connection() as db:
        db.execute("UPDATE traces SET review=? WHERE id=?", (json.dumps(legacy), parent["id"]))
    assert service.get(parent["id"])["review"] == legacy
    assert service.record(data)["digest"] == parent["digest"]
    assert service.export(selection(service.get(parent["id"])))["id"]


def test_sdk_redaction_and_mixed_queue_do_not_retry_application_work(inbox):
    service, data, _ = inbox
    # A new request arrives via SDK, then its later result uses a stable event UUID.
    request_id, event_id = uuid4(), uuid4()
    sent, calls = [], []

    def send_trace(payload):
        sent.append("trace")
        service.record(TraceCapture.model_validate_json(payload))

    def send_outcome(payload):
        sent.append(payload)
        service.outcomes.record(TraceOutcome.model_validate_json(payload))
        if len(sent) == 2:
            raise DeliveryError(retryable=True)  # Simulate a lost response after commit.

    key = credential(service, data)
    with TraceClient(transport=send_trace, outcome_transport=send_outcome) as client:
        work = client.workload(**key["capture"])

        @work.observe(
            trace_id=lambda request: request, input=lambda _: "Can it ship?", output=lambda r: r
        )
        async def workflow(request):
            calls.append(request)
            return "No, held."

        assert asyncio.run(workflow(request_id)) == "No, held."
        assert work.outcome(
            trace_id=request_id,
            outcome_id=event_id,
            signal="shipment-held",
            value="failure",
            basis="system_record",
            evidence_ref="synthetic:event-42",
            note="Bearer private-outcome-canary",
        )
        assert client.flush() and client.stats()["delivered"] == 2
    assert calls == [request_id] and sent[0] == "trace" and sent[1] == sent[2]
    assert b"private-outcome-canary" not in sent[1]
    parent = next(r for r in service.list()["items"] if r["trace_id"] == str(request_id))
    item = service.get(parent["id"])["outcomes"]["items"][0]
    assert item["redactions"] > 0 and item["body"]["client_redactions"] > 0


def test_missing_sdk_consent_does_not_inspect_values_and_bad_ids_preserve_work():
    data = capture()
    with TraceClient(transport=lambda _: None) as client:
        work = client.workload(
            **data.model_dump(include={"project", "workflow", "evidence_kind", "source_ref"})
        )
        assert not work.outcome(
            trace_id=object(),
            outcome_id=object(),
            signal=object(),
            value=object(),
            basis=object(),
            evidence_ref=object(),
            note=object(),
        )
        assert client.stats()["accepted"] == 0

        @work.observe(trace_id=lambda: "private-not-a-uuid")
        def function():
            return "unchanged"

        assert function() == "unchanged" and client.stats()["dropped"] == 1


def test_scoped_api_outcomes_are_write_only_and_replacements_keep_workload_scope(inbox, settings):
    service, data, parent = inbox
    key = credential(service, data, max_records=2)
    replacement = credential(service, data)
    event = observation(data).model_dump(mode="json")
    with TestClient(create_app(settings)) as api:
        response = api.post("/v1/trace-outcomes", headers=auth(key["token"]), json=event)
        assert response.status_code == 201 and response.headers["cache-control"] == "no-store"
        assert "note" not in json.dumps(response.json())
        assert (
            api.post("/v1/trace-outcomes", headers=auth(key["token"]), json=event).json()
            == response.json()
        )
        assert service.credentials.get(key["id"])["used"] == 1
        # Same explicit workload/consent is needed, including for a replacement credential.
        event["outcome_id"] = str(uuid4())
        assert (
            api.post(
                "/v1/trace-outcomes", headers=auth(replacement["token"]), json=event
            ).status_code
            == 201
        )
        for path, methods in api.get("/openapi.json").json()["paths"].items():
            if not path.startswith("/v1/"):
                continue
            for method in methods:
                if method == "post" and path in {"/v1/traces", "/v1/trace-outcomes"}:
                    continue
                if method == "get" and path == "/v1/trace-credentials/self":
                    response = api.get(path, headers=auth(key["token"]))
                    assert response.status_code == 200
                    assert response.json()["credential_id"] == key["id"]
                    continue
                assert api.request(method, path, headers=auth(key["token"])).status_code == 403
        wrong = {**event, "outcome_id": str(uuid4()), "project": "another-project"}
        assert (
            api.post("/v1/trace-outcomes", headers=auth(key["token"]), json=wrong).status_code
            == 404
        )
    saved = service.get(parent["id"])
    assert saved["outcomes"]["items"][0]["actor"] == "trace-credential:" + key["id"]


@pytest.mark.parametrize("change", ["source", "permission", "revoked", "expired", "exhausted"])
def test_credential_mismatch_or_lifecycle_blocks_without_outcome_write(inbox, settings, change):
    service, data, parent = inbox
    if change == "source":
        data.source_ref = "synthetic:different-service"
    if change == "permission":
        data.consent.fields.remove("outcomes")
    key = credential(service, data, max_records=1)
    if change == "revoked":
        service.credentials.revoke(key["id"], "operator")
    if change == "expired":
        with service.store.connection() as db:
            db.execute(
                "UPDATE trace_credentials SET expires_at='2000-01-01' WHERE id=?", (key["id"],)
            )
    if change == "exhausted":
        service.outcomes.record(observation(data), "trace-credential:" + key["id"], key["id"])
    with TestClient(create_app(settings)) as api:
        response = api.post(
            "/v1/trace-outcomes",
            headers=auth(key["token"]),
            json=observation(data).model_dump(mode="json"),
        )
        assert response.status_code in {401, 403, 409}
    assert len(service.get(parent["id"])["outcomes"]["items"]) == (
        1 if change == "exhausted" else 0
    )


def test_validation_capacity_integrity_and_transaction_failure(inbox, settings, monkeypatch):
    service, data, parent = inbox
    with pytest.raises(ValidationError):
        replace_outcome(observation(data), observed_at="2026-12-09T00:00:00")
    with pytest.raises(ValidationError):
        replace_outcome(observation(data), observed_at=datetime.now(UTC) + timedelta(days=1))
    with TestClient(create_app(settings)) as api:
        response = api.post(
            "/v1/trace-outcomes", headers=auth(settings.token), content=b"x" * 16385
        )
        assert response.status_code == 413
        response = api.post(
            "/v1/trace-outcomes",
            headers=auth(settings.token),
            json={"note": "validation-secret-canary"},
        )
        assert response.status_code == 422 and "validation-secret-canary" not in response.text
    original_event = service._event

    def unavailable(*args, **kwargs):
        raise DatabaseUnavailable("private-storage-canary")

    monkeypatch.setattr(service, "_event", unavailable)
    with pytest.raises(DatabaseUnavailable):
        service.outcomes.record(observation(data))
    assert service.get(parent["id"])["outcomes"]["items"] == []
    monkeypatch.setattr(service, "_event", original_event)
    for _ in range(16):
        service.outcomes.record(observation(data))
    with pytest.raises(Conflict, match="16-outcome"):
        service.outcomes.record(observation(data))
    with service.store.connection() as db:
        db.execute(
            "UPDATE trace_outcomes SET body='{}' "
            "WHERE rowid=(SELECT MIN(rowid) FROM trace_outcomes)"
        )
    with pytest.raises(Conflict, match="integrity"):
        service.get(parent["id"])
    # Withdrawal removes even damaged outcome content without requiring it to parse.
    service.revoke(parent["id"], withdraw(parent))
    assert service.get(parent["id"])["outcomes"]["items"] == []


def test_trace_and_outcomes_share_quota_and_duplicate_is_free(inbox, monkeypatch):
    service, data, _ = inbox
    quota_time = datetime.now(UTC)
    monkeypatch.setattr("faraday_compute.trace_credentials.now", lambda: quota_time.isoformat())
    key = credential(service, data, max_records=3, records_per_minute=2)
    data.trace_id = uuid4()
    parent = service.record(data, "producer", key["id"])
    event = observation(data)
    receipt = service.outcomes.record(event, "producer", key["id"])
    assert service.credentials.get(key["id"])["used"] == 2
    assert service.outcomes.record(event, "producer", key["id"]) == receipt
    with pytest.raises(TraceCredentialError) as limited:
        service.outcomes.record(observation(data), "producer", key["id"])
    assert limited.value.status == 429
    assert limited.value.retry_after == 60 - quota_time.second
    assert len(service.get(parent["id"])["outcomes"]["items"]) == 1
    # Advance the quota clock explicitly so crossing a real minute cannot bypass
    # the rejection above. Exercise the actual reset without editing stored usage.
    quota_time += timedelta(minutes=1)
    service.outcomes.record(observation(data), "producer", key["id"])
    assert service.credentials.get(key["id"])["used"] == 3
    assert service.outcomes.record(event, "producer", key["id"]) == receipt
    with pytest.raises(TraceCredentialError) as exhausted:
        service.outcomes.record(observation(data), "producer", key["id"])
    assert exhausted.value.status == 409


def test_withdrawal_serializes_with_outcome_and_leaves_no_content(inbox):
    service, data, parent = inbox

    def record():
        try:
            return service.outcomes.record(observation(data))
        except Conflict:
            return None

    with ThreadPoolExecutor(max_workers=2) as pool:
        outcome = pool.submit(record)
        withdrawal = pool.submit(service.revoke, parent["id"], withdraw(parent))
        outcome.result()
        withdrawal.result()
    assert service.get(parent["id"])["status"] == "revoked"
    with service.store.connection() as db:
        assert (
            db.execute("SELECT COUNT(*) FROM trace_outcomes WHERE body IS NOT NULL").fetchone()[0]
            == 0
        )


def test_outcomes_only_permission_cannot_make_training_content(inbox):
    service, data, _ = inbox
    data.trace_id = uuid4()
    data.consent.fields = ["outcomes"]
    data.content = None
    parent = service.record(data)
    service.outcomes.record(observation(data))
    current = service.get(parent["id"])
    assert current["status"] == "metadata_only"
    request = review(parent)
    request.outcomes_digest = current["outcomes"]["digest"]
    with pytest.raises((Conflict, ValueError)):
        service.review(parent["id"], request)


def test_sdk_missing_sink_closed_and_terminal_failure_are_bounded(inbox):
    service, data, _ = inbox
    event = observation(data)
    captures = []
    with TraceClient(transport=captures.append) as client:
        assert not client.submit_outcome(event)
        assert client.stats()["dropped"] == 1
    assert captures == []
    requests = []

    def rejected(payload):
        requests.append(payload)
        raise DeliveryError(False)

    with TraceClient(transport=captures.append, outcome_transport=rejected) as client:
        assert client.submit_outcome(event)
        assert client.flush()
        assert client.stats()["failed"] == 1
    assert len(requests) == 1 and captures == []
    assert not client.submit_outcome(event)
    assert client.stats()["dropped"] == 1


def test_sdk_http_posts_outcomes_to_separate_route(inbox, monkeypatch):
    import threading
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

    _, data, _ = inbox
    received = []
    monkeypatch.setenv("OUTCOME_TEST_TOKEN", "synthetic-outcome-http-token-1234567890")

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self):
            received.append(
                (
                    self.path,
                    self.headers["Authorization"],
                    json.loads(self.rfile.read(int(self.headers["Content-Length"]))),
                )
            )
            self.send_response(201)
            self.end_headers()

        def log_message(self, *_):
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        with TraceClient(
            f"http://127.0.0.1:{server.server_port}", token_env="OUTCOME_TEST_TOKEN"
        ) as client:
            assert client.submit(data)
            assert client.submit_outcome(observation(data))
            assert client.flush()
            assert client.stats()["delivered"] == 2
        assert [r[0] for r in received] == ["/v1/traces", "/v1/trace-outcomes"]
        assert all(r[1] == "Bearer synthetic-outcome-http-token-1234567890" for r in received)
        assert received[0][2]["trace_id"] == received[1][2]["trace_id"]
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=2)


def test_outcome_storage_failure_response_is_generic_and_does_not_consume(
    inbox, settings, monkeypatch
):
    service, data, _ = inbox
    key = credential(service, data)
    from faraday_compute.trace_outcomes import TraceOutcomes

    def unavailable(*args, **kwargs):
        raise DatabaseUnavailable("private-outcome-path-canary")

    monkeypatch.setattr(TraceOutcomes, "record", unavailable)
    with TestClient(create_app(settings)) as api:
        response = api.post(
            "/v1/trace-outcomes",
            headers=auth(key["token"]),
            json=observation(data).model_dump(mode="json"),
        )
        assert response.status_code == 503
        assert response.headers["retry-after"] == "60"
        assert "private-outcome-path-canary" not in response.text
    assert service.credentials.get(key["id"])["used"] == 0
