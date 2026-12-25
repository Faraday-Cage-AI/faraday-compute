"""The CLI and Studio MCP should calculate one reviewable monthly limit."""

import asyncio
import json
from datetime import UTC, datetime

import httpx
from test_access import access as access
from test_inference_budget import charge, chat
from test_inference_budget import setup as setup
from test_mcp_account import Edge, read
from test_mcp_budgets import APPLY, PREVIEW, approval, plan, session, status
from typer.testing import CliRunner

from faraday_compute import archive_budget, workspace_budget
from faraday_compute.cli import app
from faraday_compute.store import Store

CMD = ["managed", "workspace-budget", "--desired-balance-usd"]


def test_held_charges_and_storage_count_once_in_both_clients(access, setup, settings, monkeypatch):
    service, calls, _ = setup
    service.complete(chat())
    service.budgets.reconcile(service.requests()[0]["id"], charge(".06"))
    service.complete(chat())
    before = len(calls)
    monkeypatch.setenv("FARADAY_DATA_DIR", str(settings.data_dir))
    size = archive_budget.GIB + 1
    monkeypatch.setattr(archive_budget, "totals", lambda _: ({"pilot": size}, size - 1, 1, 1, 1))

    async def go():
        async with session(access) as client:
            first = await plan(
                client,
                limit_usd="5",
                storage_reserve_usd="0.2",
                archive_usd_per_gib_month="0.02",
                projects=[{"project": "pilot", "limit_usd": "0.3"}],
            )
            await read(client, APPLY, **approval(first))
            draft = await plan(client, desired_balance_usd="2.372500", reset_day=31)
            assert draft["proposed"]["available_usd"] == "2.372500"
            assert draft["proposed"]["limit_usd"] == "2.752501"
            assert draft["proposed"]["archive_reserve_usd"] == "0.020001"
            assert draft["proposed"]["reset_day"] == 31
            target = draft["balance_target"]
            assert target["committed_usd"] == "0.380001"
            assert target["desired_balance_usd"] == "2.372500"
            assert target["tighter_limits"] == [
                dict(
                    scope="project",
                    project="pilot",
                    available_usd="0.119999",
                    shortfall_usd="2.252501",
                    over_limit_usd="0.000000",
                    review_with="workspace_admin",
                )
            ]
            assert (await status(client))["revision"] == 1
            response = CliRunner().invoke(app, [*CMD, "2.3725", "--reset-day", "31"])
            assert response.exit_code == 0, response.output
            view = json.loads(response.output)
            assert view["proposed"] == draft["proposed"]
            assert view["balance_target"] == target
            assert view["workspace"] == "home"
            assert view["policy"]["expected_revision"] == 1
            assert view["policy"]["projects"][0]["limit_usd"] == "0.300000"
            assert "history" not in view
            assert (await status(client))["revision"] == 1
            approved = approval(draft)
            saved = (await read(client, APPLY, **approved))["workspace"]
            assert saved["available_usd"] == "2.372500"
            assert saved["reset_day"] == 31 and saved["projects"][0]["limit_usd"] == "0.300000"
            assert (await client.call(APPLY, approved)).is_error
            repeat = await plan(client, desired_balance_usd="2.372500")
            assert not repeat["apply_enabled"] and "preview_id" not in repeat
            assert not repeat["balance_target"]["change_required"]
            assert (await status(client))["revision"] == 2

    asyncio.run(go())
    assert len(calls) == before


def test_absent_profile_is_unknown_even_when_there_are_no_tighter_projects(
    access, settings, monkeypatch
):
    monkeypatch.setenv("FARADAY_DATA_DIR", str(settings.data_dir))

    async def go():
        async with session(access, read_only=True) as client:
            draft = await plan(client, desired_balance_usd="2")
            target = draft["balance_target"]
            assert not target["tighter_limits"]
            assert target["compute_check"]["status"] == "unavailable"
            assert target["compute_check"]["review_with"] == "operator"
            assert "unverified" in target["compute_check"]["message"]
            assert "unverified" in draft["effect"]
            result = CliRunner().invoke(app, [*CMD, "2"])
            assert result.exit_code == 0, result.output
            assert json.loads(result.output)["balance_target"] == target
            assert (await status(client))["revision"] == 0

    asyncio.run(go())


def test_read_only_estimate_on_first_cap_and_zero_balance(access):
    async def go():
        async with session(access, read_only=True) as client:
            review = await plan(client, desired_balance_usd="0", storage_reserve_usd="1.000001")
            assert review["proposed"]["limit_usd"] == "1.000001"
            assert review["proposed"]["status"] == "exhausted"
            assert review["balance_target"]["change_required"]
            assert not review["apply_enabled"] and "approval_digest" not in review
            assert (await status(client))["revision"] == 0

    asyncio.run(go())


def test_approval_uses_fixed_cap_if_usage_moves(access, setup):
    service, _, _ = setup

    async def go():
        async with session(access) as client:
            draft = await plan(client, desired_balance_usd="1.25")
            service.complete(chat())
            receipt = await read(client, APPLY, **approval(draft))
            assert receipt["workspace"]["limit_usd"] == "1.250000"
            assert receipt["workspace"]["available_usd"] == "1.150000"

    asyncio.run(go())


