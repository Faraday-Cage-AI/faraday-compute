"""Monthly budget checks through the API, MCP and actual admission transactions."""

import threading
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, date, datetime
from decimal import Decimal
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient
from test_access import access as access
from test_environments import benchmark as benchmark
from test_environments import environment as environment
from test_inference_budget import charge, chat, endpoint
from test_inference_budget import setup as setup
from test_managed_runs import managed as managed
from test_managed_sagemaker import aws_managed as aws_managed
from test_workspaces import login
from typer.testing import CliRunner

from faraday_compute import workspace_budget as monthly
from faraday_compute.api import create_app
from faraday_compute.cli import app
from faraday_compute.compute_policy import cloud_only
from faraday_compute.environment_models import EnvironmentBenchmark
from faraday_compute.inference import InferenceService
from faraday_compute.inference_models import InferenceError
from faraday_compute.store import Conflict, Store

ROUTE = "/v1/workspace-budget"


def policy(limit="2", **changes):
    return {
        "limit_usd": limit,
        "reset_day": 1,
        "storage_reserve_usd": "0",
        "projects": [],
        "expected_revision": 0,
        **changes,
    }


def change(store, limit, **options):
    return monthly.save(store, monthly.Change(**policy(limit, **options)), "reviewer")


@pytest.fixture(params=["aws_managed"] if cloud_only() else ["managed", "aws_managed"])
def budget_run(request):
    fixture = request.getfixturevalue(request.param)
    if request.param == "managed":
        return fixture
    runs, _, cloud, job = fixture
    # Keep both one-dollar limits above the synthetic AWS rate including cleanup.
    assert not cloud.calls
    return runs, job.model_copy(
        update={
            "training_timeout_seconds": 300,
            "serving_seconds": 300,
            "serving_requests": 0,
            "max_training_usd": Decimal("1"),
            "max_serving_usd": Decimal("1"),
        }
    )


def test_aggregate_cap_preflight_no_spend_and_atomic_race_across_ledgers(budget_run, settings):
    runs, req = budget_run
    inference = InferenceService(settings)
    inference.register(endpoint("fixture", "managed-inference"))
    try:
        change(runs.store, "2.30", storage_reserve_usd=".30")
        assert monthly.read(runs.store)["available_usd"] == "2.000000"
        barrier = threading.Barrier(2)

        def race(kind):
            barrier.wait(timeout=10)
            try:
                if kind == "training":
                    runs.submit(req, "training")
                else:
                    cfg = endpoint("fixture", "managed-inference")
                    inference._reserve(cfg, str(uuid4()), 1)
                return kind
            except (Conflict, InferenceError) as exc:
                assert "Monthly workspace" in str(exc)
                return "denied"

        with ThreadPoolExecutor(2) as pool:
            results = list(pool.map(race, ["training", "inference"]))
        assert results.count("denied") == 1
        view = monthly.read(runs.store)
        if "training" in results:
            assert view["held_usd"] == "2.000000" and view["status"] == "exhausted"
            assert not inference.requests()
        else:
            assert len(inference.requests()) == 1 and not runs.list()["items"]
            assert view["held_usd"] == "0.010000"
    finally:
        inference.close()


