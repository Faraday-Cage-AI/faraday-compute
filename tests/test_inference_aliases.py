"""Real HTTP routing, revision races and application/budget boundaries."""

from concurrent.futures import ThreadPoolExecutor
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient
from test_inference import config, request
from test_inference import wire as _wire
from test_inference_credentials import policy
from test_inference_stream import collect
from test_inference_stream import streaming as _streaming
from typer.testing import CliRunner

from faraday_compute.api import create_app
from faraday_compute.cli import app
from faraday_compute.inference import InferenceService
from faraday_compute.inference_aliases import AliasCreate, AliasPromote, AliasRollback, AliasState
from faraday_compute.inference_budget import BudgetState, InferenceBudget
from faraday_compute.inference_credentials import InferenceCredentialSpec
from faraday_compute.inference_models import InferenceError
from faraday_compute.store import Conflict

wire, streaming = _wire, _streaming


def target(service, name="test-model"):
    endpoint = service.endpoint(name)
    return {
        "endpoint": name,
        "endpoint_digest": endpoint["digest"],
        "budget_digest": endpoint["budget"]["digest"],
        "reason": "Synthetic routing qualification",
    }


def create(service, name="orders"):
    return service.aliases.create(AliasCreate(name=name, **target(service)))


def promote(service, current, endpoint="candidate-v2"):
    return service.aliases.change(
        current["name"],
        AliasPromote(expected_digest=current["digest"], **target(service, endpoint)),
    )


@pytest.fixture
def setup(settings, wire):
    service = InferenceService(settings)
    for name, model in [("test-model", "weights-v1"), ("candidate-v2", "weights-v2")]:
        service.register(config(wire, name=name, model=model, limits={"max_requests": 100}))
    with TestClient(
        create_app(settings), headers={"Authorization": "Bearer " + settings.token}
    ) as api:
        yield service, api, wire
    service.close()


def test_create_promote_rollback_and_restart_keep_one_client_name(setup, settings):
    service, api, wire = setup
    response = api.post("/v1/inference/aliases", json={"name": "orders", **target(service)})
    assert response.status_code == 201, response.text
    one = response.json()
    assert one["revision"] == 1 and one["actor"] == "operator-token"
    assert response.headers["Cache-Control"] == "no-store"
    body = request(model="orders").model_dump(mode="json")
    first = api.post("/v1/chat/completions", json=body).json()
    assert first["model"] == "orders" and first["faraday"]["alias_revision"] == 1
    assert first["faraday"]["endpoint"] == "test-model"
    two = api.post(
        "/v1/inference/aliases/orders/promote",
        json={"expected_digest": one["digest"], **target(service, "candidate-v2")},
    ).json()
    second = api.post("/v1/chat/completions", json=body).json()
    assert second["model"] == "orders" and second["faraday"]["alias_revision"] == 2
    assert second["faraday"]["endpoint"] == "candidate-v2"
    rollback = api.post(
        "/v1/inference/aliases/orders/rollback",
        json={
            "expected_digest": two["digest"],
            "to_revision": 1,
            "reason": "Restore measured baseline",
        },
    )
    assert rollback.status_code == 200, rollback.text
    three = rollback.json()
    assert three["revision"] == 3 and three["restored_revision"] == 1
    assert api.post("/v1/chat/completions", json=body).json()["faraday"]["alias_revision"] == 3
    assert [item[1]["model"] for item in wire["requests"]] == [
        "weights-v1",
        "weights-v2",
        "weights-v1",
    ]
    assert service.endpoint("test-model")["requests_used"] == 2
    assert service.endpoint("candidate-v2")["requests_used"] == 1
    assert all(r["budget"]["held_usd"] == "0.010000" for r in service.requests())
    history = api.get("/v1/inference/aliases/orders/events").json()["items"]
    assert [r["action"] for r in history] == ["created", "promoted", "rolled_back"]
    restarted = InferenceService(settings)
    assert restarted.aliases.get("orders")["digest"] == three["digest"]
    assert len(restarted.requests()) == 3
    restarted.close()


