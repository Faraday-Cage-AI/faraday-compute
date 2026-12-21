"""Prove budget previews, scoped approvals and recovery against the live API handlers."""

import asyncio
import sys
from contextlib import asynccontextmanager

import httpx
import pytest
from mcp import Client, StdioServerParameters
from test_access import access as access
from test_inference_budget import charge, chat
from test_inference_budget import setup as setup
from test_mcp_account import GUEST, OWNER, Edge, apply, read
from test_workspace_mcp import operator

from faraday_compute import archive_budget, workspace_budget
from faraday_compute.api import create_app
from faraday_compute.inference_models import InferenceError
from faraday_compute.mcp.account import Account
from faraday_compute.workspaces import WorkspaceDirectory

PREVIEW = "preview_workspace_budget"
APPLY = "apply_workspace_budget"


@asynccontextmanager
async def session(
    access, *, admin=False, budgets=True, read_only=False, email=OWNER, transport=Edge, app=None
):
    settings, sign, *_ = access
    client = Account(
        settings.studio_origin,
        sign(email=email),
        email=email,
        transport=transport(app=app or create_app(settings)),
        admin=admin,
        budgets=budgets,
        read_only=read_only,
    )
    try:
        yield client
    finally:
        await client.close()


async def plan(client, space="home", **change):
    return await read(client, PREVIEW, workspace_id=space, change=change)


def approval(review):
    return {k: review[k] for k in ("workspace_id", "preview_id", "approval_digest")} | {
        "approved": True
    }


async def status(client, space="home"):
    return (await read(client, "list_budgets", workspace_id=space))["workspace"]


def test_admin_controls_match_server_and_preserve_unmentioned_limits(access):
    async def go():
        async with session(access, admin=True) as c:
            space = await apply(c, "home", action="create", name="Warehouse")
            assert (await read(c, "list_workspaces"))["budget_changes_enabled"]
            capabilities = await read(c, "capabilities", workspace_id=space)
            assert APPLY in capabilities["requires_approval"]
            assert PREVIEW in capabilities["workflows"]["budgets"]
            review = await plan(
                c,
                space,
                limit_usd="20",
                reset_day=31,
                storage_reserve_usd="2",
                archive_usd_per_gib_month="0.25",
                projects=[{"project": "sales", "limit_usd": "6.000001"}],
            )
            assert review["current"]["revision"] == 0
            assert review["proposed"]["available_usd"] == "18.000000"
            assert review["proposed"]["projects"][0]["available_usd"] == "6.000001"
            assert review["expires_in_seconds"] == 300 and review["apply_enabled"]
            assert OWNER not in str(review)
            assert (await status(c, space))["revision"] == 0
            args = approval(review)
            for wrong in (
                dict(workspace_id="home"),
                dict(approval_digest="b" * 64),
                dict(approved=False),
                dict(approved=1),
                dict(limit_usd="200"),
            ):
                assert (await c.call(APPLY, args | wrong)).is_error
            submitted = await read(c, APPLY, **args)
            assert submitted["workspace"]["available_usd"] == "18.000000"
            assert OWNER not in str(submitted)
            assert (await c.call(APPLY, args)).is_error
            assert (await status(c))["revision"] == 0
            patch = await plan(c, space, projects=[dict(project="pilot", limit_usd="2")])
            assert patch["proposed"]["reset_day"] == 31
            assert patch["proposed"]["archive_usd_per_gib_month"] == "0.25"
            assert patch["proposed"]["storage_reserve_usd"] == "2.000000"
            assert [p["project"] for p in patch["proposed"]["projects"]] == ["sales", "pilot"]
            saved = (await read(c, APPLY, **approval(patch)))["workspace"]
            assert saved["projects"][0]["limit_usd"] == "6.000001"
            change = await plan(c, space, remove_projects=["sales"], disable_archive_reserve=True)
            assert change["removed_project_limits"] == ["sales"]
            await read(c, APPLY, **approval(change))
            final = await status(c, space)
            assert [p["project"] for p in final["projects"]] == ["pilot"]
            assert final["archive_usd_per_gib_month"] is None
            assert final["revision"] == 3

    asyncio.run(go())


