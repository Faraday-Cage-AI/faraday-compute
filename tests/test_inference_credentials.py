import json
from concurrent.futures import ThreadPoolExecutor
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient
from test_inference import config, request
from test_inference import wire as _wire

from faraday_compute.api import create_app
from faraday_compute.inference import InferenceService
from faraday_compute.inference_budget import ReconcileCharge
from faraday_compute.inference_credentials import InferenceCredentials
from faraday_compute.trace_redaction import redact

wire = _wire


@pytest.fixture
def setup(settings, wire):
    service = InferenceService(settings)
    service.register(config(wire, limits={"max_requests": 100, "max_concurrency": 8}))
    with TestClient(
        create_app(settings), headers={"Authorization": "Bearer " + settings.token}
    ) as api:
        yield service, api, wire
    service.close()


def policy(service, **changes):
    endpoint = service.endpoint("test-model")
    return {
        "request_id": str(uuid4()),
        "name": "order-service",
        "project": "fixture",
        "models": [
            {
                "endpoint": "test-model",
                "digest": endpoint["digest"],
                "budget_digest": endpoint["budget"]["digest"],
            }
        ],
        "approval_ref": "Synthetic application test",
        "max_usd": "1.00",
        **changes,
    }


def issue(setup, **changes):
    service, api, _ = setup
    response = api.post("/v1/inference/credentials", json=policy(service, **changes))
    assert response.status_code == 201, response.text
    return response.json()


def headers(record):
    return {"Authorization": "Bearer " + record["token"]}


def call(api, credential, identifier=None, **changes):
    return api.post(
        "/v1/chat/completions",
        json=request(**changes).model_dump(mode="json"),
        headers={**headers(credential), "Idempotency-Key": identifier or str(uuid4())},
    )


def test_monthly_budget_blocks_before_dispatch_without_disclosing_workspace_finances(setup):
    service, api, _ = setup
    credential = issue(setup)
    route = "/v1/workspace-budget"
    policy = {
        "expected_revision": 0,
        "limit_usd": "0.003789",
        "reset_day": 1,
        "projects": [],
        "storage_reserve_usd": "0",
    }
    assert api.post(route, json=policy).status_code == 200
    assert api.get(route, headers=headers(credential)).status_code == 403
    assert api.get(route + "/notice", headers=headers(credential)).status_code == 403
    assert api.post(route, json=policy, headers=headers(credential)).status_code == 403
    response = call(api, credential)
    assert response.status_code == 429 and response.json()["code"] == "monthly_budget"
    assert "0.003789" not in response.text and "$" not in response.text
    assert not service.requests()
    assert api.get(route).json()["held_usd"] == "0.000000"
    assert api.get("/v1/inference/credentials/" + credential["id"]).json()["used"] == 0


def test_issue_once_and_never_store_the_application_secret(setup):
    service, api, _ = setup
    spec = policy(service)
    issued = api.post("/v1/inference/credentials", json=spec)
    assert issued.status_code == 201 and issued.headers["Cache-Control"] == "no-store"
    record = issued.json()
    assert record["token"].startswith("fci_") and record["used"] == 0
    assert api.post("/v1/inference/credentials", json=spec).status_code == 409
    saved = api.get("/v1/inference/credentials/" + record["id"]).json()
    assert "token" not in saved and saved["events"][0]["action"] == "issued"
    with service.store.connection() as db:
        assert record["token"] not in "\n".join(db.iterdump())
    assert api.get("/v1/inference/credentials/self").status_code == 403
    assert not service.requests()


