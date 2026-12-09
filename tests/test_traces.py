import io
import json
import zipfile
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient
from typer.testing import CliRunner

from faraday_compute.api import create_app
from faraday_compute.cli import app
from faraday_compute.environment_demo import example
from faraday_compute.environment_service import EnvironmentService
from faraday_compute.store import Conflict
from faraday_compute.trace_models import TraceCapture, TraceExport, TraceReview, TraceRevocation
from faraday_compute.traces import TraceService


def capture(tenant="demo", **changes):
    value = {
        "trace_id": str(uuid4()),
        "project": "synthetic",
        "workflow": "shipment-review",
        "evidence_kind": "synthetic",
        "source_kind": "erp",
        "source_ref": "synthetic:order-1",
        "consent": {
            "fields": ["input", "output", "calls"],
            "retention_days": 7,
            "redaction_ref": "Synthetic data",
            "policy": {
                "tenant": tenant,
                "project": "synthetic",
                "principals": ["operator"],
                "approved_by": "operator",
                "rights_ref": "Synthetic test",
                "allowed_uses": ["training", "evaluation"],
            },
        },
        "content": {
            "input": "Can order 1 ship?",
            "output": "Yes",
            "calls": [
                {
                    "name": "erp.order",
                    "description": "Read recorded order",
                    "arguments": {"id": "1"},
                    "result": {"hold": True},
                }
            ],
        },
    }
    value.update(changes)
    return TraceCapture.model_validate(value)


def review(record, **changes):
    return TraceReview.model_validate(
        {
            "digest": record["digest"],
            "decision": "approve",
            "expected": "No, the order is on hold.",
            "group": "order-1",
            "review_ref": "Checked order",
            **changes,
        }
    )


def withdraw(record):
    return TraceRevocation(digest=record["digest"], reason="consent_withdrawn")


def selection(*records):
    return TraceExport(name="reviewed-workflow", trace_ids=[r["id"] for r in records])


def test_metadata_default_has_no_content_or_training_target(settings):
    svc = TraceService(settings)
    item = svc.record(capture(content=None, consent=None))
    assert item["status"] == "metadata_only" and item["body"]["content"] is None
    with pytest.raises(Conflict, match="pending"):
        svc.review(item["id"], review(item))
    with pytest.raises(Conflict, match="approved"):
        svc.export(selection(item))


@pytest.mark.parametrize(
    "mutation",
    [
        lambda c: c.update(consent=None),
        lambda c: c["consent"].update(fields=["input"]),
        lambda c: c["consent"]["policy"].update(project="different"),
        lambda c: c["consent"].update(fields=["input", "input"]),
        lambda c: c["consent"].update(retention_days=31),
    ],
)
def test_content_requires_bounded_explicit_consent(mutation):
    body = capture().model_dump(mode="json")
    mutation(body)
    with pytest.raises(ValueError):
        TraceCapture.model_validate(body)


def test_tenant_ownership_and_consent(settings):
    svc = TraceService(settings)
    with pytest.raises(ValueError, match="another tenant"):
        svc.record(capture(tenant="other"))
    with pytest.raises(Conflict, match="another tenant"):
        TraceService(replace(settings, tenant="other"))


def test_same_trace_retry_is_atomic_and_different_content_conflicts(settings):
    svc, body = TraceService(settings), capture()
    with ThreadPoolExecutor(max_workers=4) as pool:
        results = list(pool.map(lambda _: svc.record(body), range(8)))
    assert len({r["id"] for r in results}) == 1
    assert len(svc.list()["items"]) == 1
    assert len(svc.get(results[0]["id"])["events"]) == 1
    with pytest.raises(Conflict, match="different content"):
        svc.record(body.model_copy(update={"source_ref": "changed"}))
    svc.revoke(results[0]["id"], withdraw(results[0]))
    assert svc.record(body)["status"] == "revoked"
    assert svc.get(results[0]["id"])["body"]["content"] is None


