"""Directory isolation, approvals and role changes against the Studio API."""

import asyncio
import sys

import httpx
from mcp import Client, StdioServerParameters
from test_access import access as _access
from test_workspace_mcp import REVIEW, operator

from faraday_compute.api import create_app
from faraday_compute.mcp.account import Account

access = _access
OWNER = "operator@example.com"
GUEST = "guest@example.com"


class Edge(httpx.ASGITransport):
    """Test proxy. The MCP server must never send a verified-identity header."""

    async def handle_async_request(self, request):
        assert request.url.host == "studio.example.com"
        assert "Authorization" not in request.headers
        assert "Cf-Access-Jwt-Assertion" not in request.headers
        assert request.headers["origin"] == "https://studio.example.com"
        assert request.headers["x-faraday-csrf"] == "1"
        request.headers["Cf-Access-Jwt-Assertion"] = request.headers.pop("Cf-Access-Token")
        return await super().handle_async_request(request)


async def read(client, name, /, **kwargs):
    reply = await client.call(name, kwargs)
    assert not reply.is_error, reply.content[0].text
    return reply.structured_content


async def preview(client, space, **change):
    p = await read(client, "preview_workspace_change", workspace_id=space, change=change)
    return dict(
        workspace_id=space,
        approved=True,
        preview_id=p["preview_id"],
        approval_digest=p["approval_digest"],
    )


async def apply(client, space, **kw):
    args = await preview(client, space, **kw)
    return (await read(client, "apply_workspace_change", **args))["id"]


def test_directory_and_roles(access):
    settings, sign, *_ = access
    app = create_app(settings)

    def connect(email):
        return Account(
            settings.studio_origin,
            sign(email=email),
            email=email,
            transport=Edge(app=app),
            admin=True,
            read_only=False,
        )

    async def exercise():
        owner, guest = connect(OWNER), connect(GUEST)
        try:
            directory = await read(owner, "list_workspaces")
            assert directory["workspaces"][0]["role"] == "admin"
            assert directory["identity"] == "company"
            new = await preview(owner, "home", action="create", name="Second space")
            for bad in (
                {"approved": False},
                {"approval_digest": "1" * 64},
                {"workspace_id": "ws-" + "1" * 16},
            ):
                assert (await owner.call("apply_workspace_change", new | bad)).is_error
            space = (await read(owner, "apply_workspace_change", **new))["id"]
            assert (await owner.call("apply_workspace_change", new)).is_error
            assert (await owner.call("capabilities", {})).is_error
            assert (await owner.call("capabilities", dict(workspace_id="../home"))).is_error
            home, other = await asyncio.gather(
                *(read(owner, "capabilities", workspace_id=w) for w in ("home", space))
            )
            assert [home["workspace_id"], other["workspace_id"]] == ["home", space]
            plan = await read(owner, "next_step", workspace_id=space, goal="sample")
            (suggestion,) = plan["calls"]
            assert suggestion["arguments"]["workspace_id"] == space
            preview_result = await read(owner, suggestion["tool"], **suggestion["arguments"])
            assert preview_result["workspace_id"] == space
            saved = await read(
                owner,
                "save_data",
                **REVIEW,
                workspace_id=space,
                preview_id=preview_result["preview_id"],
                expected_preview_sha256=preview_result["preview_sha256"],
                prepare_training=True,
            )
            assert saved["next_step"]["workspace_id"] == space
            assert saved["next_step"]["compute_target"] == saved["compute_target"]
            history = await read(
                owner,
                "list_runs",
                workspace_id=space,
                kind="benchmark",
                dataset_id=saved["dataset"]["id"],
                include_checkpoints=True,
            )
            assert history["training_scores"]["items"] == []
            lookup = history["checkpoint_lookup"]
            assert lookup["arguments"]["workspace_id"] == space
            models = await read(owner, lookup["tool"], **lookup["arguments"])
            assert models["workspace_id"] == space and not models["items"]
            assert saved["next_step"]["dataset_id"] == saved["dataset"]["id"]
            assert owner.clients[space].tenant == space
            assert owner.home.tenant == settings.tenant
            invite = await apply(owner, space, action="invite", email=GUEST, role="viewer")
            assert (await read(guest, "list_workspaces"))["workspaces"][0]["invitation"] == invite
            assert (await guest.call("capabilities", dict(workspace_id=space))).is_error
            assert await apply(guest, space, action="accept") == space
            capabilities = await read(guest, "capabilities", workspace_id=space)
            assert not capabilities["requires_approval"]
            for check in (
                {"verify_step": {"step": 1, "review_sha256": "a" * 64}},
                {"preview_step_cleanup": {"saved_before": "2027-01-01"}},
            ):
                denied = await guest.call(
                    "training_status", dict(workspace_id=space, run_id="b" * 32, **check)
                )
                assert denied.is_error and "include_steps" in denied.content[0].text
            for name in ("list_prompt_reviews", "compare_saved_reviews"):
                assert name not in capabilities["workflows"]["evaluate"]
                assert (await guest.call(name, dict(workspace_id=space))).is_error
            assert (await guest.call("list_workspace_members", dict(workspace_id=space))).is_error
            assert (await guest.call("save_data", dict(workspace_id=space))).is_error
            members = (await read(owner, "list_workspace_members", workspace_id=space))["items"]
            assert {m["email"] for m in members} == {GUEST, OWNER}
            stale = await preview(owner, space, action="remove", member_id=invite)
            assert (
                await apply(owner, space, action="set_role", member_id=invite, role="operator")
                == invite
            )
            assert (await owner.call("apply_workspace_change", stale)).is_error
            capabilities = await read(guest, "capabilities", workspace_id=space)
            assert capabilities["requires_approval"]
            assert "compare_saved_reviews" in capabilities["workflows"]["evaluate"]
            assert (await read(guest, "list_prompt_reviews", workspace_id=space))["items"] == []
            assert await apply(owner, space, action="remove", member_id=invite) == invite
            assert (await guest.call("capabilities", dict(workspace_id=space))).is_error
        finally:
            await owner.close()
            await guest.close()

    asyncio.run(exercise())


