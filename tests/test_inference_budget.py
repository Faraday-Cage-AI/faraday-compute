import json
import threading
import uuid
from concurrent.futures import ThreadPoolExecutor
from decimal import Decimal

import pytest
from fastapi.testclient import TestClient
from pydantic import ValidationError
from typer.testing import CliRunner

from faraday_compute.api import create_app
from faraday_compute.cli import app
from faraday_compute.inference import InferenceError, InferenceService
from faraday_compute.inference_budget import BudgetState, InferenceBudget, ReconcileCharge
from faraday_compute.inference_models import ChatRequest, InferenceEndpoint
from faraday_compute.portability import Completion
from faraday_compute.store import Conflict


def allowance(**changes):
    return InferenceBudget.model_validate(
        dict(
            name="pilot-budget",
            project="pilot",
            max_usd="0.30",
            reserve_per_request_usd="0.10",
            max_concurrency=2,
            approval_ref="Synthetic budget review",
            **changes,
        )
    )


def endpoint(name="one", budget="pilot-budget"):
    return InferenceEndpoint(
        name=name,
        budget=budget,
        provider="custom",
        model="synthetic",
        base_url="http://127.0.0.1:9999/v1",
        model_revision="fixture",
        api_key_env="BUDGET_TEST_KEY",
        data_policy_ref="Synthetic only",
        limits={"max_requests": 100, "max_concurrency": 8},
        pricing={
            "input_usd_per_million": 1,
            "output_usd_per_million": 2,
            "reviewed_on": "2026-12-08",
            "source": "Synthetic fixture rates",
        },
    )


def chat(name="one"):
    return ChatRequest(model=name, messages=[{"role": "user", "content": "prompt-secret-canary"}])


def charge(amount, revision=0):
    return ReconcileCharge(
        charge_usd=amount, evidence_ref="Synthetic billing review", expected_revision=revision
    )


@pytest.fixture
def setup(settings, monkeypatch):
    calls = []
    response = Completion(
        text="answer-secret-canary", prompt_tokens=10, completion_tokens=5, usage_reported=True
    )

    class Fixture:
        def __init__(self, _):
            pass

        def __call__(self, *args):
            calls.append(args)
            if isinstance(response, Exception):
                raise response
            return response

    monkeypatch.setattr("faraday_compute.inference.HTTPCompleter", Fixture)
    monkeypatch.setenv("BUDGET_TEST_KEY", "key-secret-canary")
    service = InferenceService(settings)
    service.budgets.create(allowance())
    service.register(endpoint())
    service.register(endpoint("two"))

    def respond(value):
        nonlocal response
        response = value

    return service, calls, respond


def test_required_budget_migration_and_immutable_binding(setup, settings):
    service, calls, _ = setup
    legacy = endpoint("legacy", budget=None)
    service.register(legacy)
    assert service.preview(chat("legacy"))["provider_requests_made"] == 0
    with pytest.raises(InferenceError, match="Attach a reviewed"):
        service.complete(chat("legacy"))
    assert not calls and not service.requests()
    before = service.endpoint("legacy")["digest"]
    service.bind_budget("legacy", "pilot-budget")
    assert service.endpoint("legacy")["digest"] == before
    with pytest.raises(Conflict, match="immutable budget binding"):
        service.bind_budget("legacy", "pilot-budget")
    with pytest.raises(Conflict, match="immutable"):
        service.budgets.create(allowance())
    with pytest.raises(KeyError):
        service.register(endpoint("missing-budget", "does-not-exist"))
    assert "missing-budget" not in [e["config"]["name"] for e in service.endpoints()]
    service.complete(chat("legacy"))
    assert InferenceService(settings).endpoint("legacy")["budget"]["held_usd"] == "0.100000"


def test_estimates_keep_holds_and_shared_money_blocks_before_dispatch(setup, settings):
    service, calls, _ = setup
    for name in ["one", "two", "one"]:
        result = service.complete(chat(name))
        assert result["faraday"]["budget"]["recorded_charge_usd"] is None
        assert result["faraday"]["budget"]["held_usd"] == "0.100000"
        assert Decimal(result["faraday"]["budget"]["estimated_usd"]) == Decimal("0.00002")
    budget = InferenceService(settings).budgets.get("pilot-budget")
    assert budget["available_usd"] == "0.000000" and budget["recorded_charges_usd"] == "0.000000"
    assert budget["pending"] == 0 and not budget["can_dispatch"]
    service.set_enabled("one", False)
    service.set_enabled("one", True)
    with pytest.raises(InferenceError) as exc:
        service.complete(chat())
    assert exc.value.status == 429 and len(calls) == len(service.requests()) == 3