def test_application_can_call_only_its_models_and_get_only_its_receipts(setup):
    service, api, wire = setup
    credential = issue(setup, max_output_tokens=8)
    service.register(config(wire, name="unapproved"))
    listed = api.get("/v1/models", headers=headers(credential)).json()
    assert [item["id"] for item in listed["data"]] == ["test-model"]
    assert "faraday" not in listed["data"][0]
    own = api.get("/v1/inference/credentials/self", headers=headers(credential))
    assert own.status_code == 200 and own.json()["kind"] == "faraday_inference_access"
    assert own.json()["contracts"][0]["recording"]["mode"] == "off"
    assert not {"created_by", "approval_ref", "token_hash"} & own.json().keys()
    assert "api_key_env" not in own.text and not wire["requests"]
    assert call(api, credential, model="unapproved").status_code == 403
    assert not service.requests()
    identifier = str(uuid4())
    response = call(api, credential, identifier)
    assert response.status_code == 200, response.text
    assert response.json()["choices"][0]["message"]["content"] == "private-answer-canary"
    assert wire["requests"][0][1]["max_tokens"] == 8
    receipt = response.json()["faraday"]
    assert receipt["id"] == identifier and receipt["status"] == "completed"
    assert not {"budget_snapshot", "budget", "application_credential_id"} & receipt.keys()
    own = api.get("/v1/inference/requests/" + identifier, headers=headers(credential))
    assert own.status_code == 200 and own.json() == receipt
    assert own.headers["Cache-Control"] == "no-store"
    other = issue(setup, name="other-service")
    assert (
        api.get("/v1/inference/requests/" + identifier, headers=headers(other)).status_code == 404
    )
    assert (
        api.get("/v1/inference/requests/" + str(uuid4()), headers=headers(credential)).status_code
        == 404
    )
    assert call(api, credential, identifier).status_code == 409
    assert len(wire["requests"]) == 1
    assert service.request(identifier)["application_credential_id"] == credential["id"]
    with service.store.connection() as db:
        saved = "\n".join(db.iterdump())
    for secret in (
        credential["token"],
        "private-prompt-canary",
        "private-answer-canary",
        "credential-secret-canary",
    ):
        assert secret not in saved


@pytest.mark.parametrize(
    "method,path",
    [
        ("GET", "/v1/session"),
        ("GET", "/v1/data/workspace"),
        ("GET", "/v1/traces"),
        ("POST", "/v1/traces"),
        ("POST", "/v1/trace-outcomes"),
        ("GET", "/v1/trace-credentials/self"),
        ("POST", "/v1/trace-credentials"),
        ("GET", "/v1/inference/credentials"),
        ("POST", "/v1/inference/credentials"),
        ("POST", "/v1/inference/credentials/00000000-0000-0000-0000-000000000000/revoke"),
        ("GET", "/v1/inference/endpoints"),
        ("GET", "/v1/trained-models"),
        ("GET", "/v1/trained-models/00000000-0000-0000-0000-000000000000"),
        ("GET", "/v1/managed-runs/00000000-0000-0000-0000-000000000000/artifact"),
        (
            "GET",
            "/v1/managed-runs/00000000-0000-0000-0000-000000000000/files/merged/model.safetensors",
        ),
        ("GET", "/v1/inference/budgets"),
        ("POST", "/v1/inference/budgets"),
        ("GET", "/v1/inference/requests"),
        ("GET", "/v1/inference/requests/00000000-0000-0000-0000-000000000000/recovery"),
        ("POST", "/v1/inference/requests/00000000-0000-0000-0000-000000000000/charge"),
        ("POST", "/v1/plans"),
        ("POST", "/v1/environments/example/runs"),
    ],
)
def test_inference_credentials_do_not_grant_operator_or_capture_access(setup, method, path):
    service, api, wire = setup
    credential = issue(setup)
    response = api.request(method, path, headers=headers(credential), json={})
    assert response.status_code == 403, response.text
    assert response.headers["Cache-Control"] == "no-store"
    assert not wire["requests"] and not service.requests()


