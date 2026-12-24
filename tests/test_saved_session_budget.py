"""Saved model budget recovery through the public API and MCP, with an inert worker."""

import asyncio
import time
from decimal import Decimal
from uuid import uuid4

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from test_managed_request_fit import limits
from test_managed_sagemaker import aws_managed as aws_managed
from test_managed_sagemaker import review_session
from test_managed_sagemaker import stopped_model as stopped_model
from test_workspace_mcp import managed_operator_settings, operator, stdio, tool

from faraday_compute import inference
from faraday_compute import workspace_budget as monthly
from faraday_compute.api import create_app
from faraday_compute.budget_sessions import budget_sessions
from faraday_compute.inference_budget import BudgetState, InferenceBudget
from faraday_compute.managed_api import managed_router
from faraday_compute.managed_models import ServeSavedModel
from faraday_compute.managed_serving import SavedServing
from faraday_compute.managed_store import ManagedStore
from faraday_compute.portability import Completion
from faraday_compute.store import Conflict


def committed(runs):
    bill = monthly.read(runs.store)
    return Decimal(bill["held_usd"]) + Decimal(bill["recorded_usd"])


def test_review_preserves_schedule_and_checks_all_limits_before_issuing_a_quote(stopped_model):
    runs, cloud, parent = stopped_model
    app = FastAPI()
    app.include_router(managed_router(runs))
    path = f"/v1/managed-runs/{parent}/serve"
    opts = dict(
        serving_seconds=900,
        serving_requests=1001,
        idle_seconds=120,
        ready_at=int(time.time()) + 600,
        l4_only=True,
    )
    params = dict(opts, prefer_warm=True, include_blocked=True)
    serving = SavedServing(runs)
    gpu = Decimal(serving.quote(parent, 900, 1)["max_serving_usd"])
    base = committed(runs) + gpu
    limits(runs, str(base + Decimal(".059999")), project=str(base + Decimal(".04")), storage=".03")
    ledger = monthly.read(runs.store)
    with TestClient(app) as client:
        # The default endpoint is still fail-fast.
        with pytest.raises(Conflict, match="inference budget"):
            client.get(path, params=opts)
        response = client.get(path, params=params)
        assert response.status_code == 200
        blocked = response.json()
        assert blocked["action"] == "blocked" and blocked["reserved"] is False
        assert "quote_sha256" not in blocked
        assert [x["reason"] for x in blocked["launch_blockers"]] == [
            "requests",
            "workspace",
            "project",
        ]
        assert blocked["request_fit"] == dict(
            serving_requests=2,
            inference_hold_usd="0.020000",
            total_hold_usd=str(gpu + Decimal(".02")),
        )
        one_over = client.get(path, params={**params, "serving_requests": 3}).json()
        assert one_over["launch_blockers"][0]["shortfall_usd"] == "0.000001"
        assert one_over["request_fit"] == blocked["request_fit"]
        allowed = client.get(path, params={**params, "serving_requests": 2}).json()
        assert allowed["action"] == "start" and "request_fit" not in allowed
        for key in [
            "artifact_sha256",
            "ready_at",
            "prewarm_at",
            "idle_seconds",
            "l4_only",
            "serving_seconds",
            "max_serving_usd",
            "cleanup_seconds",
            "run_id",
        ]:
            assert allowed[key] == blocked[key]
        assert ledger == monthly.read(runs.store) and not cloud.calls
        body = ServeSavedModel(
            **{**opts, "serving_requests": 2},
            id=uuid4(),
            quote_sha256=allowed["quote_sha256"],
            max_serving_usd=allowed["max_serving_usd"],
        )
        limits(runs, str(base + Decimal(".009999")))
        with pytest.raises(Conflict, match="Monthly workspace"):
            serving.submit(parent, body, "test")
        too_low = client.get(path, params=params).json()
        assert too_low["action"] == "blocked" and "request_fit" not in too_low
        assert "quote_sha256" not in too_low
        assert committed(runs) + gpu == base and not cloud.calls
        limits(runs, str(base + Decimal(".02")))
        key = serving.submit(parent, body, "test")["id"]
        assert serving.submit(parent, body, "test")["id"] == key
        # A quote for a session that already exists has no new capacity requirement.
        wait = client.get(path, params=params).json()
        assert wait["action"] == "wait" and wait["serving"]["session_id"] == key
        assert "quote_sha256" not in wait and "request_fit" not in wait
        assert wait["additional_compute_hold_usd"] == "0" and not cloud.calls