def test_project_usage_before_caps_and_after_charge_corrections(budget_run, setup, settings):
    service, _, _ = setup
    runs, request = budget_run
    service.complete(chat())
    first = service.requests()[0]["id"]
    run = runs.submit(request, "test")
    report = monthly.read(runs.store, include_projects=True)
    assert report["projects"] == [] and report["revision"] == 0
    assert report["active_compute_held_usd"] == "2.000000"
    assert report["finished_compute_held_usd"] == "0.000000"
    training, inference = report["project_usage"]
    assert training["project"] == runs.profile.project == "inventory-review"
    assert training["usage"]["training"]["held_usd"] == "1.000000"
    assert training["usage"]["serving"]["held_usd"] == "1.000000"
    assert inference["project"] == "pilot"
    assert inference["usage"]["inference"]["held_usd"] == "0.100000"
    assert inference["active_compute_held_usd"] == "0.000000"
    assert report["held_usd"] == "2.100000"
    assert "project_usage" not in monthly.read(runs.store)
    runs.stop(run["id"], "operator")
    runs.controller.tick(run["id"])
    service.budgets.reconcile(first, charge(".06"))
    service.budgets.reconcile(first, charge(".02", 1))
    runs.journal.reconcile(run["id"], "training", Decimal(".23"), "evidence", 0, "operator")
    with TestClient(
        create_app(settings), headers={"Authorization": "Bearer " + settings.token}
    ) as api:
        view = api.get(ROUTE).json()
        assert "compute_profile" not in view
        assert view["active_compute_held_usd"] == "0.000000"
        assert view["finished_compute_held_usd"] == view["held_usd"] == "1.000000"
        finished, pilot = view["project_usage"]
        assert finished["recorded_usd"] == "0.230000"
        assert finished["finished_compute_held_usd"] == "1.000000"
        assert pilot["recorded_usd"] == "0.020000"
        assert view["recorded_usd"] == "0.250000"
        assert all(token not in str(view) for token in [first, run["id"], "canary", "evidence"])
        projects = [{"project": "pilot", "limit_usd": "0.02"}]
        updated = api.post(ROUTE, json=policy("2", projects=projects)).json()
        assert updated["project_usage"] == view["project_usage"]
        assert updated["projects"][0]["status"] == "exhausted"
        assert updated["available_usd"] == "0.750000"
        assert api.get(ROUTE).json()["project_usage"] == updated["project_usage"]


def test_workspace_cap_cannot_raise_operator_allowance(
    aws_managed, settings, tmp_path, monkeypatch
):
    import asyncio

    from test_workspace_mcp import managed_operator_settings, operator, stdio, tool

    runs, _, cloud, req = aws_managed
    job = runs.submit(req, "test")
    runs.stop(job["id"], "test")
    runs.controller.tick(job["id"])
    settings = managed_operator_settings(settings, aws_managed, tmp_path, monkeypatch)

    async def read_mcp(api):
        async with stdio(api, settings, max_hold="1.00") as client:
            return (await tool(client, "list_budgets"))["workspace"]

    with operator(settings) as api:
        view = api.get(ROUTE).json()
        assert view["revision"] == 0
        allowance = runs.catalog()["compute_allowance"]
        profile = view["compute_profile"]
        assert profile["project"] == runs.profile.project
        assert profile["name"] == runs.profile.name
        assert profile["held_usd"] == profile["finished_held_usd"] == "4.000000"
        for k in ("available_usd", "limit_usd", "held_usd", "recorded_charges_usd"):
            assert profile[k] == allowance[k]
        assert job["id"] not in str(profile)
        saved = api.post(ROUTE, json=policy("100")).json()
        assert saved["available_usd"] == "96.000000"
        assert saved["compute_profile"] == profile
        assert "compute_profile" not in api.get(ROUTE + "/preview?reset_day=3").json()
        runs.journal.reconcile(job["id"], "training", Decimal(".23"), "evidence", 0, "operator")
        updated = api.get(ROUTE + "?history=true").json()
        assert updated["available_usd"] == "97.770000"
        refreshed = updated["compute_profile"]
        assert refreshed["finished_held_usd"] == "2.000000"
        assert refreshed["recorded_charges_usd"] == "0.230000"
        assert refreshed["available_usd"] == runs.catalog()["compute_allowance"]["available_usd"]
        assert "compute_profile" not in monthly.read(runs.store, managed=runs)
        assert asyncio.run(read_mcp(api))["compute_profile"] == refreshed
        assert not cloud.calls


