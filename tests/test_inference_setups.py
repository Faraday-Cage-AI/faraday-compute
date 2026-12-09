"""Saved setup is reviewable in Studio; only a host can approve a destination."""

import json
import sqlite3
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient
from test_inference import config, request
from test_inference import wire as _wire
from test_inference_credentials import policy
from test_trace_credentials import specification
from typer.testing import CliRunner

from faraday_compute.api import create_app
from faraday_compute.cli import app
from faraday_compute.inference import InferenceService
from faraday_compute.inference_setups import InferenceSetups, SetupCreate, SetupReview, SetupUpdate
from faraday_compute.portable_runtime import content_digest
from faraday_compute.store import Conflict
from faraday_compute.trace_credentials import TraceCredentials

wire = _wire


@pytest.fixture
def service(settings, wire):
    service = InferenceService(settings)
    yield service
    service.close()


def save(service, wire, **changes):
    return service.setups.create(SetupCreate(config=config(wire, **changes)))


def review(saved):
    return SetupReview(expected_digest=saved["digest"])


def test_saved_choices_survive_reopen_and_do_not_register_or_call(service, settings, wire):
    saved = save(service, wire)
    reopened = InferenceSetups(service, settings).get(saved["id"])
    assert reopened == saved and saved["status"] == "draft"
    assert service.endpoints() == [] and wire["requests"] == []
    preview = service.setups.apply(saved["id"], review(saved))
    assert preview["preview_only"] and preview["receipt"] is None
    assert preview["budget"]["config"]["max_usd"] == "100"
    assert service.endpoints() == [] and wire["requests"] == []
    event = service.setups.events(saved["id"])[0]
    assert event["action"] == "created" and event["detail"]["digest"] == saved["digest"]


def test_concurrent_approval_commits_once_and_retries_preserve_usage_and_pause(service, wire):
    saved = save(service, wire)
    with ThreadPoolExecutor(4) as pool:
        receipts = list(
            pool.map(
                lambda _: service.setups.apply(saved["id"], review(saved), approve=True)["receipt"],
                range(4),
            )
        )
    assert all(receipt == receipts[0] for receipt in receipts)
    assert len(service.endpoints()) == 1 and wire["requests"] == []
    assert [e["action"] for e in service.setups.events(saved["id"])] == ["registered", "created"]
    assert len(service.budgets.audit("fixture-budget")) == 2
    assert service.complete(request())["choices"][0]["message"]["content"]
    service.set_enabled("test-model", False)
    before = service.endpoint("test-model")
    assert before["requests_used"] == 1
    assert service.setups.apply(saved["id"], review(saved), approve=True)["receipt"] == receipts[0]
    assert service.endpoint("test-model") == before
    assert len(wire["requests"]) == 1


def test_version_conflicts_withdrawal_and_exact_lost_response_retry(service, wire):
    saved = save(service, wire)
    change = SetupUpdate(expected_digest=saved["digest"], config=config(wire, model_revision="v2"))
    updated = service.setups.update(saved["id"], change)
    assert updated["revision"] == 2
    assert service.setups.update(saved["id"], change) == updated
    assert service.setups.create(SetupCreate(id=saved["id"], config=config(wire))) == updated
    with pytest.raises(Conflict, match="different choices"):
        service.setups.create(SetupCreate(id=saved["id"], config=config(wire, model_revision="v3")))
    with pytest.raises(Conflict, match="changed"):
        service.setups.apply(saved["id"], review(saved), approve=True)
    with pytest.raises(Conflict, match="changed"):
        service.setups.update(
            saved["id"], SetupUpdate(expected_digest=saved["digest"], config=config(wire))
        )
    withdrawn = service.setups.update(saved["id"], review(updated), withdraw=True)
    assert service.setups.update(saved["id"], review(updated), withdraw=True) == withdrawn
    with pytest.raises(Conflict, match="withdrawn"):
        service.setups.apply(saved["id"], review(withdrawn), approve=True)
    assert not service.endpoints() and not wire["requests"]