def test_serving_never_suggests_zero_or_trims_the_gpu(stopped_model):
    runs, cloud, parent = stopped_model
    serving = SavedServing(runs)
    runs.profile.max_reserved_usd = Decimal("4")
    plan = serving.quote(parent, 900, 1001, include_blocked=True)
    assert plan["action"] == "blocked" and "quote_sha256" not in plan
    assert [x["reason"] for x in plan["launch_blockers"]] == ["requests", "compute"]
    assert "request_fit" not in plan and not cloud.calls


def test_mcp_inspection_has_no_approval_and_requotes_the_tighter_host_cap(
    aws_managed, stopped_model, settings, tmp_path, monkeypatch
):
    runs, cloud, parent = stopped_model
    settings = managed_operator_settings(settings, aws_managed, tmp_path, monkeypatch)
    gpu = Decimal(SavedServing(runs).quote(parent, 900, 1)["max_serving_usd"])
    limits(runs, str(committed(runs) + gpu + Decimal(".04")))
    before = monthly.read(runs.store)

    async def exercise(api):
        async with stdio(api, settings, max_hold=str(gpu + Decimal(".029999"))) as client:
            args = dict(run_id=parent, serving_seconds=900, idle_seconds=60, l4_only=True)
            for count in [5, 3]:
                info = await tool(client, "quote_serving", serving_requests=count, **args)
                assert info["inspect_only"] and info["run_id"] is None
                assert "approval_digest" not in info and "quote_sha256" not in info
                assert info["host_limit"]["status"] == "exceeds_limit"
                assert info["request_fit"]["serving_requests"] == 2
                if count == 5:
                    assert info["action"] == "blocked"
                    assert info["launch_blocked"]["reason"] == "workspace"
                    assert info["studio_path"] == "/studio/budgets?workspace=home"
                else:
                    assert "studio_path" not in info and info["next_action"] == "review_host_limit"
            fresh = await tool(client, "quote_serving", serving_requests=2, **args)
            assert fresh["approval_digest"] and "request_fit" not in fresh
            assert fresh["total_hold_usd"] == info["request_fit"]["total_hold_usd"]
            assert fresh["l4_only"] and fresh["idle_seconds"] == 60
            assert before == monthly.read(runs.store) and not cloud.calls

    with operator(settings) as api:
        asyncio.run(exercise(api))


def test_session_review_checks_the_saved_profile_tenant_and_endpoint_binding(
    aws_managed, monkeypatch
):
    from test_managed_sagemaker import evaluating

    runs, _, _, _ = aws_managed
    original, _ = evaluating(aws_managed, monkeypatch)
    key = original["id"]
    runs.controller.tick(key)
    budget = runs.profile.inference_budget
    runs.inference.budgets.create(
        InferenceBudget(
            name="other-requests",
            project=runs.profile.project,
            reserve_per_request_usd=".01",
            max_usd="1",
            approval_ref="test",
        )
    )
    assert not budget_sessions(runs.journal, "other-requests").items
    other = ManagedStore(runs.store, "different-tenant")
    assert not budget_sessions(other, budget).items
    # Even during controller recovery, a paused or closing session needs review.
    runs.stop(key, "operator")
    runs.profile = None
    [session] = budget_sessions(runs.journal, budget).items
    assert session.stop_requested and session.run_id == key
    with runs.store.connection() as db:
        db.execute(
            "UPDATE inference_budget_bindings SET budget='other-requests' "
            "WHERE endpoint=(SELECT endpoint FROM managed_endpoints WHERE run_id=?)",
            (key,),
        )
    with pytest.raises(Conflict, match="budget binding"):
        budget_sessions(runs.journal, budget)