def test_lower_limit_preserves_holds_and_idempotent_retry(budget_run):
    runs, req = budget_run
    record = runs.submit(req, "initial")
    assert monthly.read(runs.store)["revision"] == 0
    info = change(runs.store, "1.50")
    assert info["over_limit_usd"] == "0.500000" and info["available_usd"] == "0.000000"
    assert runs.submit(req, "retry") == record
    next_req = req.model_copy(update={"id": uuid4()})
    before = monthly.read(runs.store)
    quote = runs.prepare(next_req, include_blocked=True)
    assert quote["launch_blocked"] == {
        "reason": "workspace",
        "available_usd": "0.000000",
        "required_usd": "2.000000",
    }
    assert quote["launch_blockers"][0] == {
        **quote["launch_blocked"],
        "over_limit_usd": "0.500000",
        "shortfall_usd": "2.500000",
    }
    with pytest.raises(Conflict, match="Monthly workspace"):
        runs.submit(next_req, "another")
    assert monthly.read(runs.store) == before
    runs.stop(record["id"], "operator")
    runs.controller.tick(record["id"])
    assert monthly.read(runs.store)["held_usd"] == "2.000000"
    runs.journal.reconcile(record["id"], "training", Decimal(".10"), "receipt", 0, "operator")
    after = monthly.read(runs.store)
    assert after["recorded_usd"] == "0.100000" and after["held_usd"] == "1.000000"
    assert after["available_usd"] == "0.400000"


def test_projects_hold_precision_and_lifetime_still_applies(setup):
    service, calls, _ = setup
    change(service.store, "5", projects=[{"project": "pilot", "limit_usd": ".199999"}])
    service.complete(chat())
    assert service.endpoint("one")["monthly_available_usd"] == "0.099999"
    with pytest.raises(InferenceError, match="Monthly project") as e:
        service.complete(chat("two"))
    assert e.value.status == 429 and len(calls) == 1
    assert len(service.requests()) == 1
    change(service.store, "5", expected_revision=1)
    service.complete(chat())
    service.complete(chat())
    with pytest.raises(InferenceError, match="insufficient"):
        service.complete(chat())
    assert len(calls) == 3


def test_first_period_preview_includes_prior_month_and_retains_open_charges(
    setup, settings, monkeypatch
):
    service, _, _ = setup
    stamp = datetime(2028, 1, 31, 12, tzinfo=UTC)
    monkeypatch.setattr(monthly, "utc_now", lambda: stamp)
    monkeypatch.setattr("faraday_compute.inference_budget.now", lambda: stamp.isoformat())
    service.complete(chat())
    service.complete(chat())
    first = service.requests()[0]["id"]
    service.budgets.reconcile(first, charge(".06"))
    stamp = datetime(2028, 2, 15, tzinfo=UTC)
    original = monthly.read(service.store, history=True)
    assert original["recorded_usd"] == "0.000000" and not original["history"]

    with TestClient(
        create_app(settings), headers={"Authorization": "Bearer " + settings.token}
    ) as api:
        route = ROUTE + "/preview"
        for day in ("0", "32", "1.2"):
            assert api.get(route, params={"reset_day": day}).status_code == 422
        shown = api.get(route, params={"reset_day": 31}).json()
        assert shown == {
            "revision": 0,
            "reset_day": 31,
            "period_start": "2028-01-31",
            "next_reset": "2028-02-29",
            "recorded_usd": "0.060000",
            "held_usd": "0.100000",
        }
        scoped = api.get(route, params={"reset_day": 31, "include_projects": True}).json()
        assert scoped["project_usage"][0]["held_usd"] == "0.100000"
        assert scoped["project_usage"][0]["recorded_usd"] == "0.060000"
        assert api.get(ROUTE).json()["project_usage"][0]["recorded_usd"] == "0.000000"
        assert monthly.read(service.store, history=True) == original
        saved = api.post(ROUTE, json=policy(".20", reset_day=31)).json()
        assert all(saved[k] == v for k, v in shown.items() if k != "revision")
        assert saved["available_usd"] == "0.040000"
        next_view = api.get(route, params={"reset_day": 10}).json()
        assert next_view["revision"] == 1
        assert next_view["period_start"] == "2028-01-31"
        assert next_view["next_reset"] == "2028-03-10"
        assert next_view["recorded_usd"] == "0.060000"
        assert api.get(ROUTE).json()["reset_day"] == 31