def test_existing_trace_credentials_still_cannot_call_models(setup):
    _, api, wire = setup
    record = api.post(
        "/v1/trace-credentials",
        json={
            "request_id": str(uuid4()),
            "name": "capture-only",
            "capture": {
                "project": "fixture",
                "workflow": "orders",
                "evidence_kind": "synthetic",
                "source_kind": "code",
                "source_ref": "synthetic:test",
            },
        },
    ).json()
    assert record["token"].startswith("fct_")
    assert call(api, record).status_code == 403
    assert not wire["requests"]


@pytest.mark.parametrize(
    "change", ["project", "model", "budget", "missing-model", "duplicate", "zero-usd"]
)
def test_issue_requires_the_reviewed_model_budget_and_project(setup, change):
    service, api, wire = setup
    spec = policy(service)
    if change == "project":
        spec["project"] = "another-project"
    elif change == "model":
        spec["models"][0]["digest"] = "f" * 64
    elif change == "budget":
        spec["models"][0]["budget_digest"] = "f" * 64
    elif change == "missing-model":
        spec["models"][0]["endpoint"] = "missing"
    elif change == "duplicate":
        spec["models"] *= 2
    else:
        spec["max_usd"] = "0"
    response = api.post("/v1/inference/credentials", json=spec)
    assert response.status_code in (403, 422), response.text
    assert service.credentials.list() == {"items": [], "errors": []}
    assert not wire["requests"]


@pytest.mark.parametrize(
    "changes",
    [
        {"max_tokens": 9},
        {"messages": [{"role": "user", "content": "x" * 129}]},
    ],
)
def test_application_input_output_limits_precede_dispatch_and_holds(setup, changes):
    service, api, wire = setup
    credential = issue(setup, max_output_tokens=8, max_input_chars=128)
    assert call(api, credential, **changes).status_code == 422
    assert not service.requests() and not wire["requests"]
    assert service.budgets.get("fixture-budget")["held_usd"] == "0.000000"


@pytest.mark.parametrize(
    "limits", [{"max_usd": "0.015"}, {"max_requests": 1}, {"requests_per_minute": 1}]
)
def test_allowances_fail_atomically_without_consuming_an_extra_shared_hold(
    setup, limits, monkeypatch
):
    monkeypatch.setattr(
        "faraday_compute.inference_credentials.now", lambda: "2026-12-09T20:00:01+00:00"
    )
    service, api, wire = setup
    credential = issue(setup, **limits)
    assert call(api, credential).status_code == 200
    assert call(api, credential).status_code == 429
    assert len(wire["requests"]) == len(service.requests()) == 1
    assert service.credentials.get(credential["id"])["used"] == 1
    assert service.budgets.get("fixture-budget")["held_usd"] == "0.010000"


def test_failed_requests_keep_application_and_shared_holds_until_review(setup):
    service, api, wire = setup
    credential = issue(setup, max_usd="0.01")
    wire["status"] = 500
    response = call(api, credential)
    assert response.status_code == 502 and "provider-error-secret" not in response.text
    assert call(api, credential).status_code == 429
    record = service.credentials.get(credential["id"])
    assert record["held_usd"] == "0.010000" and record["used"] == 1
    assert len(wire["requests"]) == 1
    identifier = response.json()["request_id"]
    service.budgets.reconcile(
        identifier,
        ReconcileCharge(charge_usd="0.01", evidence_ref="Fixture charge", expected_revision=0),
    )
    record = service.credentials.get(credential["id"])
    assert record["held_usd"] == "0.000000" and record["recorded_charges_usd"] == "0.010000"
    assert call(api, credential).status_code == 429


@pytest.mark.parametrize(
    "limits", [{"max_usd": "0.01", "max_concurrency": 8}, {"max_concurrency": 1}]
)
def test_concurrent_application_requests_cannot_overspend_or_exceed_concurrency(setup, limits):
    service, api, wire = setup
    credential = issue(setup, **limits)
    wire["release"].clear()
    with ThreadPoolExecutor(2) as pool:
        first = pool.submit(call, api, credential)
        assert wire["entered"].wait(3)
        second = pool.submit(call, api, credential)
        assert second.result(timeout=3).status_code == 429
        wire["release"].set()
        assert first.result(timeout=3).status_code == 200
    assert len(wire["requests"]) == 1
    assert service.credentials.get(credential["id"])["held_usd"] == "0.010000"


