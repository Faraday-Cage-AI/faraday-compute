"""Exercise a public PKCE login, restricted callback, session rotation and Studio reads."""

import asyncio
import json
import threading
from http.client import HTTPConnection
from urllib.parse import parse_qs, urlsplit

import httpx
import pytest
from test_access import access as _access
from test_mcp_account import OWNER, preview, read

from faraday_compute.api import create_app
from faraday_compute.mcp import account
from faraday_compute.mcp import company_oauth as login

access = _access
ORIGIN = "https://studio.example.com"
TEAM = "example"
ISSUER = "https://example.cloudflareaccess.com"
ACCESS = "oauth:" + "x" * 48
UPDATED = "oauth:" + "y" * 48
REFRESH = "secret-refresh-canary"
HOST = urlsplit(login.CALLBACK).netloc


@pytest.fixture
def session(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path.resolve()))
    monkeypatch.setenv("FARADAY_MCP_AUTH", "cloudflare-oauth")
    monkeypatch.setenv("FARADAY_ACCESS_TEAM", TEAM)
    monkeypatch.setenv("FARADAY_MCP_EMAIL", OWNER)
    monkeypatch.setenv("FARADAY_URL", ORIGIN)
    monkeypatch.setenv("FARADAY_API_TOKEN_FILE", "/not-used")
    return login.StudioOAuth(ORIGIN, TEAM, OWNER)


def test_callback_is_specific_to_one_browser_sign_in():
    path = "/callback?state=right&code=one"
    assert login._callback(path, HOST, "right", ISSUER) == "one"
    for url, host in [
        (path, "example.com"),
        ("/other" + path, HOST),
        (path + "&code=two", HOST),
        (path + "&iss=https://other.example.com", HOST),
        (path.replace("right", "wrong"), HOST),
        ("https://other.example.com" + path, HOST),
    ]:
        with pytest.raises(ValueError):
            login._callback(url, host, "right", ISSUER)
    assert login._callback("/callback?state=right&error=denied", HOST, "right", ISSUER) is None
    with pytest.raises(ValueError):
        login._callback(path, HOST, "right", ISSUER, require_issuer=True)


def test_browser_callback_only_accepts_the_expected_local_visit(monkeypatch, capsys):
    server = login.HTTPServer
    port = []
    workers = []
    visits = []

    def listen(address, handler):
        assert address == ("127.0.0.1", 49363)
        listener = server(("127.0.0.1", 0), handler)
        port.append(listener.server_port)
        return listener

    def visit():
        for state in ("unrelated", "expected"):
            conn = HTTPConnection("127.0.0.1", port[0], timeout=3)
            try:
                conn.request(
                    "GET", f"/callback?state={state}&code=browser-code", headers={"Host": HOST}
                )
                reply = conn.getresponse()
                visits.append((reply.status, reply.getheader("Cache-Control")))
                assert b"browser-code" not in reply.read()
            finally:
                conn.close()

    def browser(url):
        assert url == ISSUER + "/authorize"
        workers.append(threading.Thread(target=visit))
        workers[0].start()
        return True

    monkeypatch.setattr(login, "HTTPServer", listen)
    monkeypatch.setattr(login.webbrowser, "open", browser)
    assert login._authorize(ISSUER + "/authorize", "expected", ISSUER) == "browser-code"
    workers[0].join(4)
    assert visits == [(400, None), (200, "no-store")]
    assert "browser-code" not in str(capsys.readouterr())


def metadata(**updates):
    body = dict(
        issuer=ISSUER,
        authorization_endpoint=ISSUER + "/authorize",
        registration_endpoint=ISSUER + "/register",
        revocation_endpoint=ISSUER + "/revoke",
        token_endpoint=ISSUER + "/token",
        code_challenge_methods_supported=["S256"],
        token_endpoint_auth_methods_supported=["none"],
    )
    return httpx.Response(200, json={**body, **updates})


def http_stub(monkeypatch, handler):
    client = httpx.Client

    def create(**kwargs):
        assert not kwargs["trust_env"] and not kwargs["follow_redirects"]
        return client(**kwargs, transport=httpx.MockTransport(handler))

    monkeypatch.setattr(login.httpx, "Client", create)