def test_preview_requires_admin_and_save_has_independent_opt_in(access):
    async def go():
        app = create_app(access[0])
        async with (
            session(access, app=app, admin=True, budgets=False) as owner,
            session(access, app=app, email=GUEST) as guest,
            session(access, app=app, read_only=True) as reader,
        ):
            for c in (owner, reader):
                assert not (await read(c, "list_workspaces"))["budget_changes_enabled"]
                review = await plan(c, limit_usd="0")
                assert not review["apply_enabled"] and "preview_id" not in review
                assert review["proposed"]["status"] == "exhausted"
            space = await apply(owner, "home", action="create", name="Project")
            member = await apply(owner, space, action="invite", email=GUEST, role="operator")
            data = dict(workspace_id=space, change=dict(limit_usd="10"))
            assert (await guest.call(PREVIEW, data)).is_error
            async with session(access, app=app, email=GUEST, admin=True) as login:
                await apply(login, space, action="accept")
            assert (await guest.call(PREVIEW, data)).is_error
            await apply(owner, space, action="set_role", member_id=member, role="admin")
            args = approval(await plan(guest, space, limit_usd="20"))
            assert (await owner.call(APPLY, args)).is_error
            assert (await reader.call(APPLY, args)).is_error
            await apply(owner, space, action="set_role", member_id=member, role="viewer")
            assert (await guest.call(APPLY, args)).is_error
            assert (await status(owner, space))["revision"] == 0

    asyncio.run(go())


def test_two_saves_and_lost_reply_never_retry(access):
    class Lost(Edge):
        submissions = 0

        async def handle_async_request(self, request):
            res = await super().handle_async_request(request)
            if request.method == "POST" and request.url.path.endswith("/workspace-budget"):
                type(self).submissions += 1
                assert res.status_code == 200
                raise httpx.ReadTimeout("response interrupted")
            return res

    async def go():
        app = create_app(access[0])
        async with session(access, app=app, transport=Lost) as c, session(access, app=app) as other:
            args = approval(await plan(c, limit_usd="25"))
            stale = approval(await plan(other, limit_usd="50"))
            results = await asyncio.gather(c.call(APPLY, args), c.call(APPLY, args))
            assert all(r.is_error for r in results)
            assert any("unconfirmed" in r.content[0].text for r in results)
            assert (await c.call(APPLY, args)).is_error
            assert Lost.submissions == 1
            assert (await other.call(APPLY, stale)).is_error
            saved = await status(other)
            assert saved["revision"] == 1 and saved["limit_usd"] == "25.000000"

    asyncio.run(go())


def test_commit_rechecks_company_admin_after_request_auth(access, monkeypatch):
    async def go():
        app = create_app(access[0])
        directory = WorkspaceDirectory(access[0])
        async with (
            session(access, app=app, admin=True) as owner,
            session(access, app=app, email=GUEST, admin=True) as guest,
        ):
            space = await apply(owner, "home", action="create", name="Factory")
            member = await apply(owner, space, action="invite", email=GUEST, role="admin")
            await apply(guest, space, action="accept")
            args = approval(await plan(guest, space, limit_usd="6"))
            original = workspace_budget.save
            changes = []

            def demote(*args, **kwargs):
                directory.change(space, OWNER, member, "viewer")
                changes.append(member)
                return original(*args, **kwargs)

            monkeypatch.setattr(workspace_budget, "save", demote)
            assert (await guest.call(APPLY, args)).is_error
            assert changes == [member]
            assert (await status(owner, space))["revision"] == 0

    asyncio.run(go())


def test_approved_project_cap_blocks_before_inference_dispatch(access, setup):
    service, calls, _ = setup
    service.complete(chat())
    service.budgets.reconcile(service.requests()[0]["id"], charge(".06"))
    service.complete(chat())

    async def go():
        async with session(access) as c:
            review = await plan(
                c,
                limit_usd="1",
                storage_reserve_usd="0.2",
                projects=[{"project": "pilot", "limit_usd": "0.16"}],
            )
            proposed = review["proposed"]
            assert proposed["held_usd"] == "0.100000" and proposed["recorded_usd"] == "0.060000"
            assert proposed["available_usd"] == "0.640000"
            assert proposed["projects"][0]["available_usd"] == "0.000000"
            saved = (await read(c, APPLY, **approval(review)))["workspace"]
            assert saved["available_usd"] == proposed["available_usd"]
            assert saved["projects"][0]["status"] == "exhausted"
            lower = await plan(c, projects=[dict(project="pilot", limit_usd="0.01")])
            assert lower["proposed"]["projects"][0]["over_limit_usd"] == "0.150000"

    asyncio.run(go())
    with pytest.raises(InferenceError):
        service.complete(chat())
    assert len(calls) == 2