def test_incomplete_accounting_keeps_a_live_session_visible_and_stoppable(
    aws_managed, stopped_model, settings, tmp_path, monkeypatch
):
    _, cloud, parent = stopped_model
    cfg = managed_operator_settings(settings, aws_managed, tmp_path, monkeypatch)
    app = create_app(cfg)
    runs = app.state.managed_runs
    root = "/v1/managed-runs"
    budget = runs.profile.inference_budget
    sent = []
    monkeypatch.setattr(inference, "AwsCompleter", lambda _: lambda *_: sent.append(True))
    with TestClient(app, headers={"Authorization": "Bearer " + cfg.token}) as client:
        key = SavedServing(runs).submit(parent, review_session(runs, parent), "operator")["id"]
        for _ in range(3):
            runs.controller.tick(key)
        resource = next(k for k in cloud.objects if isinstance(k, tuple) and k[0] == "endpoint")
        cloud.objects[resource]["EndpointStatus"] = "InService"
        runs.controller.tick(key)
        runs.controller.tick(key)
        healthy = runs.catalog()
        active = runs.get(key)
        assert active["request_state"] == "serving"
        calls = list(cloud.calls)
        with runs.store.connection() as db:
            db.execute(
                "INSERT INTO inference_budget_reservations "
                "(request_id,budget,reserved_micro,held_micro,charge_micro) VALUES (?,?,100,0,100)",
                ("unmatched", budget),
            )
        response = client.get(root + "/catalog")
        assert response.status_code == 200, response.text
        catalog = response.json()
        assert catalog["inference_budget_unavailable"] is True
        assert catalog["inference_allowance"] is None and "customer_budget" not in catalog
        assert catalog["compute_holds"] == healthy["compute_holds"]
        assert catalog["available"] is True
        current = client.get(root + "/" + key).json()
        assert current in client.get(root).json()["items"]
        assert "evaluation_cases" not in current
        detail = client.get(root + "/" + key, params={"include_cases": "true"}).json()
        assert len(detail.pop("evaluation_cases")) == current["progress"]["evaluation"]["total"]
        assert detail == current
        assert current["request_state"] == "budget_unavailable"
        assert current["phase"] == "serving" and current["revision"] == active["revision"]
        chat = dict(
            model=active["progress"]["endpoint"]["model"],
            messages=[{"role": "user", "content": "hello"}],
        )
        assert client.post("/v1/chat/completions", json=chat).status_code == 409
        assert client.get("/v1/inference/budgets").status_code == 409
        endpoints = client.get("/v1/inference/endpoints").json()
        row = next(r for r in endpoints if r["config"]["name"] == chat["model"])
        assert row["funding_limit"] == "unavailable" and row["funded_requests"] == 0

        async def check(remote):
            async with stdio(remote, cfg) as mcp:
                target = (await tool(mcp, "list_compute_targets"))["targets"][0]
                assert target["connected"] and not target["managed_training_available"]
                assert "inference_budget_unavailable" in target["customer_preflight"]["blockers"]
                report = await tool(mcp, "list_budgets", sessions_for=budget)
                assert report["balances_unavailable"] is True
                assert "workspace" not in report and "items" not in report
                [session] = report["sessions"]["items"]
                assert session["run_id"] == key and not session["stop_requested"]
                status = await tool(mcp, "training_status", run_id=key)
                assert status["request_state"] == "budget_unavailable"

        with operator(cfg, active_app=app) as remote:
            asyncio.run(check(remote))
        assert cloud.calls == calls and runs.catalog()["compute_holds"] == healthy["compute_holds"]
        assert not sent and not runs.inference.requests()
        assert client.post(f"{root}/{key}/stop").json()["stop_requested"]
        runs.controller.tick(key)
        cloud.objects.pop(resource)
        for _ in range(5):
            runs.controller.tick(key)
        assert runs.get(key)["phase"] == "stopped"
        with runs.store.connection() as db:
            assert (
                db.execute(
                    "SELECT COUNT(*) FROM inference_budget_reservations WHERE budget=?", (budget,)
                ).fetchone()[0]
                == 1
            )


