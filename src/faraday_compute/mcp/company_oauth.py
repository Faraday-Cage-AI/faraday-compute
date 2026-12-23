"""Host-side Cloudflare Access login for Studio. Never accept tokens through MCP."""

import json
import os
import re
import secrets
import stat
import tempfile
import time
import webbrowser
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlencode, urlsplit

import httpx
from mcp.client.auth import PKCEParameters
from mcp.shared.auth import OAuthMetadata, OAuthToken

from ..source_data import encode, sha
from ..workspaces import Invitation

LOOPBACK = "127.0.0.1"
PORT = 49363
CALLBACK = f"http://{LOOPBACK}:{PORT}/callback"


def _callback(path, host, state, issuer, *, require_issuer=False):
    url = urlsplit(path)
    if (
        host != f"{LOOPBACK}:{PORT}"
        or url.path != "/callback"
        or (url.scheme or url.netloc or url.fragment)
    ):
        raise ValueError
    params = parse_qs(url.query, keep_blank_values=True, strict_parsing=True, max_num_fields=10)
    if any(len(v) != 1 for v in params.values()) or not secrets.compare_digest(
        params.get("state", [""])[0].encode(), state.encode()
    ):
        raise ValueError
    if ("iss" in params or require_issuer) and params.get("iss") != [issuer]:
        raise ValueError
    if "error" in params:
        return None
    code = params.get("code", [""])[0]
    if not re.fullmatch(r"[!-~]{1,4096}", code):
        raise ValueError
    return code


def _authorize(url, state, issuer, *, require_issuer=False):
    # Bind before opening the browser. Unrelated visits cannot finish the login.
    replies = []

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass  # HTTPServer's access log includes the one-time code.

        def setup(self):
            self.request.settimeout(3)
            super().setup()

        def do_GET(self):
            try:
                code = _callback(
                    self.path,
                    self.headers.get("Host"),
                    state,
                    issuer,
                    require_issuer=require_issuer,
                )
            except ValueError:
                self.send_error(400)
                return
            replies.append(code)
            self.send_response(200)
            self.send_header("Content-Type", "text/plain; charset=utf-8")
            self.send_header("Cache-Control", "no-store")
            self.send_header("Referrer-Policy", "no-referrer")
            self.end_headers()
            self.wfile.write(b"Return to Faraday Studio MCP to check the sign-in result.")

    with HTTPServer((LOOPBACK, PORT), Handler) as server:
        deadline = time.monotonic() + 180
        if not webbrowser.open(url):
            raise OSError
        while not replies:
            server.timeout = deadline - time.monotonic()
            if server.timeout <= 0:
                raise TimeoutError
            server.handle_request()
    if not replies[0]:
        raise ValueError
    return replies[0]


class SessionCheckRequired(Exception):
    """A new login or a pending action requires explicit workspace discovery."""