def test_month_rollover_keeps_holds_and_corrects_charges_once(setup, monkeypatch):
    service, _, _ = setup
    day = datetime(2028, 2, 28, 23, 59, tzinfo=UTC)
    monkeypatch.setattr(monthly, "utc_now", lambda: day)
    monkeypatch.setattr("faraday_compute.inference_budget.now", lambda: day.isoformat())
    result = change(service.store, ".25", reset_day=31)
    assert result["period_start"] == "2028-01-31" and result["next_reset"] == "2028-02-29"
    service.complete(chat())
    service.complete(chat())
    first, second = [x["id"] for x in service.requests()]
    service.budgets.reconcile(first, charge(".06"))
    assert monthly.read(service.store)["available_usd"] == "0.090000"
    # Re-anchoring to a day earlier this month cannot clear either entry.
    info = change(service.store, ".25", expected_revision=1, reset_day=22)
    assert info["available_usd"] == "0.090000" and info["period_start"] == "2028-01-31"
    day = datetime(2028, 3, 22, tzinfo=UTC)
    assert monthly.read(service.store)["available_usd"] == "0.150000"
    service.budgets.reconcile(second, charge(".08"))
    service.budgets.reconcile(second, charge(".07", 1))
    after = monthly.read(service.store)
    assert after["recorded_usd"] == "0.070000" and after["held_usd"] == "0.000000"
    assert monthly.boundaries(31, date(2026, 12, 31)) == (date(2026, 12, 31), date(2027, 1, 31))


@pytest.mark.parametrize("scope", ["workspace", "project"])
def test_comparison_reports_the_blocking_limit_at_admission(benchmark, settings, scope):
    service, manifest, calls, _ = benchmark
    base = "/v1/environments/" + manifest["id"]
    body = {"protocol": "json_actions", "models": ["baseline", "candidate"], "max_cases": 2}
    headers = {"Authorization": f"Bearer {settings.token}"}
    with TestClient(create_app(settings), headers=headers) as api:
        quote = api.post(base + "/benchmark-plan", json=body).raise_for_status().json()
        assert not quote["blockers"]
        if scope == "project":
            change(service.store, "10", projects=[{"project": "workflow", "limit_usd": "0.799999"}])
        else:
            change(service.store, "0.999999", storage_reserve_usd="0.20")
        reply = api.post(
            base + "/runs",
            json={**body, "approved": True, "approved_plan": quote["approval_digest"]},
            headers={"Idempotency-Key": str(uuid4())},
        )
        assert reply.status_code == 409
        refusal = reply.json()["comparison_admission"]
        assert refusal["state"] == "rejected"
        blocked = api.post(base + "/benchmark-plan", json=body).raise_for_status().json()
        assert blocked["issues"] == refusal["issues"]
        (problem,) = blocked["issues"]
        assert problem["code"] == "monthly_budget" and problem["budget"] == scope
        assert problem["required_usd"] == "0.800000"
        assert problem["available_usd"] == "0.799999"
        assert not calls and not service.inference.requests()
        assert monthly.read(service.store)["held_usd"] == "0.000000"
        assert not service.reports()
        # Neither clients nor agents can enable privileged diagnostics in their payload.
        bad = api.post(base + "/benchmark-plan", json={**body, "include_budget_details": True})
        assert bad.status_code == 422
        public = service.plan(manifest["id"], EnvironmentBenchmark(**body))
        assert "available_usd" not in public["issues"][0]
        assert "required_usd" not in public["issues"][0]