@pytest.mark.parametrize(
    "secret", ["Bearer test-secret-12345", "sk-1234567890123456", "password=secret-canary"]
)
def test_redacts_known_secrets_before_storage_and_blocks_training(settings, secret):
    svc = TraceService(settings)
    body = capture().model_dump(mode="json")
    body["content"]["input"] += " " + secret
    body["content"]["calls"][0]["arguments"]["api_key"] = "nested-secret-canary"
    item = svc.record(TraceCapture.model_validate(body))
    assert item["redactions"] >= 2
    assert secret not in json.dumps(item) and "nested-secret-canary" not in json.dumps(item)
    with svc.store.connection() as db:
        assert secret not in db.execute("SELECT body FROM traces").fetchone()[0]
    with pytest.raises(Conflict, match="sanitized"):
        svc.review(item["id"], review(item))


def test_review_is_digest_bound_immutable_and_does_not_modify_original(settings):
    svc = TraceService(settings)
    original = svc.record(capture())
    with pytest.raises(Conflict):
        svc.review(original["id"], review(original, digest="0" * 64))
    approved = svc.review(original["id"], review(original), actor="verified@example.test")
    assert approved["body"] == original["body"]
    assert approved["review"]["expected"] != original["body"]["content"]["output"]
    assert approved["review"]["actor"] == "verified@example.test"
    assert svc.list()["items"][0]["body"].get("content") is None
    assert "expected" not in svc.list()["items"][0]["review"]
    with pytest.raises(Conflict):
        svc.review(original["id"], review(original, decision="reject", expected=None, group=None))


@pytest.mark.parametrize("outcome", ["error", "interrupted"])
def test_incomplete_traces_can_be_rejected_but_not_approved(settings, outcome):
    svc = TraceService(settings)
    item = svc.record(capture(outcome=outcome))
    with pytest.raises(Conflict, match="complete"):
        svc.review(item["id"], review(item))
    assert (
        svc.review(item["id"], review(item, decision="reject", expected=None, group=None))["status"]
        == "rejected"
    )


def test_concurrent_reviews_have_one_winner(settings):
    svc = TraceService(settings)
    item = svc.record(capture())

    def attempt(_):
        try:
            svc.review(item["id"], review(item))
            return True
        except Conflict:
            return False

    with ThreadPoolExecutor(max_workers=4) as pool:
        assert sum(pool.map(attempt, range(4))) == 1
    assert len(svc.get(item["id"])["events"]) == 2


def test_export_checks_permissions_and_records_withdrawal_impact(settings):
    svc = TraceService(settings)
    item = svc.record(capture())
    with pytest.raises(Conflict):
        svc.export(selection(item))
    svc.review(item["id"], review(item))
    bundle = svc.export(selection(item))
    assert svc.export(selection(item)) == bundle
    with zipfile.ZipFile(io.BytesIO(svc.download(bundle["id"]))) as archive:
        task = json.loads(archive.read("tasks.jsonl"))
        assert task["expected"] == "No, the order is on hold."
        assert task["approved"] is True
        assert json.loads(archive.read("lineage.json"))[0]["digest"] == item["digest"]
    removed = svc.revoke(item["id"], withdraw(item))
    assert removed["export_ids"] == [bundle["id"]]
    assert removed["body"]["content"] is None and removed["review"] is None
    with pytest.raises(Conflict):
        svc.download(bundle["id"])
    with pytest.raises(Conflict):
        svc.export(selection(item))


def test_expiry_removes_content_and_blocks_export(settings):
    svc = TraceService(settings)
    item = svc.record(capture())
    svc.review(item["id"], review(item))
    bundle = svc.export(selection(item))
    with svc.store.connection() as db:
        db.execute("UPDATE traces SET expires_at='2000-01-01T00:00:00+00:00'")
    with pytest.raises(Conflict):
        svc.download(bundle["id"])
    svc.purge()
    result = svc.get(item["id"])
    assert result["status"] == "expired" and result["body"]["content"] is None
    assert result["events"][-1]["action"] == "expired"