@pytest.mark.parametrize("revoke_status", [200, 503])
def test_public_client_login_refresh_and_identity_pin(session, monkeypatch, capsys, revoke_status):
    calls = []
    authorized = [OWNER]

    def exchange(r):
        calls.append(str(r.url))
        if r.url.path == "/.well-known/oauth-protected-resource":
            assert r.url.host == "studio.example.com" and "authorization" not in r.headers
            return httpx.Response(200, json={"resource": ORIGIN, "authorization_servers": [ISSUER]})
        if r.url.path == "/v1/workspaces":
            assert r.url.host == "studio.example.com"
            assert r.headers["Authorization"] == "Bearer " + ACCESS
            assert "cf-access-token" not in r.headers
            return httpx.Response(200, json=dict(email=authorized[0], company_sign_in=True))
        assert r.url.host == "example.cloudflareaccess.com"
        assert "authorization" not in r.headers
        if r.url.path == "/.well-known/oauth-authorization-server":
            return metadata()
        if r.url.path == "/register":
            client = json.loads(r.content)
            assert client["token_endpoint_auth_method"] == "none"
            assert client["redirect_uris"] == [login.CALLBACK]
            return httpx.Response(201, json=dict(client, client_id="studio-public"))
        if r.url.path == "/revoke":
            assert parse_qs(r.content.decode()) == dict(
                client_id=["studio-public"], token=[REFRESH], token_type_hint=["refresh_token"]
            )
            return httpx.Response(revoke_status, text=REFRESH)
        assert r.url.path == "/token"
        data = parse_qs(r.content.decode())
        assert data["resource"] == [ORIGIN] and data["client_id"] == ["studio-public"]
        if data["grant_type"] == ["authorization_code"]:
            assert data["code"] == ["test-code"] and len(data["code_verifier"][0]) >= 43
            assert data["redirect_uri"] == [login.CALLBACK]
            response = dict(access_token=ACCESS, refresh_token=REFRESH)
        else:
            assert data["grant_type"] == ["refresh_token"] and data["refresh_token"] == [REFRESH]
            response = dict(access_token=UPDATED, refresh_token=REFRESH + "-rotated")
        return httpx.Response(200, json=dict(response, token_type="Bearer", expires_in=900))

    def authorize(url, state, issuer, *, require_issuer):
        assert not require_issuer
        query = parse_qs(urlsplit(url).query)
        assert issuer == ISSUER and url.startswith(ISSUER + "/authorize?")
        assert query["state"] == [state] and query["resource"] == [ORIGIN]
        assert query["redirect_uri"] == [login.CALLBACK]
        assert query["code_challenge_method"] == ["S256"] and "code_verifier" not in query
        return "test-code"

    monkeypatch.setattr(login, "_authorize", authorize)
    http_stub(monkeypatch, exchange)
    login.main()
    assert (session.path.stat().st_mode & 0o777) == 0o600
    assert not session.path.parent.stat().st_mode & 0o077
    assert session.token() == ACCESS and len(calls) == 5
    session._store({**session._read(), "expires": 0})
    assert session.token() == UPDATED
    assert session._read()["refresh"] == REFRESH + "-rotated"
    assert session.token() == UPDATED and len(calls) == 7
    authorized[0] = "wrong@example.com"
    with pytest.raises(SystemExit, match="identity"):
        login.main()
    assert calls[-1] == ISSUER + "/revoke" and calls.count(ISSUER + "/revoke") == 1
    assert session.token() == UPDATED
    out = str(capsys.readouterr())
    assert ("Could not verify grant revocation" in out) == (revoke_status != 200)
    assert all(value not in out for value in (ACCESS, REFRESH, UPDATED, "test-code"))


@pytest.mark.parametrize(
    "status,resource,servers",
    [
        (302, ORIGIN, [ISSUER]),
        (404, ORIGIN, [ISSUER]),
        (200, "https://wrong.example.com", [ISSUER]),
        (200, ORIGIN, ["https://other.cloudflareaccess.com"]),
        (200, ORIGIN, [ISSUER, "https://other.cloudflareaccess.com"]),
    ],
)
def test_app_discovery_rejects_unsupported_targets_before_registration(
    session, monkeypatch, status, resource, servers
):
    def exchange(r):
        assert r.method == "GET" and "authorization" not in r.headers
        if r.url.path == "/.well-known/oauth-authorization-server":
            return metadata()
        assert str(r.url) == ORIGIN + "/.well-known/oauth-protected-resource"
        return httpx.Response(status, json={"resource": resource, "authorization_servers": servers})

    http_stub(monkeypatch, exchange)
    with pytest.raises(SystemExit, match="Studio"):
        session.login()
    assert not session.path.exists()