def test_revocation_stops_new_admission_but_does_not_replay_or_cancel_an_admitted_call(setup):
    service, api, wire = setup
    credential = issue(setup)
    wire["release"].clear()
    with ThreadPoolExecutor(1) as pool:
        first = pool.submit(call, api, credential)
        assert wire["entered"].wait(3)
        assert api.post(f"/v1/inference/credentials/{credential['id']}/revoke").status_code == 200
        assert call(api, credential).status_code == 401
        assert (
            api.get("/v1/inference/credentials/self", headers=headers(credential)).status_code
            == 401
        )
        wire["release"].set()
        assert first.result(timeout=3).status_code == 200
    assert len(wire["requests"]) == 1
    assert service.credentials.get(credential["id"])["status"] == "revoked"


def test_revocation_between_authentication_and_reservation_rolls_back_every_hold(
    setup, monkeypatch
):
    service, api, wire = setup
    credential = issue(setup)
    original = InferenceCredentials.prepare

    def revoke_before_reserve(self, identifier, body):
        result = original(self, identifier, body)
        self.revoke(identifier, "fixture")
        return result

    monkeypatch.setattr(InferenceCredentials, "prepare", revoke_before_reserve)
    assert call(api, credential).status_code == 401
    assert not wire["requests"] and not service.requests()
    assert service.budgets.get("fixture-budget")["held_usd"] == "0.000000"


def test_expired_credentials_are_rejected_before_dispatch(setup, monkeypatch):
    service, api, wire = setup
    credential = issue(setup)
    monkeypatch.setattr(
        "faraday_compute.inference_credentials.now", lambda: "9999-01-01T00:00:00+00:00"
    )
    assert call(api, credential).status_code == 401
    assert service.credentials.get(credential["id"])["status"] == "expired"
    assert not wire["requests"]


def test_corrupt_policy_is_denied_visible_to_operator_and_still_revocable(setup):
    service, api, wire = setup
    credential = issue(setup)
    with service.store.connection() as db:
        db.execute("UPDATE inference_credentials SET digest=?", ("f" * 64,))
    assert call(api, credential).status_code == 401
    assert service.credentials.list()["errors"][0]["id"] == credential["id"]
    assert api.post(f"/v1/inference/credentials/{credential['id']}/revoke").status_code == 200
    assert not wire["requests"]


def test_inference_credentials_are_redacted_from_selected_trace_content(setup):
    credential = issue(setup)
    cleaned, replacements = redact({"output": "Accidental value " + credential["token"]})
    assert replacements == 1 and credential["token"] not in json.dumps(cleaned)
    assert "[REDACTED]" in cleaned["output"]


def test_shared_controls_still_block_application_requests_without_consuming_its_allowance(
    setup, monkeypatch
):
    from faraday_compute.inference_budget import BudgetState

    service, api, wire = setup
    credential = issue(setup)
    service.set_enabled("test-model", False)
    assert call(api, credential).status_code == 403
    service.set_enabled("test-model", True)
    service.budgets.set_state("fixture-budget", BudgetState(enabled=False, reason="Fixture pause"))
    assert call(api, credential).status_code == 403
    service.budgets.set_state("fixture-budget", BudgetState(enabled=True, reason="Fixture resume"))
    monkeypatch.delenv("INFERENCE_TEST_KEY")
    assert call(api, credential).status_code == 503
    assert not wire["requests"] and not service.requests()
    assert service.credentials.get(credential["id"])["used"] == 0
    assert service.budgets.get("fixture-budget")["held_usd"] == "0.000000"
