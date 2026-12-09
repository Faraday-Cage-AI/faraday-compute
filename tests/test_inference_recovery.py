import os
import select
import sqlite3
import subprocess
import sys
import uuid
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace

import pytest
from fastapi.testclient import TestClient
from test_access import access as access
from test_inference import config, request
from test_inference import connected as connected
from test_inference import wire as wire
from test_inference_budget import allowance, charge, chat, endpoint
from test_inference_budget import setup as setup
from test_trace_credentials import specification

from faraday_compute.api import create_app
from faraday_compute.host_backup import create_backup, restore_backup
from faraday_compute.inference import InferenceService
from faraday_compute.inference_recovery import UnknownOutcomeReview
from faraday_compute.store import Conflict
from faraday_compute.trace_credentials import TraceCredentials


def pending(service, target=None, *, tracked=False):
    identifier = str(uuid.uuid4())
    if tracked:
        with service.recovery.guard(identifier):
            service._reserve(target or endpoint(), identifier, 10, guarded=True)
    else:
        service._reserve(target or endpoint(), identifier, 10)
    return identifier


def review(service, identifier, **changes):
    return UnknownOutcomeReview(
        **{
            "expected_digest": service.recovery.preview(identifier)["expected_digest"],
            "runner_stopped": True,
            "evidence_ref": "Synthetic incident: original process exited",
            **changes,
        }
    )


def test_active_http_request_cannot_be_acknowledged_or_replaced(connected, wire):
    service, client = connected
    identifier = str(uuid.uuid4())
    wire["release"].clear()
    with ThreadPoolExecutor() as pool:
        future = pool.submit(service.complete, request(), identifier)
        assert wire["entered"].wait(3)
        try:
            preview = client.get(f"/v1/inference/requests/{identifier}/recovery").json()
            assert preview["runner_state"] == "active" and not preview["can_acknowledge"]
            body = review(service, identifier).model_dump()
            denied = client.post(
                f"/v1/inference/requests/{identifier}/acknowledge-unknown", json=body
            )
            assert denied.status_code == 409 and "active local runner" in denied.text
            assert service.request(identifier)["status"] == "pending"
            assert service.endpoint("test-model")["pending"] == 1
            assert service.request(identifier)["budget"]["held_usd"] == "0.010000"
        finally:
            wire["release"].set()
        assert future.result(timeout=3)["faraday"]["status"] == "completed"
    late = client.post(f"/v1/inference/requests/{identifier}/acknowledge-unknown", json=body)
    assert late.status_code == 409 and "changed" in late.text
    assert service.request(identifier)["status"] == "completed" and len(wire["requests"]) == 1


def test_real_process_exit_recovery_is_idempotent_and_keeps_holds(connected, wire, settings):
    service, client = connected
    identifier = str(uuid.uuid4())
    source = """
import os,sys
from pathlib import Path
from faraday_compute.config import Settings
from faraday_compute.inference import InferenceService
from faraday_compute.inference_models import ChatRequest
s=InferenceService(Settings(data_dir=Path(sys.argv[1]),token='synthetic-process-token-'+'x'*32))
def interrupted(*args,**kwargs):
    print('response-before-settlement',flush=True)
    sys.stdin.readline()
    os._exit(7)
s._settle=interrupted
s.complete(ChatRequest(model='test-model',messages=[{'role':'user','content':'synthetic'}]),sys.argv[2])
"""
    process = subprocess.Popen(
        [sys.executable, "-u", "-c", source, str(settings.data_dir), identifier],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )
    try:
        assert select.select([process.stdout], [], [], 8)[0]
        assert process.stdout.readline().strip() == "response-before-settlement"
        assert service.recovery.preview(identifier)["runner_state"] == "active"
        with pytest.raises(Conflict, match="active local runner"):
            service.acknowledge_unknown(identifier, review(service, identifier))
        process.communicate("\n", timeout=5)
        assert process.returncode == 7
    finally:
        if process.poll() is None:
            process.kill()
            process.communicate(timeout=5)
    preview = client.get(f"/v1/inference/requests/{identifier}/recovery").json()
    assert preview["runner_state"] == "inactive" and preview["can_acknowledge"]
    body = review(service, identifier).model_dump()
    url = f"/v1/inference/requests/{identifier}/acknowledge-unknown"
    first = client.post(url, json=body)
    assert first.status_code == 200 and first.headers["cache-control"] == "no-store"
    assert client.post(url, json=body).json() == first.json()
    saved = first.json()
    assert saved["status"] == "unknown" and saved["usage"] is None
    assert saved["budget"]["held_usd"] == "0.010000"
    assert saved["budget"]["recorded_charge_usd"] is None and saved["budget"]["revision"] == 0
    assert saved["unknown_review"]["actor"] == "operator-token"
    assert not saved["unknown_review"]["provider_outcome_verified"]
    assert service.endpoint("test-model")["pending"] == 0
    assert service.endpoint("test-model")["requests_remaining"] == 1
    events = service.budgets.audit("fixture-budget")
    assert len([e for e in events if e["action"] == "outcome_acknowledged"]) == 1
    assert len(wire["requests"]) == 1
    with service.store.connection() as db:
        assert "private-answer-canary" not in "\n".join(db.iterdump())