def test_smaller_session_reuses_saved_weights_and_stops_at_its_reviewed_request_count(
    aws_managed, stopped_model, settings, tmp_path, monkeypatch
):
    """Exercise the same GET, POST and chat routes as an authenticated Studio client."""
    fixture, cloud, parent = stopped_model
    cfg = managed_operator_settings(settings, aws_managed, tmp_path, monkeypatch)
    app = create_app(cfg)
    runs = app.state.managed_runs
    endpoint = f"/v1/managed-runs/{parent}/serve"
    options = dict(serving_seconds=900, serving_requests=5, idle_seconds=120, prefer_warm=True)
    sent = []

    def complete(_target, messages):
        sent.append(messages[0]["content"])
        return Completion("done", prompt_tokens=3, completion_tokens=2, usage_reported=True)

    monkeypatch.setattr(inference, "AwsCompleter", lambda _: complete)
    with TestClient(app, headers={"Authorization": "Bearer " + cfg.token}) as client:
        base = committed(fixture)
        original = client.get(endpoint, params=options).json()
        compute = Decimal(original["max_serving_usd"])
        limits(fixture, str(base + compute + Decimal("0.029999")))
        assert client.get(endpoint, params=options).status_code == 409
        options["include_blocked"] = True
        blocked = client.get(endpoint, params=options).json()
        count = blocked["request_fit"]["serving_requests"]
        assert count == 2 and not cloud.calls and committed(runs) == base
        quote = client.get(endpoint, params={**options, "serving_requests": count}).json()
        body = {
            k: quote[k]
            for k in (
                "serving_seconds",
                "serving_requests",
                "idle_seconds",
                "max_serving_usd",
                "quote_sha256",
            )
        }
        started = client.post(endpoint, json={"id": str(uuid4()), **body})
        assert started.status_code == 202
        key = started.json()["id"]
        assert committed(runs) == base + compute
        budget = runs.profile.inference_budget
        sessions = "/v1/managed-runs/budget-sessions"

        def snapshot():
            response = client.get(sessions, params={"budget": budget})
            assert response.status_code == 200, response.text
            assert response.headers["cache-control"] == "no-store"
            return response.json()

        assert client.get(sessions, params={"budget": "absent"}).status_code == 404
        [planned] = snapshot()["items"]
        assert planned["run_id"] == key and planned["phase"] == "queued"
        assert Decimal(planned["serving_hold_usd"]) == compute
        assert planned["rate_basis"] == "ceiling"

        for _ in range(3):
            runs.controller.tick(key)
        resource = next(k for k in cloud.objects if isinstance(k, tuple) and k[0] == "endpoint")
        cloud.objects[resource]["EndpointStatus"] = "InService"
        runs.controller.tick(key)
        assert runs.get(key)["phase"] == "evaluating"
        runs.controller.tick(key)
        active = runs.get(key)
        assert active["phase"] == "serving" and active["progress"]["evaluation"]["gate_passed"]
        assert active["progress"]["artifact"] == runs.get(parent)["progress"]["artifact"]
        model = active["progress"]["endpoint"]["model"]
        runs.inference.budgets.set_state(budget, BudgetState(enabled=False, reason="pause test"))
        before, calls = monthly.read(runs.store), list(cloud.calls)
        paused = snapshot()
        for current in (runs.get(key), runs.list()["items"][0]):
            assert current["request_state"] == "budget_unavailable"
            assert current["revision"] == active["revision"]
        [live] = paused["items"]
        assert live["phase"] == "serving" and live["run_id"] == key != parent
        assert live["idle_expires_at"] < live["expires_at"]
        assert not live["stop_requested"] and "endpoint" not in live

        async def check(remote):
            async with stdio(remote, cfg) as mcp:
                report = await tool(mcp, "list_budgets", sessions_for=budget)
                assert report["sessions"] == paused
                run = await tool(mcp, "training_status", run_id=key)
                assert run["request_state"] == "budget_unavailable"
                assert "approval_digest" not in report

        with operator(cfg, active_app=app) as remote:
            asyncio.run(check(remote))
        assert monthly.read(runs.store) == before and cloud.calls == calls
        runs.inference.budgets.set_state(budget, BudgetState(enabled=True, reason="resume test"))

        assert runs.get(key)["request_state"] == "serving"

        def ask(text):
            return client.post(
                "/v1/chat/completions",
                json={"model": model, "messages": [{"role": "user", "content": text}]},
            )

        for remaining, text in [(2, "one"), (1, "two")]:
            reuse = client.get(endpoint, params=options).json()
            assert reuse["action"] == "reuse" and reuse["serving"]["session_id"] == key
            assert reuse["serving"]["requests_remaining"] == remaining
            assert reuse["additional_compute_hold_usd"] == "0"
            assert ask(text).status_code == 200
        assert ask("over").status_code == 429
        assert sent == ["one", "two"] and len(runs.inference.requests()) == 2
        runs.controller.tick(key)
        assert (
            runs.get(key)["phase"] == "stopping" and not runs.inference.endpoint(model)["enabled"]
        )
        runs.controller.tick(key)
        assert cloud.objects[resource]["EndpointStatus"] == "Deleting"
        assert snapshot()["items"][0]["phase"] == "stopping"
        cloud.objects.pop(resource)
        for _ in range(5):
            runs.controller.tick(key)
        assert runs.get(key)["phase"] == "stopped"
        assert snapshot()["items"] == []
        names = [name for name, _ in cloud.calls]
        assert names.count("create_endpoint") == 1 and "create_training_job" not in names