def test_export_rejects_mixed_permissions_duplicate_inputs_and_missing_rights(settings):
    svc = TraceService(settings)
    a = svc.record(capture())
    b = svc.record(capture())
    for item in [a, b]:
        svc.review(item["id"], review(item))
    with pytest.raises(Conflict, match="one reviewed trace per input"):
        svc.export(selection(a, b))
    raw = capture().model_dump(mode="json")
    raw["consent"]["policy"]["allowed_uses"] = ["reference"]
    c = svc.record(TraceCapture.model_validate(raw))
    svc.review(c["id"], review(c))
    with pytest.raises(Conflict, match="permission"):
        svc.export(selection(c))
    d = svc.record(capture(workflow="different"))
    svc.review(d["id"], review(d))
    with pytest.raises(Conflict, match="one workflow"):
        svc.export(selection(a, d))


def test_approved_export_builds_real_environment_partitions(settings):
    svc = TraceService(settings)
    _, content = example(settings.tenant)
    records = []
    for line in content.splitlines():
        task = json.loads(line)
        body = capture(
            content={"input": task["input"], "output": "unreviewed answer", "calls": task["calls"]}
        )
        item = svc.record(body)
        records.append(
            svc.review(
                item["id"],
                review(item, expected=task["expected"], group=task["group"], metric=task["metric"]),
            )
        )
    bundle = svc.export(selection(*records))
    with zipfile.ZipFile(io.BytesIO(svc.download(bundle["id"]))) as archive:
        from faraday_compute.environment_models import EnvironmentSpec

        spec = EnvironmentSpec.model_validate_json(archive.read("environment.json"))
        environments = EnvironmentService(settings)
        manifest = environments.create(spec, archive.read("tasks.jsonl").decode(), bundle["id"])
        result = environments.artifacts.verify_replay(manifest["id"])
        assert result["checked"] == 60
        assert all(manifest["group_counts"].values())


def test_pagination_never_includes_raw_content(settings):
    svc = TraceService(settings)
    for _ in range(102):
        svc.record(capture(content=None, consent=None))
    first = svc.list()
    second = svc.list(first["next_cursor"])
    assert len(first["items"]) == 100 and len(second["items"]) == 2
    assert second["next_cursor"] is None
    assert not ({r["id"] for r in first["items"]} & {r["id"] for r in second["items"]})


def test_api_requires_auth_redacts_errors_and_attributes_actor(settings):
    with TestClient(create_app(settings)) as client:
        assert client.get("/v1/traces").status_code == 401
        assert client.post("/v1/traces/example").status_code == 401
        client.headers["Authorization"] = f"Bearer {settings.token}"
        bad = capture().model_dump(mode="json")
        bad["consent"] = None
        bad["content"]["input"] = "private-error-canary"
        response = client.post("/v1/traces", json=bad)
        assert response.status_code == 422 and "private-error-canary" not in response.text
        assert client.post("/v1/traces", content="x" * 65537).status_code == 413
        item = client.post("/v1/traces/example").json()
        assert item["status"] == "pending"
        url = f"/v1/traces/{item['id']}"
        response = client.post(url + "/review", json=review(item).model_dump())
        assert response.status_code == 200
        assert response.json()["review"]["actor"] == "operator-token"
        assert response.headers["cache-control"] == "no-store"
        assert client.get("/v1/traces/not-an-id").status_code == 422


def test_cli_record_is_private_and_does_not_echo_content(settings, monkeypatch, tmp_path):
    monkeypatch.setenv("FARADAY_DATA_DIR", str(settings.data_dir))
    body = capture(content={"input": "private-input-canary", "output": "wrong", "calls": []})
    path = tmp_path / "input.json"
    path.write_text(body.model_dump_json())
    result = CliRunner().invoke(app, ["trace", "record", str(path)])
    assert result.exit_code == 0, result.output
    assert "private-input-canary" not in result.output
    assert json.loads(result.output)["status"] == "pending"