def test_stdio_budget_opt_in_and_persistent_readback(settings):
    async def go():
        config = StdioServerParameters(
            command=sys.executable,
            args=["-m", "faraday_compute.mcp.account"],
            env={
                "FARADAY_URL": str(api.base_url),
                "FARADAY_API_TOKEN": settings.token,
                "FARADAY_MCP_AUTH": "operator",
                "FARADAY_MCP_ALLOW_BUDGETS": "1",
                "FARADAY_MCP_READ_ONLY": "0",
            },
        )
        async with Client(config) as client:
            tools = {t.name: t for t in (await client.list_tools()).tools}
            assert {PREVIEW, APPLY} <= tools.keys()
            assert "apply_workspace_change" not in tools
            info = (await client.call_tool("list_workspaces", {})).structured_content
            assert info["max_hold_usd"] is None and info["budget_changes_enabled"]
            review = (
                await client.call_tool(
                    PREVIEW, dict(workspace_id="home", change=dict(limit_usd="12"))
                )
            ).structured_content
            saved = await client.call_tool(APPLY, approval(review))
            assert saved.structured_content["workspace"]["revision"] == 1
        config.env["FARADAY_MCP_READ_ONLY"] = "1"
        async with Client(config) as reader:
            tools = {t.name for t in (await reader.list_tools()).tools}
            assert PREVIEW in tools and APPLY not in tools
            result = await reader.call_tool("list_budgets", dict(workspace_id="home"))
            assert result.structured_content["workspace"]["limit_usd"] == "12.000000"

    with operator(settings) as api:
        asyncio.run(go())


def test_archive_rounding_and_invalid_edits_are_safe(access, monkeypatch):
    size = archive_budget.GIB + 1
    monkeypatch.setattr(archive_budget, "totals", lambda _: ({"pilot": size}, size - 1, 1, 1, 1))

    async def go():
        async with session(access) as c:
            project = dict(project="pilot", limit_usd="1")
            for edit in [
                {"reset_day": 1},
                {"limit_usd": 1},
                {"limit_usd": "-2"},
                {"limit_usd": "1e5"},
                {"limit_usd": "1.0000001"},
                {"limit_usd": "1", "reset_day": True},
                {"limit_usd": "1", "reset_day": 32},
                {
                    "limit_usd": "1",
                    "disable_archive_reserve": True,
                    "archive_usd_per_gib_month": "0.1",
                },
                {"limit_usd": "1", "projects": [project, project]},
                {"limit_usd": "1", "projects": [project], "remove_projects": ["pilot"]},
                {"limit_usd": "1", "remove_projects": ["unknown"]},
                {"limit_usd": "0", "projects": [project]},
                {"limit_usd": "1", "storage_reserve_usd": "2"},
            ]:
                assert (await c.call(PREVIEW, dict(workspace_id="home", change=edit))).is_error
            assert (await status(c))["revision"] == 0
            review = await plan(
                c, limit_usd="5", projects=[project], archive_usd_per_gib_month="0.02"
            )
            saved = (await read(c, APPLY, **approval(review)))["workspace"]
            for row in (review["proposed"], saved):
                assert row["archive_reserve_usd"] == "0.020001"
                assert row["available_usd"] == "4.979999"
                assert row["projects"][0]["available_usd"] == "0.979999"
            assert (
                await c.call(PREVIEW, dict(workspace_id="home", change={"limit_usd": "5"}))
            ).is_error
            update = await plan(c, limit_usd="12", archive_usd_per_gib_month=None, projects=[])
            assert update["proposed"]["projects"] == review["proposed"]["projects"]
            c.home.pending.clear()
            assert (await c.call(APPLY, approval(update))).is_error
            assert (await status(c))["revision"] == 1

    asyncio.run(go())


def test_missing_operator_route_does_not_imply_unlimited_funds(access):
    class Legacy(Edge):
        async def handle_async_request(self, request):
            if request.url.path.endswith("/workspace-budget"):
                return httpx.Response(404, text="private-canary")
            return await super().handle_async_request(request)

    async def go():
        async with session(access, transport=Legacy) as c:
            for name, data in [("list_budgets", {}), (PREVIEW, {"change": dict(limit_usd="1")})]:
                result = await c.call(name, dict(workspace_id="home", **data))
                assert result.is_error and "operator version" in result.content[0].text
                assert "private-canary" not in str(result)

    asyncio.run(go())