def test_unknown_review_and_budget_audit_commit_together(setup):
    service, calls, _ = setup
    identifier = pending(service, tracked=True)
    body = review(service, identifier)
    before = service.request(identifier)
    with service.store.connection() as db:
        db.execute(
            "CREATE TRIGGER reject_recovery BEFORE INSERT ON inference_budget_events "
            "WHEN NEW.action='outcome_acknowledged' BEGIN "
            "SELECT RAISE(ABORT,'synthetic storage failure'); END"
        )
    with pytest.raises(sqlite3.IntegrityError):
        service.acknowledge_unknown(identifier, body)
    assert service.request(identifier) == before
    with service.store.connection() as db:
        db.execute("DROP TRIGGER reject_recovery")
    saved = service.acknowledge_unknown(identifier, body)
    assert saved["status"] == "unknown" and saved["budget"] == before["budget"]
    assert not calls


def test_late_settlement_stale_review_and_competing_reviews(setup):
    service, _, _ = setup
    first, second = pending(service), pending(service)
    stale = review(service, first)
    service._settle(first, status="completed", usage={"total_tokens": 1})
    with pytest.raises(Conflict, match="changed"):
        service.acknowledge_unknown(first, stale)
    assert service.request(first)["status"] == "completed"
    body = review(service, second)
    saved = service.acknowledge_unknown(second, body, "operator-a")
    assert service.acknowledge_unknown(second, body, "operator-a") == saved
    with pytest.raises(Conflict, match="changed"):
        service.acknowledge_unknown(second, body, "operator-b")
    with pytest.raises(Conflict, match="changed"):
        service.acknowledge_unknown(
            second, body.model_copy(update={"evidence_ref": "different"}), "operator-a"
        )
    service.budgets.reconcile(second, charge("0.01"))
    assert service.acknowledge_unknown(second, body, "operator-a")["budget"]["revision"] == 1


@pytest.mark.parametrize("kind", ["link", "fifo", "mode"])
def test_unsafe_runner_tracking_blocks_review_and_dispatch(setup, tmp_path, kind):
    service, calls, _ = setup
    identifier = pending(service)
    path = service.store.path.parent / f".inference-{identifier}.lock"
    if kind == "link":
        target = tmp_path / "untouched"
        target.write_text("private-canary")
        path.symlink_to(target)
    elif kind == "fifo":
        os.mkfifo(path, 0o600)
    else:
        path.touch(mode=0o644)
        path.chmod(0o644)  # Deliberately unsafe regardless of the process umask.
    preview = service.recovery.preview(identifier)
    assert preview["runner_state"] == "unavailable" and not preview["can_acknowledge"]
    with pytest.raises(Conflict):
        service.acknowledge_unknown(identifier, review(service, identifier))
    with pytest.raises(ValueError, match="tracking"):
        service.complete(chat(), identifier)
    assert service.request(identifier)["status"] == "pending" and not calls
    if kind == "link":
        assert target.read_text() == "private-canary"