def test_comparison_balances_stay_in_admin_previews_and_refusals(benchmark, access):
    service, manifest, calls, _ = benchmark
    url = "/v1/environments/" + manifest["id"]
    body = {"protocol": "json_actions", "models": ["baseline", "candidate"], "max_cases": 2}
    owner, operator = login(access), login(access, "guest@example.com")
    invite = "/v1/workspaces/home/invitations"
    with TestClient(create_app(access[0])) as api:
        ticket = (
            api.post(invite, headers=owner, json={"email": "guest@example.com", "role": "operator"})
            .raise_for_status()
            .json()
        )
        api.post(invite + "/" + ticket["id"] + "/accept", headers=operator).raise_for_status()
        change(service.store, "10", projects=[{"project": "workflow", "limit_usd": "0.123456"}])
        for user, private in [(owner, True), (operator, False)]:
            preview = api.post(url + "/benchmark-plan", headers=user, json=body).raise_for_status()
            submission = api.post(
                url + "/runs",
                headers={**user, "Idempotency-Key": str(uuid4())},
                json={**body, "approved": True, "approved_plan": preview.json()["approval_digest"]},
            )
            assert submission.status_code == 409
            assert submission.json()["comparison_admission"]["issues"] == preview.json()["issues"]
            assert preview.json()["issues"][0]["budget"] == "project"
            assert ("0.123456" in preview.text) is private
            assert ("0.123456" in submission.text) is private
    assert not calls and not service.reports()


def test_workflow_preview_checks_all_models_before_first_call(benchmark):
    service, manifest, calls, _ = benchmark
    spec = EnvironmentBenchmark(
        protocol="json_actions", models=["baseline", "candidate"], max_cases=2
    )
    change(service.store, ".79")
    plan = service.plan(manifest["id"], spec)
    assert [x["code"] for x in plan["issues"]] == ["monthly_budget"]
    assert not calls and not service.inference.requests()
    change(service.store, ".80", expected_revision=1)
    assert not service.plan(manifest["id"], spec)["issues"]
    service.run(manifest["id"], spec, str(uuid4()))
    assert monthly.read(service.store)["held_usd"] == "0.800000" and len(calls) == 8


@pytest.mark.parametrize(
    "invalid",
    [
        {"reset_day": 0},
        {"reset_day": 32},
        {"limit_usd": "-1"},
        {"limit_usd": "0.0000001"},
        {"limit_usd": "1", "storage_reserve_usd": "1.1"},
        {"projects": [{"project": "a", "limit_usd": "3"}]},
        {"projects": [{"project": "a", "limit_usd": "1"}] * 2},
        {"actor": "other"},
        {"expected_revision": False},
    ],
)
def test_reject_invalid_limits(invalid):
    with pytest.raises(ValueError):
        monthly.Change.model_validate(policy(**invalid))