@pytest.mark.parametrize(
    "challenge,reason",
    [
        (
            'Bearer resource_metadata="https://studio.example.com/.well-known/oauth-protected-resource"',
            "Cloudflare rejected",
        ),
        ("Bearer", "Studio rejected"),
    ],
)
def test_rejection_identifies_layer_without_echoing_credentials(session, challenge, reason):
    def exchange(r):
        assert r.url.path == "/v1/workspaces"
        return httpx.Response(401, headers={"www-authenticate": challenge}, text=ACCESS)

    with httpx.Client(transport=httpx.MockTransport(exchange)) as http:
        with pytest.raises(SystemExit, match=reason) as error:
            session._check_identity(http, {"access": ACCESS})
    assert ACCESS not in str(error.value) and not session.path.exists()


@pytest.mark.parametrize(
    "bad",
    [
        dict(issuer="https://elsewhere.invalid"),
        dict(authorization_endpoint="https://elsewhere.invalid/authorize"),
        dict(registration_endpoint="https://elsewhere.invalid/register"),
        dict(revocation_endpoint="https://elsewhere.invalid/revoke"),
        dict(token_endpoint=ISSUER + ".elsewhere.invalid/token"),
        dict(code_challenge_methods_supported=["plain"]),
    ],
)
def test_discovery_never_forwards_to_another_issuer(session, monkeypatch, bad):
    calls = []

    def exchange(r):
        calls.append(r.url.path)
        return metadata(**bad)

    http_stub(monkeypatch, exchange)
    with pytest.raises(ValueError):
        session.login()
    assert calls == ["/.well-known/oauth-authorization-server"]
    assert not session.path.exists()


def test_expired_grant_does_not_open_browser_or_fall_back(session, monkeypatch):
    with session._locked():
        session._store(dict(access=ACCESS, refresh=REFRESH, expires=0, client_id="client"))

    def exchange(r):
        if r.url.path == "/token":
            return httpx.Response(400, text=REFRESH)
        return metadata()

    http_stub(monkeypatch, exchange)
    monkeypatch.setattr(login, "_authorize", lambda *a: pytest.fail("unexpected interactive login"))

    async def exercise():
        host = account.configured()
        try:
            result = await host.call("list_workspaces", {})
            assert result.is_error and "faraday-studio-login" in str(result)
            assert REFRESH not in str(result) and ACCESS not in str(result)
            assert (await host.call("workspace", dict(workspace_id="home"))).is_error
            assert host.account is None
        finally:
            await host.close()

    asyncio.run(exercise())
    session.path.chmod(0o644)
    with pytest.raises(ValueError):
        session.token()
    session.path.unlink()
    session.path.symlink_to(session.path.parent / "missing")
    with pytest.raises(ValueError):
        session.token()


@pytest.mark.parametrize("forward_bearer", [True, False])
def test_oauth_account_checks_live_identity_before_workspace_calls(
    access, session, monkeypatch, forward_bearer
):
    settings, sign, *_ = access
    real = account.Account
    current = [ACCESS]

    class Edge(httpx.ASGITransport):
        async def handle_async_request(self, request):
            assert request.headers["Authorization"] == "Bearer " + current[0]
            if not forward_bearer:
                del request.headers["Authorization"]
            assert "Cf-Access-Token" not in request.headers
            assert "Cf-Access-Jwt-Assertion" not in request.headers
            assert request.headers["Origin"] == ORIGIN
            assert request.headers["X-Faraday-CSRF"] == "1"
            request.headers["Cf-Access-Jwt-Assertion"] = sign(email=OWNER)
            return await super().handle_async_request(request)

    edge = Edge(app=create_app(settings))
    monkeypatch.setattr(account, "Account", lambda *a, **kw: real(*a, transport=edge, **kw))

    async def exercise():
        host = account.configured()
        try:
            with session._locked():
                session._store(dict(access=current[0], expires=10**10))
            if forward_bearer:
                # Studio never falls back from invalid API credentials to a browser identity.
                response = await host.call("list_workspaces", {})
                assert response.is_error and "OAuth session" in str(response)
                assert current[0] not in str(response)
                assert (await host.call("workspace", dict(workspace_id="home"))).is_error
                return
            directory = await read(host, "list_workspaces")
            assert directory["read_only"] and directory["identity"] == "company"
            preview = await read(
                host,
                "preview_record_practice",
                workspace_id="home",
                task="order_release",
                seed=2612208,
                count=480,
                pairs=True,
            )
            assert preview["groups"] == 120 and preview["model_requests"] == 0
            assert (await host.call("save_data", dict(workspace_id="home"))).is_error
            current[0] = UPDATED
            session._store(dict(access=UPDATED, expires=10**10))
            await read(host, "list_workspaces")
            result = await host.call(
                "review_data", dict(preview_id=preview["preview_id"], workspace_id="home")
            )
            assert result.is_error and "expired" in str(result)
        finally:
            await host.close()

    asyncio.run(exercise())