def test_legacy_review_is_explicit_and_keeps_missing_accounting_unknown(setup):
    service, calls, _ = setup
    identifier = pending(service)
    with service.store.connection() as db:
        db.execute("DELETE FROM inference_budget_reservations WHERE request_id=?", (identifier,))
    preview = service.recovery.preview(identifier)
    assert preview["runner_state"] == "untracked" and preview["can_acknowledge"]
    saved = service.acknowledge_unknown(identifier, review(service, identifier))
    assert (
        saved["budget"] is None and saved["unknown_review"]["runner_tracking"] == "legacy_untracked"
    )
    assert not calls


def test_offline_restore_preserves_pending_guard_and_requires_explicit_review(settings, tmp_path):
    source, backup = tmp_path / "operator", tmp_path / "backup"
    settings = replace(settings, data_dir=source)
    service = InferenceService(settings)
    service.budgets.create(allowance())
    service.register(endpoint())
    identifier = pending(service, tracked=True)
    before = service.request(identifier)
    create_backup(source, backup)
    source.rename(tmp_path / "stopped-original")
    source.mkdir(mode=0o700)
    restore_backup(backup, source)
    recovered = InferenceService(settings)
    assert recovered.request(identifier) == before
    preview = recovered.recovery.preview(identifier)
    assert preview["runner_state"] == "inactive" and preview["can_acknowledge"]
    assert recovered.endpoint("one")["pending"] == 1
    saved = recovered.acknowledge_unknown(identifier, review(recovered, identifier))
    assert saved["budget"] == before["budget"] and saved["status"] == "unknown"


@pytest.mark.parametrize(
    "change",
    [
        {"runner_stopped": False},
        {"runner_stopped": "true"},
        {"runner_stopped": 1},
        {"evidence_ref": " "},
        {"evidence_ref": "Bearer secret-canary"},
        {"actor": "spoofed"},
        {"evidence_ref": "x" * 501},
    ],
)
def test_api_requires_confirmation_and_safe_review_fields(connected, wire, change):
    service, client = connected
    identifier = pending(service, config(wire))
    body = {**review(service, identifier).model_dump(), **change}
    response = client.post(f"/v1/inference/requests/{identifier}/acknowledge-unknown", json=body)
    assert response.status_code == 422
    assert "secret-canary" not in response.text
    assert service.request(identifier)["status"] == "pending" and not wire["requests"]


def test_company_actor_csrf_and_application_credential_boundaries(setup, access):
    service, _, _ = setup
    settings, token, _, _ = access
    identifier = pending(service)
    body = review(service, identifier).model_dump()
    path = f"/v1/inference/requests/{identifier}"
    key = TraceCredentials(settings).issue(specification(), "test-operator")
    with TestClient(create_app(settings)) as client:
        assert client.get(path + "/recovery").status_code == 401
        assert client.post(path + "/acknowledge-unknown", json=body).status_code == 401
        scoped = {"Authorization": "Bearer " + key["token"]}
        assert client.get(path + "/recovery", headers=scoped).status_code == 403
        assert (
            client.post(path + "/acknowledge-unknown", headers=scoped, json=body).status_code == 403
        )
        headers = {"Cf-Access-Jwt-Assertion": token()}
        assert client.get(path + "/recovery", headers=headers).status_code == 200
        assert (
            client.post(path + "/acknowledge-unknown", headers=headers, json=body).status_code
            == 403
        )
        headers.update(Origin=settings.studio_origin, **{"X-Faraday-CSRF": "1"})
        result = client.post(path + "/acknowledge-unknown", headers=headers, json=body)
        assert result.status_code == 200
        assert result.json()["unknown_review"]["actor"] == "operator@example.com"