def test_approval_and_edit_race_cannot_mix_versions(service, wire):
    saved = save(service, wire)
    change = SetupUpdate(expected_digest=saved["digest"], config=config(wire, model_revision="new"))

    def attempt(fn):
        try:
            return fn()
        except Conflict:
            return None

    with ThreadPoolExecutor(2) as pool:
        results = list(
            pool.map(
                attempt,
                [
                    lambda: service.setups.apply(saved["id"], review(saved), approve=True),
                    lambda: service.setups.update(saved["id"], change),
                ],
            )
        )
    assert sum(item is not None for item in results) == 1
    current = service.setups.get(saved["id"])
    if current["receipt"]:
        assert service.endpoint("test-model")["config"]["model_revision"] == "fixture-v1"
    else:
        assert current["revision"] == 2 and not service.endpoints()


@pytest.mark.parametrize(
    "table", ["inference_setup_receipts", "inference_setup_events", "inference_budget_events"]
)
def test_atomic_approval_rolls_back_destination_budget_binding_and_receipt(service, wire, table):
    saved = save(service, wire)
    with service.store.connection() as db:
        db.execute(
            f"CREATE TRIGGER fail_write BEFORE INSERT ON {table} "
            "BEGIN SELECT RAISE(FAIL, 'fixture'); END"
        )
    with pytest.raises(sqlite3.Error):
        service.setups.apply(saved["id"], review(saved), approve=True)
    assert not service.endpoints()
    assert service.setups.get(saved["id"])["receipt"] is None
    assert len(service.setups.events(saved["id"])) == 1
    assert len(service.budgets.audit("fixture-budget")) == 1
    with service.store.connection() as db:
        assert db.execute("SELECT COUNT(*) FROM inference_budget_bindings").fetchone()[0] == 0


@pytest.mark.parametrize("damage", ["hash", "shape", "tenant", "receipt", "endpoint"])
def test_damaged_setup_or_receipt_never_approves_or_resets(service, wire, damage):
    saved = save(service, wire)
    if damage in {"receipt", "endpoint"}:
        service.setups.apply(saved["id"], review(saved), approve=True)
    table = (
        "inference_setup_receipts"
        if damage == "receipt"
        else "inference_endpoints"
        if damage == "endpoint"
        else "inference_setups"
    )
    with service.store.connection() as db:
        body = json.loads(db.execute(f"SELECT body FROM {table}").fetchone()[0])
        if damage == "hash":
            body["config"]["model_revision"] = "tampered"
        elif damage == "shape":
            body.pop("revision")
        elif damage == "tenant":
            body["tenant"] = "other"
        elif damage == "receipt":
            body["setup_digest"] = "0" * 64
        else:
            body["config"]["model"] = "other"
        if damage in {"shape", "tenant", "receipt"}:
            body.pop("digest")
            body["digest"] = content_digest(body)
        db.execute(f"UPDATE {table} SET body=?", (json.dumps(body),))
    with pytest.raises(Conflict):
        service.setups.apply(saved["id"], review(saved), approve=True)
    assert not service.setups.list()["items"] and service.setups.list()["errors"]
    assert not wire["requests"]


def test_wrong_tenant_and_missing_budget_or_used_name_are_explicit(service, settings, wire):
    saved = save(service, wire, budget="missing")
    other = InferenceSetups(service, replace(settings, tenant="another"))
    assert other.list() == {"items": [], "errors": []}
    with pytest.raises(KeyError):
        other.apply(saved["id"], review(saved), approve=True)
    assert "budget does not exist" in saved["registration_blocker"]
    with pytest.raises(KeyError):
        service.setups.apply(saved["id"], review(saved), approve=True)
    assert not service.endpoints()
    service.register(config(wire))
    second = save(service, wire)
    assert "already registered" in second["registration_blocker"]
    with pytest.raises(Conflict):
        service.setups.apply(second["id"], review(second), approve=True)