def test_target_validation_and_no_implicit_project_cuts(access):
    async def go():
        async with session(access) as client:
            first = await plan(
                client, limit_usd="10", projects=[dict(project="orders", limit_usd="5")]
            )
            await read(client, APPLY, **approval(first))
            for change in [
                {"limit_usd": "11", "desired_balance_usd": "12"},
                {"desired_balance_usd": "1"},
                {"desired_balance_usd": "1000000000", "storage_reserve_usd": "0.000001"},
                *(
                    {"desired_balance_usd": v}
                    for v in [0, 0.1, False, "", "1e4", "NaN", "-0.01", "0.0000001"]
                ),
            ]:
                assert (
                    await client.call(PREVIEW, dict(workspace_id="home", change=change))
                ).is_error
            draft = await plan(client, desired_balance_usd="0", remove_projects=["orders"])
            assert draft["proposed"]["limit_usd"] == "0.000000"
            assert draft["removed_project_limits"] == ["orders"]
            assert (await status(client))["revision"] == 1

    asyncio.run(go())


def test_cli_does_not_save_or_apply_unrelated_policy(settings, monkeypatch, tmp_path):
    monkeypatch.setenv("FARADAY_DATA_DIR", str(settings.data_dir))
    store = Store(settings)
    runner = CliRunner()
    path = tmp_path / "monthly.json"
    path.write_text(
        json.dumps(
            dict(
                expected_revision=0,
                limit_usd="4",
                reset_day=1,
                storage_reserve_usd="0",
                projects=[],
            )
        )
    )
    for args in [
        [*CMD, "1", "--set-from", str(path)],
        [*CMD, "1.0000011"],
        [*CMD, "-1"],
        [*CMD, "1", "--reset-day", "32"],
        [*CMD[:-1], "--set-from", str(path), "--reset-day", "2"],
    ]:
        assert runner.invoke(app, args).exit_code != 0
    assert workspace_budget.read(store)["revision"] == 0
    monkeypatch.setattr(workspace_budget, "utc_now", lambda: datetime(2028, 2, 28, tzinfo=UTC))
    check = runner.invoke(app, [*CMD, "1000000000", "--reset-day", "31"])
    assert check.exit_code == 0, check.output
    draft = json.loads(check.output)
    assert draft["proposed"]["next_reset"] == "2028-02-29"
    assert draft["proposed"]["limit_usd"] == "1000000000.000000"
    assert workspace_budget.read(store)["revision"] == 0
    path.write_text(json.dumps(draft["policy"]))
    assert runner.invoke(app, [*CMD[:-1], "--set-from", str(path)]).exit_code == 0
    assert runner.invoke(app, [*CMD[:-1], "--set-from", str(path)]).exit_code != 0
    assert workspace_budget.read(store)["revision"] == 1


def test_overage_and_profile_balance_are_independent(access, setup):
    service, _, _ = setup
    service.complete(chat())
    service.budgets.reconcile(service.requests()[0]["id"], charge(".06"))

    class Compute(Edge):
        async def handle_async_request(self, request):
            response = await super().handle_async_request(request)
            if request.url.path.endswith("/workspace-budget") and request.method == "GET":
                await response.aread()
                info = response.json()
                info["compute_profile"] = dict(
                    project="pilot",
                    name="gpu",
                    available_usd="0",
                    recorded_charges_usd="3.5",
                    held_usd="2.01",
                    limit_usd="5",
                    finished_held_usd="1.02",
                )
                return httpx.Response(200, json=info)
            return response

    async def go():
        async with session(access, transport=Compute) as client:
            target = await plan(
                client, desired_balance_usd="1", projects=[dict(project="pilot", limit_usd="0.01")]
            )
            workspace = target["proposed"]
            assert workspace["limit_usd"] == "1.060000"
            assert target["balance_target"]["compute_check"]["status"] == "below_target"
            project, profile = target["balance_target"]["tighter_limits"]
            assert project["scope"] == "project" and project["over_limit_usd"] == "0.050000"
            assert project["shortfall_usd"] == "1.050000"
            assert profile["scope"] == "compute_profile" and profile["review_with"] == "operator"
            assert profile["over_limit_usd"] == "0.510000"
            assert profile["shortfall_usd"] == "1.510000"

    asyncio.run(go())


def test_default_preview_is_one_snapshot_and_changed_period_must_match(access):
    calls = []

    class Changed(Edge):
        async def handle_async_request(self, request):
            if "/workspace-budget" in request.url.path:
                calls.append((request.method, request.url.path))
            response = await super().handle_async_request(request)
            if request.url.path.endswith("/workspace-budget/preview"):
                await response.aread()
                return httpx.Response(200, json=response.json() | {"revision": 1})
            return response

    async def go():
        async with session(access, transport=Changed) as client:
            await plan(client, desired_balance_usd="0.000001")
            assert calls == [("GET", "/v1/workspace-budget")]
            failed = await client.call(
                PREVIEW,
                dict(workspace_id="home", change=dict(desired_balance_usd="1", reset_day=15)),
            )
            assert failed.is_error and "budget changed" in failed.content[0].text
            assert all(method == "GET" for method, _ in calls)

    asyncio.run(go())


def test_target_refuses_unmeasurable_archives(access, monkeypatch):
    from faraday_compute.store import Conflict

    def broken(db):
        raise Conflict("unavailable")

    monkeypatch.setattr(archive_budget, "totals", broken)

    async def go():
        async with session(access) as client:
            failed = await client.call(
                PREVIEW,
                dict(
                    workspace_id="home",
                    change=dict(desired_balance_usd="1", archive_usd_per_gib_month="0.02"),
                ),
            )
            assert failed.is_error and "archive accounting" in failed.content[0].text
            assert (await status(client))["revision"] == 0

    asyncio.run(go())