def test_application_allowlist_controls_alias_after_promotion(setup):
    service, api, wire = setup
    current = create(service)
    credential = service.credentials.issue(
        InferenceCredentialSpec.model_validate(policy(service)), "test"
    )
    headers = {"Authorization": "Bearer " + credential["token"]}
    body = request(model="orders").model_dump(mode="json")
    first = api.post("/v1/chat/completions", json=body, headers=headers)
    assert first.status_code == 200, first.text
    receipt = first.json()["faraday"]
    assert receipt["model"] == "orders" and receipt["alias_revision"] == 1
    assert "alias_digest" not in receipt and "budget_snapshot" not in receipt
    assert "orders" in [m["id"] for m in api.get("/v1/models", headers=headers).json()["data"]]
    promote(service, current)
    denied = api.post("/v1/chat/completions", json=body, headers=headers)
    assert denied.status_code == 403 and len(wire["requests"]) == 1
    assert len(service.requests()) == 1
    assert "orders" not in [m["id"] for m in api.get("/v1/models", headers=headers).json()["data"]]
    grants = [
        {
            "endpoint": n,
            "digest": service.endpoint(n)["digest"],
            "budget_digest": service.endpoint(n)["budget"]["digest"],
        }
        for n in ["test-model", "candidate-v2"]
    ]
    both = service.credentials.issue(
        InferenceCredentialSpec.model_validate(policy(service, models=grants)), "test"
    )
    admitted = api.post(
        "/v1/chat/completions", json=body, headers={"Authorization": "Bearer " + both["token"]}
    )
    assert admitted.status_code == 200 and admitted.json()["model"] == "orders"
    assert wire["requests"][-1][1]["model"] == "weights-v2"
    for method, route, data in [
        ("GET", "/v1/inference/aliases", None),
        ("GET", "/v1/inference/aliases/orders/events", None),
        ("POST", "/v1/inference/aliases", {"name": "unauthorized", **target(service)}),
        (
            "POST",
            "/v1/inference/aliases/orders/rollback",
            {"expected_digest": current["digest"], "to_revision": 1, "reason": "test"},
        ),
    ]:
        assert api.request(method, route, json=data, headers=headers).status_code == 403


def test_routing_change_before_reservation_makes_no_call_or_hold(setup, monkeypatch):
    service, _, wire = setup
    current = create(service)
    reserve = service._reserve

    def change_before_reserve(*args, **kwargs):
        promote(service, current)
        return reserve(*args, **kwargs)

    monkeypatch.setattr(service, "_reserve", change_before_reserve)
    with pytest.raises(InferenceError, match="model name changed") as caught:
        service.complete(request(model="orders"))
    assert caught.value.status == 409 and caught.value.before_reservation
    assert not wire["requests"] and not service.requests()
    assert service.budgets.get("fixture-budget")["held_usd"] == "0.000000"


def test_inflight_request_keeps_old_revision_while_new_requests_switch(setup):
    service, _, wire = setup
    current = create(service)
    wire["release"].clear()
    with ThreadPoolExecutor() as pool:
        pending = pool.submit(service.complete, request(model="orders"))
        assert wire["entered"].wait(2)
        promote(service, current)
        wire["release"].set()
        first = pending.result(timeout=4)
    assert first["faraday"]["alias_revision"] == 1 and first["faraday"]["endpoint"] == "test-model"
    second = service.complete(request(model="orders"))
    assert (
        second["faraday"]["alias_revision"] == 2 and second["faraday"]["endpoint"] == "candidate-v2"
    )
    assert [item[1]["model"] for item in wire["requests"]] == ["weights-v1", "weights-v2"]


def test_concurrent_edits_have_one_winner_and_audited_history(setup):
    service, _, wire = setup
    current = create(service)
    with ThreadPoolExecutor() as pool:
        futures = [pool.submit(promote, service, current) for _ in range(2)]
    assert sum(isinstance(f.exception(), Conflict) for f in futures) == 1
    assert service.aliases.get("orders")["revision"] == 2
    assert len(service.aliases.history("orders")["items"]) == 2 and not wire["requests"]


def test_pause_is_local_to_alias_and_rollback_cannot_revive_disabled_target(setup):
    service, api, wire = setup
    one = create(service)
    paused = service.aliases.change(
        "orders", AliasState(expected_digest=one["digest"], enabled=False, reason="Pause routing")
    )
    assert (
        api.post("/v1/chat/completions", json=request(model="orders").model_dump()).status_code
        == 403
    )
    assert not wire["requests"] and not service.requests()
    service.complete(request())
    changed = promote(service, paused)
    assert not changed["enabled"]
    service.set_enabled("test-model", False)
    with pytest.raises(Conflict, match="Resume"):
        service.aliases.change(
            "orders",
            AliasRollback(
                expected_digest=changed["digest"], to_revision=1, reason="Try old target"
            ),
        )
    assert service.aliases.get("orders")["revision"] == changed["revision"]