@pytest.mark.parametrize("max_concurrency,expected", [(1, 1), (128, 3)])
def test_atomic_shared_reservations_across_service_instances(settings, max_concurrency, expected):
    service = InferenceService(settings)
    spec = allowance().model_copy(update={"max_concurrency": max_concurrency})
    service.budgets.create(spec)
    for i in range(8):
        service.register(endpoint(f"model-{i}"))
    barrier = threading.Barrier(8)

    def reserve(i):
        local = InferenceService(settings)
        barrier.wait(timeout=10)
        try:
            local._reserve(endpoint(f"model-{i}"), str(uuid.uuid4()), 10)
            return True
        except InferenceError:
            return False

    with ThreadPoolExecutor(max_workers=8) as pool:
        accepted = list(pool.map(reserve, range(8)))
    assert sum(accepted) == expected
    assert service.budgets.get("pilot-budget")["pending"] == expected
    assert len(service.requests()) == expected


def test_failure_unknown_usage_and_recovery_never_release_money(setup, settings):
    service, calls, respond = setup
    respond(ValueError("provider-secret-canary"))
    with pytest.raises(InferenceError):
        service.complete(chat())
    failed = service.requests()[0]
    assert failed["budget"]["held_usd"] == "0.100000"
    respond(Completion(text="no usage"))
    result = service.complete(chat("two"))
    assert result["usage"] is None and result["faraday"]["budget"]["estimated_usd"] is None
    pending_id = str(uuid.uuid4())
    service._reserve(endpoint(), pending_id, 10)
    with pytest.raises(Conflict, match="runner has stopped"):
        service.budgets.reconcile(pending_id, charge("0"))
    recovered = InferenceService(settings)
    recovered.acknowledge_unknown(pending_id)
    assert recovered.budgets.get("pilot-budget")["held_usd"] == "0.300000"
    assert recovered.budgets.get("pilot-budget")["pending"] == 0
    assert recovered.budgets.get("pilot-budget")["unknown_estimates"] == 3
    assert len(calls) == 2
    for path in settings.data_dir.rglob("*"):
        if path.is_file():
            assert all(
                secret not in path.read_bytes()
                for secret in [
                    b"prompt-secret-canary",
                    b"answer-secret-canary",
                    b"provider-secret-canary",
                    b"key-secret-canary",
                ]
            )


def test_reconcile_is_revision_checked_audited_and_durable(setup, settings):
    service, _, _ = setup
    request_id = service.complete(chat())["id"]
    service.budgets.reconcile(request_id, charge("0.025001"))
    budget = service.budgets.get("pilot-budget")
    assert budget["available_usd"] == "0.274999" and budget["held_usd"] == "0.000000"
    assert budget["recorded_charges_usd"] == "0.025001"
    with pytest.raises(Conflict, match="revision changed"):
        service.budgets.reconcile(request_id, charge("0"))
    service.budgets.reconcile(request_id, charge("0", revision=1))
    restarted = InferenceService(settings)
    record = restarted.request(request_id)
    assert (
        record["budget"]["revision"] == 2 and record["budget"]["recorded_charge_usd"] == "0.000000"
    )
    assert record["budget_snapshot"]["reserved_usd"] == "0.100000"
    events = restarted.budgets.audit("pilot-budget")
    assert events[-1]["detail"]["before"]["recorded_charge_usd"] == "0.025001"
    assert events[-1]["detail"]["provider_verified"] is False
    assert len(restarted.budgets.audit("pilot-budget", events[-2]["seq"])) == 1


def test_duplicate_id_and_concurrent_charge_do_not_double_release(setup):
    service, calls, _ = setup
    request_id = service.complete(chat())["id"]
    with pytest.raises(InferenceError) as exc:
        service.complete(chat("two"), request_id)
    assert exc.value.status == 409 and len(calls) == 1

    def reconcile(_):
        try:
            service.budgets.reconcile(request_id, charge("0.01"))
            return True
        except Conflict:
            return False

    with ThreadPoolExecutor(max_workers=2) as pool:
        assert sum(pool.map(reconcile, [0, 1])) == 1
    assert service.budgets.get("pilot-budget")["available_usd"] == "0.290000"


def test_estimate_overrun_and_recorded_overage_pause_shared_budget(setup):
    service, calls, respond = setup
    respond(
        Completion(text="fixture", prompt_tokens=120001, completion_tokens=0, usage_reported=True)
    )
    request_id = service.complete(chat())["id"]
    b = service.budgets.get("pilot-budget")
    assert not b["enabled"] and b["held_usd"] == "0.120001" and b["review_required"] == 1
    with pytest.raises(InferenceError):
        service.complete(chat("two"))
    with pytest.raises(Conflict):
        service.budgets.set_state("pilot-budget", BudgetState(enabled=True, reason="review"))
    service.budgets.reconcile(request_id, charge("0.4"))
    b = service.budgets.get("pilot-budget")
    assert b["over_limit_usd"] == "0.100000" and b["available_usd"] == "0.000000"
    with pytest.raises(Conflict):
        service.budgets.set_state("pilot-budget", BudgetState(enabled=True, reason="review"))
    service.budgets.reconcile(request_id, charge("0.12", 1))
    assert not service.budgets.get("pilot-budget")["enabled"]
    service.budgets.set_state(
        "pilot-budget", BudgetState(enabled=True, reason="corrected billing line")
    )
    assert service.budgets.get("pilot-budget")["can_dispatch"] and len(calls) == 1