def test_workspace_scope_roles_history_and_conflict(access):
    owner, member = login(access), login(access, "guest@example.com")
    with TestClient(create_app(access[0])) as api:
        assert api.get(ROUTE).status_code == 401
        space = api.post("/v1/workspaces", json={"name": "Sub"}, headers=owner).json()["id"]
        path = f"/w/{space}" + ROUTE
        people = f"/v1/workspaces/{space}"
        invitation = api.post(
            people + "/invitations",
            headers=owner,
            json={"email": "guest@example.com", "role": "operator"},
        ).json()["id"]
        assert (
            api.post(people + "/invitations/" + invitation + "/accept", headers=member).status_code
            == 200
        )
        assert "project_usage" not in api.get(path + "?history=true", headers=member).json()
        assert "finished_compute_held_usd" not in api.get(path, headers=member).json()
        assert "compute_profile" not in api.get(path, headers=member).json()
        assert api.get(path, headers=owner).json()["project_usage"] == []
        assert api.get(path + "/request-holds", headers=member).status_code == 403
        assert api.get(path + "/compute-holds", headers=member).status_code == 403
        aws_review = path + "/aws-billing?profile=example"
        assert api.get(aws_review, headers=member).status_code == 403
        assert api.get(aws_review, headers=owner).json()["items"] == []
        grouped = path + "/aws-billing?group_by_profile=true"
        assert api.get(grouped, headers=member).status_code == 403
        assert api.get(grouped, headers=owner).json()["items"] == []
        assert api.get(path + "/request-holds", headers=owner).json()["items"] == []
        assert api.get(path + "/compute-holds", headers=owner).json()["items"] == []
        assert (
            api.get(path + "/preview?reset_day=1&include_projects=true", headers=member).status_code
            == 403
        )
        assert api.get(path + "/notice", headers=member).status_code == 403
        assert api.get(path + "/notice", headers=owner).json() == {"alert": None}
        assert api.get(path + "/preview?reset_day=15", headers=member).status_code == 403
        assert api.get(path + "/preview?reset_day=15", headers=owner).json()["revision"] == 0
        assert api.post(path, headers=member, json=policy()).status_code == 403
        assert api.post(path, headers=owner, json=policy("0")).json()["revision"] == 1
        assert api.post(path, headers=owner, json=policy()).status_code == 409
        notice = api.get(path + "/notice", headers=owner).json()["alert"]
        assert notice["status"] == "exhausted" and notice["other_alerts"] == 0
        assert api.get(ROUTE + "/notice", headers=owner).json() == {"alert": None}
        data = api.get(f"/w/{space}/v1/data/workspace", headers=member).json()
        assert "budget_alert" not in data
        assert "history" not in api.get(path + "?history=true", headers=member).json()
        body = api.get(path + "?history=true", headers=owner).json()
        assert (
            body["status"] == "exhausted" and body["history"][0]["actor"] == "operator@example.com"
        )
        assert api.get(ROUTE, headers=owner).json()["revision"] == 0
        assert (
            api.get(f"/w/{space}/v1/data/workspace", headers=owner).json()["budget_alert"]["status"]
            == "exhausted"
        )
        assert (
            api.patch(
                people + "/members/" + invitation, headers=owner, json={"role": "admin"}
            ).status_code
            == 200
        )
        assert api.post(path, headers=member, json=policy(expected_revision=1)).status_code == 200
        assert api.get(path + "/request-holds", headers=member).status_code == 200
        assert api.get(path + "/compute-holds", headers=member).status_code == 200
        assert api.post("/v1/operator/drain", headers=member).status_code == 403


def test_cli_preview_and_readback(settings, monkeypatch, tmp_path):
    monkeypatch.setenv("FARADAY_DATA_DIR", str(settings.data_dir))
    path = tmp_path / "monthly.json"
    path.write_text(monthly.Change(**policy("1.5")).model_dump_json())
    runner = CliRunner()
    args = ["managed", "workspace-budget"]
    assert (
        runner.invoke(app, args).exit_code == 0 and monthly.read(Store(settings))["revision"] == 0
    )
    result = runner.invoke(app, [*args, "--set-from", str(path)])
    assert result.exit_code == 0, result.output
    assert "1.500000" in runner.invoke(app, args).output
    assert runner.invoke(app, [*args, "--set-from", str(path)]).exit_code != 0


def test_mcp_reads_current_scope_and_refuses_over_budget_quote(setup, settings):
    import asyncio

    from test_workspace_mcp import operator, stdio, tool

    service, calls, _ = setup
    change(service.store, "0.09")

    async def exercise(api):
        async with stdio(api, settings, max_hold="1.00") as client:
            result = await tool(client, "list_budgets")
            assert result["workspace"]["available_usd"] == "0.090000"
            assert "reviewer" not in str(result) and "history" not in str(result)
            response = await client.call_tool(
                "quote_inference", {"model": "one", "prompts": ["fixture"], "max_tokens": 8}
            )
            assert response.is_error and "monthly budget" in response.content[0].text

    with operator(settings) as api:
        asyncio.run(exercise(api))
    assert not calls and not service.requests()