def test_model_names_cannot_shadow_endpoints_chain_or_change_projects(setup):
    service, _, wire = setup
    with pytest.raises(Conflict, match="already exists"):
        create(service, "test-model")
    one = create(service)
    with pytest.raises(Conflict, match="immutable"):
        service.register(config(wire, name="orders"))
    with pytest.raises(Conflict, match="registered"):
        service.aliases.create(
            AliasCreate(name="chain", **{**target(service), "endpoint": "orders"})
        )
    service.budgets.create(
        InferenceBudget(
            name="another",
            project="different",
            max_usd="1",
            reserve_per_request_usd="0.01",
            approval_ref="Synthetic only",
        )
    )
    service.register(config(wire, name="other-project", budget="another"))
    with pytest.raises(Conflict, match="original budget project"):
        promote(service, one, "other-project")
    assert not wire["requests"] and service.aliases.get("orders")["revision"] == 1


def test_missing_or_stale_target_and_budget_approval_fail_closed(setup):
    service, api, wire = setup
    for overrides in [
        {"endpoint_digest": "0" * 64},
        {"budget_digest": "0" * 64},
        {"endpoint": "missing"},
    ]:
        response = api.post(
            "/v1/inference/aliases", json={"name": "orders", **target(service), **overrides}
        )
        assert response.status_code == 409
    assert (
        api.post(
            "/v1/inference/aliases",
            json={"name": "orders", **target(service), "base_url": wire["url"]},
        ).status_code
        == 422
    )
    assert service.aliases.list()["items"] == [] and not wire["requests"]
    service.budgets.set_state("fixture-budget", BudgetState(enabled=False, reason="Paused"))
    with pytest.raises(Conflict, match="Resume"):
        create(service)


def test_alias_rechecks_managed_source_and_lease_guard_on_each_dispatch(setup):
    service, _, wire = setup
    one = create(service)
    with service.store.connection() as db:
        db.execute("INSERT INTO managed_endpoints VALUES (?,?)", ("test-model", str(uuid4())))
    calls = []

    def no_longer_approved(db, identifier, request=None):
        calls.append(identifier)
        raise InferenceError(403, "Managed source or lease is no longer approved")

    service.managed_guard = no_longer_approved
    with pytest.raises(InferenceError, match="no longer approved"):
        service.complete(request(model="orders"))
    two = promote(service, one)
    with pytest.raises(InferenceError, match="no longer approved"):
        service.aliases.change(
            "orders",
            AliasRollback(expected_digest=two["digest"], to_revision=1, reason="Old worker"),
        )
    assert calls and not service.requests() and not wire["requests"]


def test_corrupt_history_and_head_do_not_silently_change_routing(setup):
    service, _, _ = setup
    one = create(service)
    two = promote(service, one)
    with service.store.connection() as db:
        db.execute("UPDATE inference_alias_events SET body='{}' WHERE revision=1")
    with pytest.raises(Conflict, match="integrity"):
        service.aliases.change(
            "orders",
            AliasRollback(expected_digest=two["digest"], to_revision=1, reason="Invalid history"),
        )
    with service.store.connection() as db:
        db.execute("UPDATE inference_aliases SET body='{}'")
    with pytest.raises(Conflict, match="integrity"):
        service.complete(request(model="orders"))
    listed = service.aliases.list()
    assert listed["items"] == [] and listed["errors"][0]["name"] == "orders"
    assert not service.requests()


def test_stream_chunks_and_receipts_keep_alias_and_one_target(streaming):
    service, wire = streaming
    create(service)
    session = service.streams.start(
        request(model="orders", stream=True, stream_options={"include_usage": True})
    )
    items = collect(session)
    assert all(
        item["model"] == "orders" for item in items if isinstance(item, dict) and "model" in item
    )
    record = service.request(session.id)
    assert (
        record["model"] == "orders"
        and record["endpoint"] == "test-model"
        and record["alias_revision"] == 1
    )
    assert record["budget"]["held_usd"] == "0.010000" and len(wire["calls"]) == 1
    assert wire["calls"][0][1]["model"] == "model-under-test"
    assert record["status"] == "completed" and items[-1] == "[DONE]"
    with service.store.connection() as db:
        saved = "\n".join(db.iterdump())
    assert "private-prompt-canary" not in saved and "not-code" not in saved