def test_manual_pause_does_not_release_pending_or_reset_usage(setup):
    service, _, _ = setup
    request_id = str(uuid.uuid4())
    service._reserve(endpoint(), request_id, 10)
    service.budgets.set_state("pilot-budget", BudgetState(enabled=False, reason="review"))
    with pytest.raises(InferenceError):
        service.complete(chat("two"))
    service._settle(request_id, status="completed")
    service.budgets.set_state("pilot-budget", BudgetState(enabled=True, reason="review complete"))
    assert service.budgets.get("pilot-budget")["held_usd"] == "0.100000"


def test_decimal_prices_at_reserve_boundary_do_not_cause_false_overrun(setup):
    service, _, respond = setup
    spec = allowance().model_copy(
        update={"name": "micro-budget", "reserve_per_request_usd": Decimal("0.000007")}
    )
    service.budgets.create(spec)
    config = endpoint("micro-model", "micro-budget").model_dump()
    config["pricing"]["input_usd_per_million"] = 0.14
    service.register(InferenceEndpoint.model_validate(config))
    respond(Completion(text="fixture", prompt_tokens=50, completion_tokens=0, usage_reported=True))
    result = service.complete(chat("micro-model"))
    assert Decimal(result["faraday"]["budget"]["estimated_usd"]) == Decimal("0.000007")
    assert service.budgets.get("micro-budget")["enabled"]
    assert service.budgets.get("micro-budget")["review_required"] == 0


@pytest.mark.parametrize("value", ["NaN", "Infinity", "-1", "0.0000001", "1000000001", True])
def test_invalid_money_rejected(value):
    with pytest.raises(ValidationError):
        charge(value)


def test_budget_integrity_failure_prevents_dispatch(setup):
    service, calls, _ = setup
    with service.store.connection() as db:
        row = db.execute("SELECT body FROM inference_budgets").fetchone()
        body = json.loads(row["body"])
        body["config"]["max_usd"] = "10000"
        db.execute("UPDATE inference_budgets SET body=?", (json.dumps(body),))
    with pytest.raises(Conflict, match="integrity"):
        service.complete(chat())
    assert not calls


def test_endpoint_list_keeps_unrelated_budgets_usable_during_review(setup):
    service, calls, _ = setup
    service.budgets.create(allowance().model_copy(update={"name": "separate"}))
    third = service.register(endpoint("three", "separate"))
    with service.store.connection() as db:
        db.execute("UPDATE inference_budgets SET body='{}' WHERE name='pilot-budget'")
    listed = {entry["config"]["name"]: entry for entry in service.endpoints()}
    assert listed["three"] == third
    for name in ("one", "two"):
        assert listed[name]["funding_limit"] == "unavailable"
        assert listed[name]["budget"] is None and listed[name]["funded_requests"] == 0
        with pytest.raises(Conflict, match="integrity"):
            service.endpoint(name)
        with pytest.raises(Conflict, match="integrity"):
            service.complete(chat(name))
    assert not calls
    service.complete(chat("three"))
    assert len(calls) == 1


def test_old_holds_are_paged_and_reconciled_entries_leave_the_queue(settings):
    service = InferenceService(settings)
    spec = allowance().model_copy(update={"max_usd": Decimal("10")})
    service.budgets.create(spec)
    service.register(endpoint())
    ids = []
    for _ in range(53):
        request_id = str(uuid.uuid4())
        ids.append(request_id)
        service._reserve(endpoint(), request_id, 10)
        service._settle(request_id, status="failed")
    first = service.budgets.held_requests("pilot-budget")
    assert len(first["items"]) == 50 and first["items"][0]["id"] == ids[0]
    assert ids[0] not in [r["id"] for r in service.requests()]
    second = service.budgets.held_requests("pilot-budget", first["next_cursor"])
    assert [r["id"] for r in second["items"]] == ids[50:]
    assert second["next_cursor"] is None
    service.budgets.reconcile(ids[0], charge("0"))
    assert service.budgets.held_requests("pilot-budget")["items"][0]["id"] == ids[1]