def test_mcp_project_usage_is_independently_paged_and_private(setup, settings):
    import asyncio

    from test_workspace_mcp import operator, stdio, tool

    service, _, _ = setup
    service.complete(chat())
    change(service.store, "1", projects=[{"project": "unused", "limit_usd": ".8"}])

    async def exercise(api):
        async with stdio(api, settings, max_hold="1.00") as client:
            first = await tool(client, "list_budgets", limit=1)
            assert first["next_offset"] is None
            assert first["workspace"]["reset_day"] == 1
            assert first["workspace"]["usage"]["inference"] == {
                "held_usd": "0.100000",
                "recorded_usd": "0.000000",
            }
            projects = first["workspace"]["project_usage"]
            assert projects["next_offset"] == 1
            assert projects["items"][0]["project"] == "pilot"
            assert projects["items"][0]["usage"]["inference"]["held_usd"] == "0.100000"
            assert all(word not in str(projects) for word in ("canary", "reviewer", "history"))
            second = await tool(client, "list_budgets", limit=1, offset=1)
            next_projects = second["workspace"]["project_usage"]
            assert next_projects["items"][0]["project"] == "unused"
            assert next_projects["next_offset"] is None

    with operator(settings) as api:
        asyncio.run(exercise(api))


def test_current_holds_survive_budget_enable_and_concurrent_config_updates(setup):
    service, _, _ = setup
    service.complete(chat())
    barrier = threading.Barrier(2)

    def set_cap(cap):
        barrier.wait(timeout=10)
        try:
            return change(service.store, cap)["limit_usd"]
        except Conflict:
            return "denied"

    with ThreadPoolExecutor(2) as pool:
        results = list(pool.map(set_cap, [".11", ".12"]))
    assert results.count("denied") == 1
    actual = monthly.read(service.store, history=True)
    assert len(actual["history"]) == 1 and actual["held_usd"] == "0.100000"
    assert monthly.notice(service.store)["budget_alert"]["status"] == "near"
    with pytest.raises(InferenceError, match="Monthly workspace"):
        service.complete(chat())
    assert len(service.requests()) == 1


def test_many_reservations_grouped_by_budget_with_exact_overflow_recovery(setup):
    service, _, _ = setup
    change(service.store, "100", projects=[{"project": "pilot", "limit_usd": "10"}])
    service.complete(chat())
    # Enough large reconciliations to exceed the signed SQLite SUM range.
    n = 9_225
    with service.store.connection() as db:
        db.execute("BEGIN IMMEDIATE")
        db.executemany(
            "INSERT INTO inference_budget_reservations "
            "(request_id,budget,reserved_micro,held_micro,charge_micro) "
            "VALUES(?, 'pilot-budget',1000,0,999999999999999)",
            [(str(i),) for i in range(n)],
        )
        db.executemany(
            "INSERT INTO inference_budget_events (request_id,budget,at,action,detail) "
            "VALUES(?,'pilot-budget',?,'charge_reconciled','{}')",
            [(str(i), monthly.utc_now().isoformat()) for i in range(n)],
        )
        report = monthly.snapshot(db)
        assert report["recorded_usd"] == str(Decimal("999999999.999999") * n)
        assert report["held_usd"] == "0.100000"
        assert report["status"] == "exhausted"
        assert report["projects"][0]["recorded_usd"] == report["recorded_usd"]