@pytest.mark.parametrize("stream", [False, True])
def test_reviewed_alias_header_rejects_stale_browser_target_without_dispatch(setup, stream):
    service, api, wire = setup
    one = create(service)
    promote(service, one)
    response = api.post(
        "/v1/chat/completions",
        json=request(model="orders", stream=stream).model_dump(),
        headers={"X-Faraday-Alias-Digest": one["digest"]},
    )
    assert response.status_code == 409 and "Refresh" in response.text
    assert not service.requests() and not wire["requests"]


def test_cli_changes_use_the_same_revision_checks_and_never_call_a_model(
    setup, settings, monkeypatch
):
    service, _, wire = setup
    monkeypatch.setenv("FARADAY_DATA_DIR", str(settings.data_dir))
    monkeypatch.setenv("FARADAY_TENANT", settings.tenant)
    runner = CliRunner()
    root = ["inference", "alias"]
    result = runner.invoke(
        app, [*root, "create", "orders", "--endpoint", "test-model", "--reason", "Reviewed v1"]
    )
    assert result.exit_code == 0, result.output
    one = service.aliases.get("orders")
    result = runner.invoke(
        app,
        [
            *root,
            "promote",
            "orders",
            "--endpoint",
            "candidate-v2",
            "--expected-digest",
            one["digest"],
            "--reason",
            "Reviewed v2",
        ],
    )
    assert result.exit_code == 0, result.output
    two = service.aliases.get("orders")
    for enabled, flag in [(False, "--pause"), (True, "--enable")]:
        result = runner.invoke(
            app,
            [
                *root,
                "state",
                "orders",
                "--expected-digest",
                service.aliases.get("orders")["digest"],
                "--reason",
                "Reviewed state",
                flag,
            ],
        )
        assert result.exit_code == 0, result.output
        assert service.aliases.get("orders")["enabled"] is enabled
    result = runner.invoke(
        app,
        [
            *root,
            "rollback",
            "orders",
            "--to-revision",
            "1",
            "--expected-digest",
            two["digest"],
            "--reason",
            "Stale review",
        ],
    )
    assert result.exit_code != 0
    result = runner.invoke(
        app,
        [
            *root,
            "rollback",
            "orders",
            "--to-revision",
            "1",
            "--expected-digest",
            service.aliases.get("orders")["digest"],
            "--reason",
            "Restore baseline",
        ],
    )
    assert result.exit_code == 0, result.output
    assert service.aliases.get("orders")["endpoint"] == "test-model"
    assert runner.invoke(app, [*root, "events", "orders"]).exit_code == 0
    assert not wire["requests"] and not service.requests()


def test_failed_provider_keeps_alias_receipt_and_hold_without_fallback(setup):
    service, _, wire = setup
    create(service)
    wire["status"] = 500
    with pytest.raises(InferenceError):
        service.complete(request(model="orders"))
    records = service.requests()
    assert len(wire["requests"]) == len(records) == 1
    assert records[0]["model"] == "orders" and records[0]["alias_revision"] == 1
    assert records[0]["status"] == "failed" and records[0]["budget"]["held_usd"] == "0.010000"


def test_multiple_names_share_the_target_request_allowance(setup):
    service, _, wire = setup
    service.register(config(wire, name="bounded", limits={"max_requests": 1}))
    for name in ["route-one", "route-two"]:
        service.aliases.create(AliasCreate(name=name, **target(service, "bounded")))
    service.complete(request(model="route-one"))
    with pytest.raises(InferenceError) as caught:
        service.complete(request(model="route-two"))
    assert caught.value.status == 429
    assert len(wire["requests"]) == len(service.requests()) == 1
    assert service.endpoint("bounded")["requests_remaining"] == 0


@pytest.mark.parametrize("body", ["[]", "null", "{}"])
def test_corrupt_current_record_is_reported_without_hiding_valid_names(setup, body):
    service, _, _ = setup
    create(service, "valid")
    create(service, "broken")
    with service.store.connection() as db:
        db.execute("UPDATE inference_aliases SET body=? WHERE name='broken'", (body,))
    result = service.aliases.list()
    assert [item["name"] for item in result["items"]] == ["valid"]
    assert result["errors"][0]["name"] == "broken"


def test_missing_current_history_entry_blocks_routing(setup):
    service, _, wire = setup
    create(service)
    with service.store.connection() as db:
        db.execute("DELETE FROM inference_alias_events WHERE name='orders'")
    with pytest.raises(Conflict, match="history"):
        service.complete(request(model="orders"))
    assert not wire["requests"] and not service.requests()