def test_api_auth_no_approval_route_secret_screening_and_failed_save(service, settings, wire):
    saved = save(service, wire)
    with TestClient(create_app(settings)) as api:
        assert api.get("/v1/inference/setups").status_code == 401
        api.headers["Authorization"] = "Bearer " + settings.token
        path = "/v1/inference/setups/" + saved["id"]
        assert api.get(path).json()["digest"] == saved["digest"]
        assert (
            api.post(
                path + "/apply", json={"expected_digest": saved["digest"], "approve": True}
            ).status_code
            == 404
        )
        assert api.post("/v1/inference/setups", content="x" * 65537).status_code == 413
        spec = SetupCreate(config=config(wire, data_policy_ref="Bearer secret-canary")).model_dump(
            mode="json"
        )
        rejected = api.post("/v1/inference/setups", json=spec)
        assert rejected.status_code == 422 and "secret-canary" not in rejected.text
        with service.store.connection() as db:
            db.execute(
                "CREATE TRIGGER fail_save BEFORE INSERT ON inference_setup_events "
                "BEGIN SELECT RAISE(FAIL, 'private-error'); END"
            )
        spec = SetupCreate(config=config(wire)).model_dump(mode="json")
        failed = api.post("/v1/inference/setups", json=spec)
        assert failed.status_code == 503 and "private-error" not in failed.text
        assert api.get("/v1/inference/setups/" + spec["id"]).status_code == 404
        with service.store.connection() as db:
            db.execute("DROP TRIGGER fail_save")
        created = api.post("/v1/inference/setups", json=spec)
        assert created.status_code == 201 and created.headers["Cache-Control"] == "no-store"
        edited = api.patch(
            path,
            json={
                "expected_digest": saved["digest"],
                "config": config(wire, model_revision="v2").model_dump(mode="json"),
            },
        )
        assert edited.status_code == 200
        assert (
            api.post(
                path + "/withdraw", json={"expected_digest": edited.json()["digest"]}
            ).status_code
            == 200
        )
        assert api.get(path + "/events").json()[0]["actor"] == "operator-token"


@pytest.mark.parametrize("kind", ["inference", "trace"])
def test_scoped_client_cannot_manage_or_read_setups(service, settings, wire, kind):
    saved = save(service, wire)
    service.register(config(wire))
    with TestClient(
        create_app(settings), headers={"Authorization": "Bearer " + settings.token}
    ) as api:
        credential = (
            api.post("/v1/inference/credentials", json=policy(service)).json()
            if kind == "inference"
            else TraceCredentials(settings).issue(specification(), "synthetic-operator")
        )
        api.headers["Authorization"] = "Bearer " + credential["token"]
        path = "/v1/inference/setups/" + saved["id"]
        for method, url in [
            ("GET", "/v1/inference/setups"),
            ("GET", path),
            ("PATCH", path),
            ("GET", path + "/events"),
            ("POST", path + "/withdraw"),
            ("POST", "/v1/inference/setups"),
        ]:
            assert api.request(method, url).status_code == 403


def test_cli_preview_approval_and_recovery_use_the_same_saved_version(
    service, settings, wire, monkeypatch, tmp_path
):
    monkeypatch.setenv("FARADAY_DATA_DIR", str(settings.data_dir))
    monkeypatch.setenv("FARADAY_TENANT", settings.tenant)
    file = tmp_path / "endpoint.json"
    file.write_text(config(wire).model_dump_json())
    runner, identifier = CliRunner(), str(uuid4())
    result = runner.invoke(app, ["inference", "setup", "save", str(file), "--id", identifier])
    assert result.exit_code == 0, result.output
    saved = json.loads(result.output)
    args = ["inference", "setup", "apply", identifier, "--expected-digest", saved["digest"]]
    preview = runner.invoke(app, args)
    assert preview.exit_code == 0 and json.loads(preview.output)["preview_only"]
    assert not service.endpoints()
    approved = runner.invoke(app, [*args, "--approve"])
    assert approved.exit_code == 0, approved.output
    assert json.loads(approved.output)["status"] == "registered"
    assert runner.invoke(app, [*args, "--approve"]).output == approved.output
    withdrawn = runner.invoke(
        app, ["inference", "setup", "withdraw", identifier, "--expected-digest", saved["digest"]]
    )
    assert withdrawn.exit_code == 1 and "registered" in withdrawn.output
    assert not wire["requests"]