@pytest.fixture
def connected_company(access, session, monkeypatch):
    """A rotating OAuth grant in front of a real Studio directory."""
    settings, sign, *_ = access
    issued = []
    requests = []
    refreshes = []
    changed_email = [OWNER]
    real_account = account.Account

    class Edge(httpx.ASGITransport):
        async def handle_async_request(self, request):
            bearer = request.headers.pop("Authorization")
            requests.append((request.method, request.url.path, bearer))
            request.headers["Cf-Access-Jwt-Assertion"] = sign(email=changed_email[0])
            return await super().handle_async_request(request)

    def factory(*a, **kw):
        op = real_account(*a, transport=Edge(app=app), **kw)
        issued.append(op)
        return op

    def exchange(r):
        if r.url.path == "/.well-known/oauth-authorization-server":
            return metadata()
        assert r.url.path == "/token"
        grant = parse_qs(r.content.decode())
        assert grant["grant_type"] == ["refresh_token"] and grant["refresh_token"] == [REFRESH]
        refreshes.append(1)
        return httpx.Response(
            200,
            json=dict(
                access_token=UPDATED,
                refresh_token=REFRESH + "-new",
                token_type="Bearer",
                expires_in=900,
            ),
        )

    app = create_app(settings)
    http_stub(monkeypatch, exchange)
    monkeypatch.setattr(account, "Account", factory)
    monkeypatch.setattr(login, "_authorize", lambda *a, **kw: pytest.fail("unexpected browser"))
    monkeypatch.setenv("FARADAY_MCP_READ_ONLY", "0")
    monkeypatch.setenv("FARADAY_MCP_ALLOW_ADMIN", "1")
    monkeypatch.setenv("FARADAY_MCP_ALLOW_BUDGETS", "1")
    with session._locked():
        session._store(dict(access=ACCESS, refresh=REFRESH, expires=10**10, client_id="test"))
    return account.configured(), issued, requests, refreshes, changed_email


def test_idle_oauth_refresh_before_studio_reads(connected_company, session):
    host, issued, requests, refreshes, _ = connected_company

    async def exercise():
        try:
            assert (await host.call("list_compute_targets", dict(workspace_id="home"))).is_error
            assert not requests
            await read(host, "list_workspaces")
            preview = await read(
                host, "preview_synthetic", workspace_id="home", task="order_release", count=48
            )
            requests.clear()
            session._store({**session._read(), "expires": 0})
            targets, caps = await asyncio.gather(
                read(host, "list_compute_targets", workspace_id="home"),
                read(host, "capabilities", workspace_id="home"),
            )
            assert targets["model_requests_made"] == 0 and "workflows" in caps
            assert refreshes == [1] and session._read()["refresh"] == REFRESH + "-new"
            assert len(issued) == 2 and issued[0].home.http.is_closed
            assert requests and all(auth == "Bearer " + UPDATED for _, _, auth in requests)
            assert sum(path == "/v1/workspaces" for _, path, _ in requests) == 2
            stale = await host.call(
                "review_data", dict(workspace_id="home", preview_id=preview["preview_id"])
            )
            assert stale.is_error and "expired" in str(stale)
        finally:
            await host.close()

    asyncio.run(exercise())


@pytest.mark.parametrize(
    "name", ["start_training", "apply_workspace_budget", "apply_workspace_change"]
)
def test_oauth_change_does_not_refresh_or_dispatch_on_expiry(connected_company, session, name):
    host, _, requests, refreshes, _ = connected_company

    async def exercise():
        try:
            await read(host, "list_workspaces")
            requests.clear()
            session._store({**session._read(), "expires": 0})
            result = await host.call(name, dict(workspace_id="home"))
            assert result.is_error and "list_workspaces" in str(result)
            assert not requests and not refreshes
            await read(host, "list_workspaces")
            assert refreshes == [1]
            assert [(method, path) for method, path, _ in requests] == [("GET", "/v1/workspaces")]
        finally:
            await host.close()

    asyncio.run(exercise())


def test_external_login_change_requires_discovery_before_a_read(connected_company, session):
    host, issued, requests, refreshes, _ = connected_company

    async def exercise():
        try:
            await read(host, "list_workspaces")
            requests.clear()
            session._store({**session._read(), "access": UPDATED})
            result = await host.call("capabilities", dict(workspace_id="home"))
            assert result.is_error and "list_workspaces" in str(result)
            assert not requests and not refreshes
            await read(host, "list_workspaces")
            assert len(issued) == 2 and issued[0].home.http.is_closed
        finally:
            await host.close()

    asyncio.run(exercise())