@pytest.mark.parametrize("bad_hold,bad_charge", [(123, 1), (0, -5), (-5, 0)])
def test_invalid_rows_cannot_disappear_in_a_subtotal(setup, bad_hold, bad_charge):
    service, _, _ = setup
    with service.store.connection() as db:
        db.execute("BEGIN IMMEDIATE")
        db.executemany(
            "INSERT INTO inference_budget_reservations "
            "(request_id,budget,reserved_micro,held_micro,charge_micro) "
            "VALUES(?, 'pilot-budget',1000,?,?)",
            [("first", 0, 100), ("second", bad_hold, bad_charge)],
        )
        db.executemany(
            "INSERT INTO inference_budget_events (request_id,budget,at,action,detail) "
            "VALUES(?,'pilot-budget',?,'charge_reconciled','{}')",
            [(rid, monthly.utc_now().isoformat()) for rid in ("first", "second")],
        )
        with pytest.raises(Conflict, match="Incomplete"):
            monthly.snapshot(db)


def test_budget_notices_follow_charges_and_recovery_without_reloading(setup, settings, monkeypatch):
    service, _, _ = setup
    with TestClient(
        create_app(settings), headers={"Authorization": "Bearer " + settings.token}
    ) as api:
        route = ROUTE + "/notice"
        assert api.get(route).json() == {"alert": None}
        result = change(service.store, ".125", projects=[{"project": "pilot", "limit_usd": ".10"}])
        assert api.get(route).json() == {"alert": None}
        service.complete(chat())
        assert api.get(route).json() == {
            "alert": {
                "project": "pilot",
                "status": "exhausted",
                "available_usd": "0.000000",
                "next_reset": result["next_reset"],
                "other_alerts": 1,
            }
        }
        rid = service.requests()[0]["id"]
        service.budgets.reconcile(rid, charge(".08"))
        alert = api.get(route).json()["alert"]
        assert alert["status"] == "near" and alert["available_usd"] == "0.020000"
        assert alert["other_alerts"] == 0
        service.budgets.reconcile(rid, charge(".07", 1))
        assert api.get(route).json() == {"alert": None}

        def incomplete(*_, **__):
            raise Conflict("Incomplete archive accounting")

        monkeypatch.setattr(monthly, "snapshot", incomplete)
        assert api.get("/v1/data/workspace").json()["budget_notice_unavailable"] is True
        assert api.get(route).status_code == 409
        with pytest.raises(Conflict, match="Incomplete"):
            service.complete(chat())
        assert len(service.requests()) == 1


def test_holds_of_runs_admitted_by_the_go_operator_count_under_their_project(setup):
    """The Go operator keeps a run in run_orders, not managed_runs. Its hold still counts."""
    service, _, _ = setup
    store = service.store
    change(store, "10", projects=[{"project": "pilot", "limit_usd": "4"}])
    with store.connection() as db:
        db.execute("BEGIN")
        db.execute(
            "INSERT INTO run_orders(id,request_key,plan_digest,plan,project,deadline) "
            "VALUES(?,?,?,CAST(? AS jsonb),?,now() + interval '1 hour')",
            ("a" * 32, "go-run", "b" * 64, "{}", "pilot"),
        )
        db.execute(
            "INSERT INTO managed_compute_holds VALUES(?,?,?,?,NULL,0)",
            ("a" * 32, "training", 3_000_000, 3_000_000),
        )
        report = monthly.snapshot(db, include_projects=True)
        pilot = next(p for p in report["projects"] if p["project"] == "pilot")
        assert pilot["held_usd"] == "3.000000" and report["active_compute_held_usd"] == "3.000000"
        with pytest.raises(Conflict, match=r"Monthly project budget has \$1\.000000 available"):
            monthly.require_funds(db, {"pilot": 2_000_000})
        monthly.require_funds(db, {"pilot": 1_000_000})
        db.execute(
            "UPDATE run_orders SET phase='failed', finished_at=now() WHERE id=?", ("a" * 32,)
        )
        report = monthly.snapshot(db, include_projects=True)
        assert report["active_compute_held_usd"] == "0.000000"
        assert report["finished_compute_held_usd"] == "3.000000"