def test_account_pins_sign_in_and_blocks_mutations(access):
    settings, sign, *_ = access
    app = create_app(settings)

    async def exercise():
        token = sign(email=OWNER)
        wrong = Account(settings.studio_origin, token, email=GUEST, transport=Edge(app=app))
        owner = Account(
            settings.studio_origin,
            token,
            email=OWNER,
            transport=Edge(app=app),
            read_only=True,
            admin=True,
            max_hold="2",
        )
        installation = Account(
            "http://localhost",
            settings.token,
            transport=httpx.ASGITransport(app=app),
            read_only=True,
        )
        try:
            assert (await wrong.call("list_workspaces", {})).is_error
            info = await read(owner, "list_workspaces")
            assert info["max_hold_usd"] is None and not info["directory_changes_enabled"]
            for client in (owner, installation):
                assert "start_training" not in client.allowed
                assert (await client.call("start_training", {"workspace_id": "home"})).is_error
                assert (await read(client, "capabilities", workspace_id="home"))[
                    "starts_enabled"
                ] is False
                args = await preview(client, "home", action="create", name="Preview only")
                assert (await client.call("apply_workspace_change", args)).is_error
                assert len((await read(client, "list_workspaces"))["workspaces"]) == 1
                msg = await client.call(
                    "preview_workspace_change",
                    dict(workspace_id="home", change=dict(action="create", name=token)),
                )
                assert msg.is_error and token not in str(msg)
            assert (await read(installation, "list_workspaces"))["identity"] == "installation"
        finally:
            for client in (wrong, owner, installation):
                await client.close()

    asyncio.run(exercise())


def test_account_stdio_discovery_and_safe_defaults(settings):
    async def exercise():
        async with Client(
            StdioServerParameters(
                command=sys.executable,
                args=["-m", "faraday_compute.mcp.account"],
                env={
                    "FARADAY_URL": str(api.base_url),
                    "FARADAY_API_TOKEN": settings.token,
                    "FARADAY_MCP_AUTH": "operator",
                },
            )
        ) as client:
            tools = {t.name: t for t in (await client.list_tools()).tools}
            assert {
                "list_workspaces",
                "list_workspace_members",
                "preview_workspace_change",
                "training_status",
                "quote_training",
            } <= tools.keys()
            assert "start_training" not in tools and "apply_workspace_change" not in tools
            assert "workspace_id" in tools["training_status"].input_schema["required"]
            assert (await client.call_tool("list_workspaces", {})).structured_content["read_only"]
            assert (await client.call_tool("capabilities", {})).is_error
            result = await client.call_tool("capabilities", dict(workspace_id="home"))
            assert result.structured_content["workspace_id"] == "home"
            assert "start_training" not in str(result.structured_content)

    with operator(settings) as api:
        asyncio.run(exercise())


def test_training_receipt_and_conflict_are_safe():
    from uuid import uuid4

    from faraday_compute.mcp.server import call

    async def exercise():
        def reply(request):
            if request.url.path.endswith("/session"):
                data = dict(role="operator", method="operator_token", tenant="test")
            elif request.url.path.endswith("/catalog"):
                data = dict(
                    available=True,
                    execution="aws-sagemaker",
                    models=[],
                    compute_allowance={"available_usd": "0.410000"},
                )
            elif request.url.path.endswith("/prepare"):
                return httpx.Response(409, json={"detail": "sensitive operator details"})
            else:
                data = {"id": str(uuid4())}
            return httpx.Response(200, json=data)

        account = Account("http://localhost", "x" * 40, transport=httpx.MockTransport(reply))
        try:
            result = await call(account.home, "training_status", dict(run_id=str(uuid4())))
            assert result.is_error and "Unexpected training run" in result.content[0].text
            quote = await call(
                account.home, "quote_training", dict(name="demo", method="sft", dataset="a" * 64)
            )
            assert quote.is_error and "0.410000" in quote.content[0].text
            assert "sensitive" not in quote.content[0].text
            assert not account.home.pending
        finally:
            await account.close()

    asyncio.run(exercise())