def test_json_secrets_and_metadata_never_reach_storage(settings):
    svc = TraceService(settings)
    item = svc.record(
        capture(
            content={
                "input": 'Request: {"password": "json-secret-canary"}',
                "output": "No",
                "calls": [],
            }
        )
    )
    assert "json-secret-canary" not in json.dumps(item)
    with pytest.raises(ValueError, match="metadata"):
        svc.record(capture(source_ref="Bearer metadata-secret-canary"))
    clean = svc.record(capture())
    with pytest.raises(ValueError, match="secrets"):
        svc.review(clean["id"], review(clean, expected='{"api_key": "review-secret-canary"}'))
    assert "review-secret-canary" not in json.dumps(svc.get(clean["id"]))


def test_capacity_preserves_safe_retries_and_existing_exports(settings, monkeypatch):
    import faraday_compute.traces as module

    monkeypatch.setattr(module, "MAX_RECORDS", 1)
    monkeypatch.setattr(module, "MAX_EXPORTS", 1)
    svc, body = TraceService(settings), capture()
    item = svc.record(body)
    assert svc.record(body)["id"] == item["id"]
    with pytest.raises(Conflict, match="capacity"):
        svc.record(capture())
    svc.review(item["id"], review(item))
    selected = selection(item)
    bundle = svc.export(selected)
    assert svc.export(selected) == bundle and svc.download(bundle["id"])
    with pytest.raises(Conflict, match="capacity"):
        svc.export(selected.model_copy(update={"name": "different"}))


def test_capture_and_review_failures_roll_back_partial_writes(settings, monkeypatch):
    svc = TraceService(settings)
    original_event = svc._event

    def fail(*args, **kwargs):
        raise OSError("simulated storage outage")

    monkeypatch.setattr(svc, "_event", fail)
    with pytest.raises(OSError):
        svc.record(capture())
    assert svc.list()["items"] == []
    monkeypatch.setattr(svc, "_event", original_event)
    item = svc.record(capture())
    monkeypatch.setattr(svc, "_event", fail)
    with pytest.raises(OSError):
        svc.review(item["id"], review(item))
    assert svc.get(item["id"])["status"] == "pending"


def test_stored_content_tampering_fails_review_and_download(settings):
    svc = TraceService(settings)
    item = svc.record(capture())
    svc.review(item["id"], review(item))
    bundle = svc.export(selection(item))
    with svc.store.connection() as db:
        body = item["body"]
        body["content"]["input"] = "Changed after approval"
        db.execute("UPDATE traces SET body=? WHERE id=?", (json.dumps(body), item["id"]))
    with pytest.raises(Conflict, match="integrity"):
        svc.download(bundle["id"])


def test_changed_review_is_rejected_before_first_export(settings):
    svc = TraceService(settings)
    item = svc.record(capture())
    approved = svc.review(item["id"], review(item))
    approved["review"]["expected"] = "Changed target"
    with svc.store.connection() as db:
        db.execute(
            "UPDATE traces SET review=? WHERE id=?", (json.dumps(approved["review"]), item["id"])
        )
    with pytest.raises(Conflict, match="review integrity"):
        svc.export(selection(item))


def test_corrupt_trace_does_not_break_workspace_and_expiry_still_purges(settings):
    svc = TraceService(settings)
    bad, good = svc.record(capture()), svc.record(capture())
    with svc.store.connection() as db:
        db.execute("UPDATE traces SET body='broken-private-canary' WHERE id=?", (bad["id"],))
    listing = svc.list()
    assert [i["id"] for i in listing["items"]] == [good["id"]]
    assert listing["errors"] == [{"id": bad["id"], "error": "Integrity check failed"}]
    assert "private-canary" not in json.dumps(listing)
    with svc.store.connection() as db:
        db.execute(
            "UPDATE traces SET expires_at='2000-01-01T00:00:00+00:00' WHERE id=?", (bad["id"],)
        )
    svc.purge()
    assert svc.get(bad["id"])["body"]["content"] is None