def test_authenticated_api_validation_no_network_and_oversized_body(setup, settings):
    service, calls, _ = setup
    request_id = service.complete(chat())["id"]
    with TestClient(create_app(settings)) as client:
        assert client.get("/v1/inference/budgets").status_code == 401
        assert (
            client.post(f"/v1/inference/requests/{request_id}/charge", json={}).status_code == 401
        )
        client.headers["Authorization"] = f"Bearer {settings.token}"
        invalid = client.post(
            "/v1/inference/budgets", json={"name": "secret-canary", "max_usd": "secret-canary"}
        )
        assert invalid.status_code == 422 and "secret-canary" not in invalid.text
        assert client.post("/v1/inference/budgets", content=b"x" * 2_097_153).status_code == 413
        assert client.get("/v1/inference/budgets").json()[0]["held_usd"] == "0.100000"
        assert (
            client.get(
                "/v1/inference/budgets/pilot-budget/holds?after=999999999999999999999"
            ).status_code
            == 422
        )
        assert (
            client.post(
                f"/v1/inference/requests/{request_id}/charge",
                json=charge("0.01").model_dump(mode="json"),
            ).status_code
            == 200
        )
        assert (
            client.post(
                f"/v1/inference/requests/{request_id}/charge",
                json=charge("0.01").model_dump(mode="json"),
            ).status_code
            == 409
        )
        created = allowance().model_dump(mode="json") | {"name": "other-budget"}
        assert client.post("/v1/inference/budgets", json=created).status_code == 201
        service.register(endpoint("unbound", None))
        assert (
            client.post(
                "/v1/inference/endpoints/unbound/budget", json={"budget": "other-budget"}
            ).status_code
            == 200
        )
        assert (
            client.post(
                "/v1/inference/endpoints/unbound/budget", json={"budget": "pilot-budget"}
            ).status_code
            == 409
        )
        assert (
            client.post(
                "/v1/inference/budgets/other-budget/state",
                json={"enabled": False, "reason": "review"},
            ).json()["enabled"]
            is False
        )
        assert (
            client.get("/v1/inference/budgets/other-budget/events").json()[-1]["action"] == "paused"
        )
    assert len(calls) == 1


def test_cli_create_attach_reconcile_and_safe_validation(setup, settings, monkeypatch, tmp_path):
    service, _, _ = setup
    monkeypatch.setenv("FARADAY_DATA_DIR", str(settings.data_dir))
    runner = CliRunner()
    file = tmp_path / "budget.json"
    config = allowance().model_dump(mode="json") | {"name": "cli-budget"}
    file.write_text(json.dumps(config))
    assert runner.invoke(app, ["inference", "budget", "create", str(file)]).exit_code == 0
    service.register(endpoint("cli-model", None))
    assert (
        runner.invoke(app, ["inference", "attach-budget", "cli-model", "cli-budget"]).exit_code == 0
    )
    request_id = service.complete(chat("cli-model"))["id"]
    args = [
        "inference",
        "reconcile-charge",
        request_id,
        "--charge-usd",
        "0.02",
        "--evidence-ref",
        "fixture review",
        "--expected-revision",
        "0",
    ]
    result = runner.invoke(app, args)
    assert result.exit_code == 0 and json.loads(result.stdout)["revision"] == 1
    for action in ["pause", "resume"]:
        assert (
            runner.invoke(
                app, ["inference", "budget", action, "cli-budget", "--reason", "fixture review"]
            ).exit_code
            == 0
        )
    args[4] = "secret-canary"
    result = runner.invoke(app, args)
    assert result.exit_code == 1 and "secret-canary" not in result.output


def test_large_reconciled_history_preserves_exact_microdollars(setup):
    service, _, _ = setup
    # Each correction fits the public limit. The total exceeds the BIGINT range.
    n, amount = 10000, 10**15 - 1
    with service.store.connection() as db:
        db.executemany(
            "INSERT INTO inference_requests VALUES (?, 'one', 'completed', '{}')",
            [(str(i),) for i in range(n)],
        )
        db.executemany(
            "INSERT INTO inference_budget_reservations "
            "(request_id,budget,reserved_micro,held_micro,charge_micro) "
            "VALUES (?, 'pilot-budget', 100000, 0, ?)",
            [(str(i), amount) for i in range(n)],
        )
    ledger = service.budgets.get("pilot-budget")
    assert ledger["requests"] == ledger["unknown_estimates"] == n
    assert ledger["recorded_charges_usd"] == "9999999999999.990000"
    assert ledger["available_usd"] == "0.000000"
    assert not ledger["can_dispatch"]


def test_missing_request_cannot_release_a_hold(setup):
    service, calls, _ = setup
    with service.store.connection() as db:
        db.execute(
            "INSERT INTO inference_budget_reservations "
            "(request_id,budget,reserved_micro,held_micro) "
            "VALUES ('orphan', 'pilot-budget', 100000, 100000)"
        )
    with pytest.raises(Conflict, match="Incomplete inference budget accounting"):
        service.budgets.get("pilot-budget")
    assert not calls
