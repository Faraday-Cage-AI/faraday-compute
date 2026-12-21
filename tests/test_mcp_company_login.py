"""Company login recovery over the same process, without credential or write fallback."""

import asyncio
import subprocess
import sys

import httpx
from mcp import Client, StdioServerParameters
from test_access import access as _access
from test_mcp_account import GUEST, OWNER, Edge, read

from faraday_compute.api import create_app
from faraday_compute.mcp import account
from faraday_compute.mcp.account import CompanyConnection

access = _access


def test_company_discovery_without_cli_credentials(tmp_path):
    async def exercise():
        async with Client(
            StdioServerParameters(
                command=sys.executable,
                args=["-m", "faraday_compute.mcp.account"],
                env={
                    "FARADAY_URL": "https://studio.example.com",
                    "FARADAY_MCP_EMAIL": OWNER,
                    "FARADAY_MCP_AUTH": "cloudflare",
                    "FARADAY_MCP_MEDIA_DIR": str(tmp_path),
                    "FARADAY_API_TOKEN_FILE": "/unreadable",
                    "FARADAY_CLOUDFLARED": str(tmp_path / "missing-canary"),
                },
            )
        ) as c:
            names = {t.name for t in (await c.list_tools()).tools}
            assert {"list_workspaces", "quote_training", "preview_synthetic"} <= names
            assert {
                "save_data",
                "start_training",
                "preview_media",
                "apply_workspace_change",
            }.isdisjoint(names)
            for _ in range(2):
                result = await c.call_tool("list_workspaces", {})
                assert result.is_error
                assert "No Studio request" in result.content[0].text
                assert "canary" not in str(result)
            assert (await c.call_tool("workspace", {"workspace_id": "home"})).is_error

    asyncio.run(exercise())


def test_refresh_pins_identity_and_expires_approvals(access, monkeypatch):
    settings, sign, *_ = access
    app = create_app(settings)
    real = account.Account
    issued = []
    current = [None]

    def load(cmd, **kw):
        assert cmd == ["cloudflared", "access", "token", "--app", settings.studio_origin]
        assert kw["stdin"] == subprocess.DEVNULL
        if not current[0]:
            raise subprocess.CalledProcessError(1, cmd, stderr=b"canary")
        return subprocess.CompletedProcess(cmd, 0, stdout=current[0].encode() + b"\n")

    def connect(*args, **kwargs):
        issued.append(real(*args, transport=Edge(app=app), **kwargs))
        return issued[-1]

    monkeypatch.setattr(account, "Account", connect)
    monkeypatch.setattr(account.subprocess, "run", load)

    async def exercise():
        host = CompanyConnection(
            settings.studio_origin, OWNER, "cloudflared", max_hold="1", read_only=False, admin=True
        )
        try:
            result = await host.call("list_workspaces", {})
            assert result.is_error and "canary" not in str(result) and not issued
            current[0] = sign(email=OWNER)
            info = await read(host, "list_workspaces")
            assert info["identity"] == "company" and info["max_hold_usd"] == "1"
            await read(host, "list_workspaces")
            assert len(issued) == 1
            preview = await read(
                host, "preview_synthetic", workspace_id="home", task="order_release", count=48
            )
            suggestion = preview["split_preview"]["suggestion"]
            assert suggestion["arguments"]["workspace_id"] == "home"
            assert suggestion["arguments"]["compute_target"] == "default"
            grouped = await read(host, suggestion["tool"], **suggestion["arguments"])
            assert grouped["groups"] == 120
            current[0] = sign(email=GUEST)
            wrong = await host.call("list_workspaces", {})
            assert wrong.is_error and current[0] not in str(wrong)
            assert len(issued) == 2 and issued[0].home.http.is_closed
            assert (await host.call("workspace", {"workspace_id": "home"})).is_error
            current[0] = sign(email=OWNER)
            await read(host, "list_workspaces")
            assert (
                await host.call(
                    "review_data", dict(workspace_id="home", preview_id=preview["preview_id"])
                )
            ).is_error
        finally:
            await host.close()

    asyncio.run(exercise())


def test_company_redirect_is_never_followed_or_replayed(monkeypatch):
    requests = []

    def redirect(req):
        requests.append(req)
        return httpx.Response(302, headers={"Location": "https://other.invalid/canary"})

    async def exercise():
        owner = account.Account(
            "https://studio.example.com",
            "a" * 42,
            email=OWNER,
            read_only=False,
            transport=httpx.MockTransport(redirect),
        )
        try:
            answer = await owner.call("save_data", {"workspace_id": "home"})
            assert answer.is_error and "CLI session" in str(answer)
            assert "canary" not in str(answer)
            assert [r.url.path for r in requests] == ["/v1/workspaces"]
        finally:
            await owner.close()

    asyncio.run(exercise())