def test_operator_still_pins_email_after_automatic_renewal(connected_company, session):
    host, _, requests, refreshes, email = connected_company

    async def exercise():
        try:
            await read(host, "list_workspaces")
            requests.clear()
            email[0] = "guest@example.com"
            session._store({**session._read(), "expires": 0})
            result = await host.call("list_compute_targets", dict(workspace_id="home"))
            assert result.is_error and refreshes == [1]
            assert all(needle not in str(result) for needle in (ACCESS, UPDATED, REFRESH, email[0]))
            assert requests == [("GET", "/v1/workspaces", "Bearer " + UPDATED)]
        finally:
            await host.close()

    asyncio.run(exercise())


def test_renewal_waits_for_inflight_calls_and_drops_real_approval(
    connected_company, session, monkeypatch
):
    host, issued, requests, refreshes, _ = connected_company

    async def exercise():
        entered = asyncio.Event()
        release = asyncio.Event()
        try:
            await read(host, "list_workspaces")
            approval = await preview(host, "home", action="create", name="Second space")
            original = host.account.call

            async def wait_for_release(*args):
                entered.set()
                await release.wait()
                return await original(*args)

            monkeypatch.setattr(host.account, "call", wait_for_release)
            active = asyncio.create_task(read(host, "capabilities", workspace_id="home"))
            await asyncio.wait_for(entered.wait(), timeout=5)
            requests.clear()
            session._store({**session._read(), "expires": 0})
            blocked = await host.call("list_compute_targets", dict(workspace_id="home"))
            assert blocked.is_error and "current calls" in str(blocked)
            assert not requests and not refreshes and not issued[0].home.http.is_closed
            release.set()
            await active
            requests.clear()
            refused = await host.call("apply_workspace_change", approval)
            assert refused.is_error and "No action" in str(refused)
            assert not requests and not refreshes
            await read(host, "list_workspaces")
            assert issued[0].home.http.is_closed and refreshes == [1]
            stale = await host.call("apply_workspace_change", approval)
            assert stale.is_error and "expired" in str(stale)
            assert all(method == "GET" for method, _, _ in requests)
            fresh = await preview(host, "home", action="create", name="Second space")
            await read(host, "apply_workspace_change", **fresh)
            assert [method for method, _, _ in requests if method != "GET"] == ["POST"]
        finally:
            release.set()
            await host.close()

    asyncio.run(exercise())


def test_idle_refresh_denial_never_falls_back_or_replays(connected_company, session, monkeypatch):
    host, _, requests, refreshes, _ = connected_company

    async def exercise():
        try:
            await read(host, "list_workspaces")
            requests.clear()
            session._store({**session._read(), "expires": 0})

            def denied(*args, **kwargs):
                refreshes.append(1)
                raise httpx.ConnectError(REFRESH)

            monkeypatch.setattr(host.oauth, "_exchange", denied)
            result = await host.call("list_compute_targets", dict(workspace_id="home"))
            assert result.is_error and "faraday-studio-login" in str(result)
            assert REFRESH not in str(result) and ACCESS not in str(result)
            assert (await host.call("list_compute_targets", dict(workspace_id="home"))).is_error
            assert not requests and refreshes == [1]
        finally:
            await host.close()

    asyncio.run(exercise())


def test_host_rotation_lock_is_retryable_without_contacting_studio(connected_company, session):
    host, issued, requests, refreshes, _ = connected_company

    async def exercise():
        try:
            await read(host, "list_workspaces")
            requests.clear()
            with session._locked():
                blocked = await host.call("capabilities", dict(workspace_id="home"))
            assert blocked.is_error and "busy" in str(blocked)
            assert not requests and not refreshes
            await read(host, "list_workspaces")
            await read(host, "capabilities", workspace_id="home")
            assert len(issued) == 1 and not refreshes
        finally:
            await host.close()

    asyncio.run(exercise())


def test_return_to_prior_login_cannot_restore_an_old_approval(connected_company, session):
    host, _, requests, refreshes, _ = connected_company

    async def exercise():
        try:
            await read(host, "list_workspaces")
            old = await preview(host, "home", action="create", name="Expired intent")
            requests.clear()
            saved = session._read()
            session._store({**saved, "access": UPDATED})
            assert (await host.call("apply_workspace_change", old)).is_error
            assert not requests and not refreshes
            session._store(saved)
            await read(host, "list_workspaces")
            stale = await host.call("apply_workspace_change", old)
            assert stale.is_error and "expired" in str(stale)
            assert requests and all(method == "GET" for method, _, _ in requests)
        finally:
            await host.close()

    asyncio.run(exercise())