class StudioOAuth:
    """A public client bound to one trusted app, Access team and company email."""

    def __init__(self, origin, team, email):
        if not re.fullmatch(r"https://[a-zA-Z0-9.-]+", origin) or not re.fullmatch(
            r"[a-z0-9][a-z0-9-]{0,62}", team
        ):
            raise ValueError
        self.origin = origin
        self.issuer = f"https://{team}.cloudflareaccess.com"
        self.email = Invitation(email=email, role="viewer").email
        key = sha(encode([self.origin, self.issuer, self.email, CALLBACK]))
        self.path = Path.home() / ".local/state/faraday-compute/oauth" / key

    @contextmanager
    def _locked(self):
        # Serialize refresh across desktop clients. A rotated grant is single-use.
        import fcntl

        folder = self.path.parent
        folder.mkdir(mode=0o700, parents=True, exist_ok=True)
        info = folder.lstat()
        if (
            folder.resolve() != folder
            or not stat.S_ISDIR(info.st_mode)
            or (info.st_uid != os.getuid() or info.st_mode & 0o077)
        ):
            raise ValueError
        with self.path.with_suffix(".lock").open("a") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            yield

    def _read(self):
        info = self.path.lstat()
        if not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o077:
            raise ValueError

        data = json.loads(self.path.read_bytes())
        if not isinstance(data, dict):
            raise ValueError
        return data

    def _store(self, data):
        with tempfile.NamedTemporaryFile(dir=self.path.parent, delete=False) as tmp:
            try:
                tmp.write(encode(data))
                tmp.close()
                os.replace(tmp.name, self.path)
            finally:
                Path(tmp.name).unlink(missing_ok=True)

    def _metadata(self, http):
        # Only talk to the configured team. Never route tokens based on a redirect.
        r = http.get(self.issuer + "/.well-known/oauth-authorization-server")
        r.raise_for_status()
        meta = OAuthMetadata.model_validate_json(r.content)
        if str(meta.issuer).rstrip("/") != self.issuer or (
            "S256" not in (meta.code_challenge_methods_supported or [])
            or "none" not in (meta.token_endpoint_auth_methods_supported or [])
        ):
            raise ValueError
        for endpoint in [
            meta.authorization_endpoint,
            meta.token_endpoint,
            meta.registration_endpoint,
            meta.revocation_endpoint,
        ]:
            if endpoint and not str(endpoint).startswith(self.issuer + "/"):
                raise ValueError
        return meta

    def _check_resource(self, http):
        # Check the app as well as the team. Enabling OAuth on a different app
        # in the same Zero Trust organization is insufficient.
        response = http.get(self.origin + "/.well-known/oauth-protected-resource")
        if response.status_code != 200:
            raise SystemExit("Studio did not advertise Managed OAuth. Check the Access app.")
        data = response.json()
        if data.get("resource") not in (self.origin, self.origin + "/") or data.get(
            "authorization_servers"
        ) not in ([self.issuer], [self.issuer + "/"]):
            raise SystemExit("Studio advertised a different OAuth resource or Access team.")

    def _check_identity(self, http, data):
        res = http.get(
            self.origin + "/v1/workspaces",
            headers={
                "Authorization": "Bearer " + data["access"],
                "Origin": self.origin,
                "X-Faraday-CSRF": "1",
            },
        )
        if res.status_code == 401:
            if "resource_metadata=" in res.headers.get("www-authenticate", ""):
                raise SystemExit(
                    "Cloudflare rejected the issued OAuth token. Check Access events "
                    "and the application session settings. No new login saved."
                )
            raise SystemExit(
                "Studio rejected the company identity. Check the Access assertion and "
                "origin header configuration. No new login saved."
            )
        res.raise_for_status()
        directory = res.json()
        if directory.get("company_sign_in") is not True or directory.get("email") != self.email:
            raise SystemExit("Company identity did not match. No new login saved.")

    def _exchange(self, http, meta, client_id, **grant):
        r = http.post(
            str(meta.token_endpoint),
            data={"resource": self.origin, "client_id": client_id, **grant},
        )
        r.raise_for_status()
        token = OAuthToken.model_validate_json(r.content)
        if (
            not token.expires_in
            or token.expires_in <= 30
            or not re.fullmatch(r"[!-~]{32,4096}", token.access_token)
        ):
            raise ValueError
        return dict(
            client_id=client_id,
            access=token.access_token,
            expires=int(time.time()) + token.expires_in,
            refresh=token.refresh_token or grant.get("refresh_token"),
        )

    def _discard_grant(self, http, meta, data):
        # Only the new, unverified grant. Never touch an existing saved login.
        if not meta.revocation_endpoint:
            return
        kind = "refresh" if data.get("refresh") else "access"
        try:
            http.post(
                str(meta.revocation_endpoint),
                data={
                    "client_id": data["client_id"],
                    "token": data[kind],
                    "token_type_hint": kind + "_token",
                },
            ).raise_for_status()
        except httpx.HTTPError:
            # Preserve the original sign-in error without exposing grant details.
            import sys

            print("Could not verify grant revocation. Review Access sessions.", file=sys.stderr)

    def login(self):
        with self._locked(), httpx.Client(trust_env=False, follow_redirects=False) as http:
            meta = self._metadata(http)
            self._check_resource(http)
            if not meta.registration_endpoint:
                raise SystemExit("Managed OAuth registration unavailable on the configured team.")
            r = http.post(
                str(meta.registration_endpoint),
                json=dict(
                    client_name="Faraday Studio MCP",
                    redirect_uris=[CALLBACK],
                    grant_types=["authorization_code", "refresh_token"],
                    response_types=["code"],
                    token_endpoint_auth_method="none",
                ),
            )
            r.raise_for_status()
            client = r.json()
            if (
                client.get("client_secret")
                or client.get("token_endpoint_auth_method") != "none"
                or (client.get("redirect_uris") != [CALLBACK] or not client.get("client_id"))
            ):
                raise ValueError
            state = secrets.token_urlsafe(32)
            pkce = PKCEParameters.generate()
            query = urlencode(
                dict(
                    response_type="code",
                    client_id=client["client_id"],
                    redirect_uri=CALLBACK,
                    state=state,
                    resource=self.origin,
                    code_challenge=pkce.code_challenge,
                    code_challenge_method="S256",
                )
            )
            code = _authorize(
                f"{meta.authorization_endpoint}?{query}",
                state,
                str(meta.issuer),
                require_issuer=bool(meta.authorization_response_iss_parameter_supported),
            )
            data = self._exchange(
                http,
                meta,
                client["client_id"],
                grant_type="authorization_code",
                code=code,
                redirect_uri=CALLBACK,
                code_verifier=pkce.code_verifier,
            )
            try:
                self._check_identity(http, data)
                self._store(data)
            except (Exception, SystemExit):
                self._discard_grant(http, meta, data)
                raise

    def token(self, *, current=None, allow_refresh=True):
        with self._locked():
            data = self._read()
            # Checking and rotating under the same lock keeps a different host
            # login from silently replacing the session that opened this client.
            if current is not None and not secrets.compare_digest(current, data["access"]):
                raise SessionCheckRequired
            if data["expires"] <= time.time() + 45:
                if not allow_refresh:
                    raise SessionCheckRequired
                if not data.get("refresh"):
                    raise ValueError
                with httpx.Client(trust_env=False, follow_redirects=False) as http:
                    data = self._exchange(
                        http,
                        self._metadata(http),
                        data["client_id"],
                        grant_type="refresh_token",
                        refresh_token=data["refresh"],
                    )
                self._store(data)
            if not re.fullmatch(r"[!-~]{32,4096}", data["access"]):
                raise ValueError
            return data["access"]


def main():
    try:
        session = StudioOAuth(
            os.environ["FARADAY_URL"].rstrip("/"),
            os.environ["FARADAY_ACCESS_TEAM"],
            os.environ["FARADAY_MCP_EMAIL"],
        )
        session.login()
    except Exception:
        raise SystemExit(
            "Studio OAuth sign-in failed. Check the Access team, callback and company identity."
        ) from None
    print("Studio company sign-in verified. Call list_workspaces in your MCP client.")
