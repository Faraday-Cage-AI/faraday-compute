"""Opt-in company identity for the existing trusted-operator workspace."""

import re
import secrets
from threading import Lock
from time import monotonic
from urllib.parse import urlsplit

import jwt
from fastapi import HTTPException, Request
from fastapi.security import HTTPAuthorizationCredentials

from .config import Settings
from .inference_credentials import InferenceCredentialError
from .trace_credentials import TraceCredentialError
from .workspaces import HOME


def budget_admin(request: Request):
    return (
        request.state.principal["method"] == "operator_token"
        or getattr(request.state, "workspace_role", None) == "admin"
    )


class OperatorAuthentication:
    def __init__(
        self,
        settings: Settings,
        trace_credentials=None,
        inference_credentials=None,
        *,
        space=HOME,
    ):
        self.directory, self.space = None, space
        self.settings = settings
        self.trace_credentials = trace_credentials
        self.inference_credentials = inference_credentials
        self.keys = None
        self.key_lock = Lock()
        self.keys_retry_after = 0.0
        configured = (
            settings.access_team,
            settings.access_audience,
            settings.access_emails,
            settings.studio_origin,
        )
        if not any(configured):
            return
        if not all(configured):
            raise ValueError(
                "Company sign-in requires team, audience, allowed emails and Studio origin"
            )
        if not re.fullmatch(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?", settings.access_team):
            raise ValueError("Access team must be a Cloudflare team name, not a URL")
        if not re.fullmatch(r"[a-f0-9]{64}", settings.access_audience):
            raise ValueError("Access audience must be the application's 64-character AUD tag")
        if any(
            not re.fullmatch(r"[^@\s*]+@[^@\s*]+\.[^@\s*]+", email) or len(email) > 254
            for email in settings.access_emails
        ):
            raise ValueError("Access identities must be exact email addresses, without wildcards")
        origin = urlsplit(settings.studio_origin)
        if (
            origin.scheme != "https"
            or not origin.hostname
            or origin.username is not None
            or origin.password is not None
            or origin.path
            or origin.query
            or origin.fragment
            or settings.studio_origin != f"https://{origin.netloc}"
        ):
            raise ValueError(
                "Studio origin must be an HTTPS origin without a path, query or fragment"
            )
        self.emails = {email.lower() for email in settings.access_emails}
        self.issuer = f"https://{settings.access_team}.cloudflareaccess.com"
        # Only server configuration determines this URL. Never trust JWT jku/x5u headers.
        # Retain the bounded JWKS cache, not an indefinitely cached individual key.
        self.keys = jwt.PyJWKClient(
            f"{self.issuer}/cdn-cgi/access/certs",
            cache_keys=False,
            lifespan=300,
            timeout=5,
            cooldown_duration=30,
        )

    def authenticate(
        self, request: Request, credentials: HTTPAuthorizationCredentials | None
    ) -> dict:
        keys = request.headers.getlist("x-faraday-application-key")
        if keys:
            # The public edge consumes the bearer. Require a separate verified workspace
            # identity, then narrow it to the independent application grant.
            if (
                "authorization" in request.headers
                or len(keys) != 1
                or not keys[0].startswith("fci_")
                or self.inference_credentials is None
            ):
                raise HTTPException(401, "Use one application key behind company sign-in")
            self.check_inference_route(request)
            identity = self.access_identity(request)
            if identity["method"] != "cloudflare_access" or not getattr(
                request.state, "workspace_role", None
            ):
                raise HTTPException(403, "Workspace membership required")
            request.state.workspace_role = None
            request.state.workspace_member_id = None
            try:
                principal = self.application_identity(request, keys[0])
            except InferenceCredentialError:
                raise HTTPException(401, "Invalid application key") from None
            principal["expires_at"] = identity["expires_at"]
        elif "authorization" in request.headers:
            if credentials is None:
                raise HTTPException(
                    401, "Bearer token required", headers={"WWW-Authenticate": "Bearer"}
                )
            if secrets.compare_digest(
                credentials.credentials.encode(), self.settings.token.encode()
            ):
                principal = {"method": "operator_token", "email": None, "expires_at": None}
            else:
                try:
                    principal = self.application_identity(request, credentials.credentials)
                except (TraceCredentialError, InferenceCredentialError) as exc:
                    raise HTTPException(
                        401, str(exc), headers={"WWW-Authenticate": "Bearer"}
                    ) from None
        else:
            principal = self.access_identity(request)
        request.state.principal = principal
        return principal

    def application_identity(self, request, token):
        if token.startswith("fci_") and self.inference_credentials is not None:
            identifier = self.inference_credentials.identify(token)
            self.check_inference_route(request)
            return {"method": "inference_credential", "credential_id": identifier}
        if self.trace_credentials is None:
            raise TraceCredentialError(401, "Bearer token required")
        identifier = self.trace_credentials.identify(token)
        outcome = (
            request.url.path == "/v1/trace-outcomes"
            and self.trace_credentials.permits_outcomes(identifier)
        )
        own_access = request.method == "GET" and request.url.path == "/v1/trace-credentials/self"
        capture = request.method == "POST" and (request.url.path == "/v1/traces" or outcome)
        if not (own_access or capture):
            raise HTTPException(
                403, "This credential only submits telemetry or checks its own access"
            )
        return {"method": "trace_credential", "credential_id": identifier}

    @staticmethod
    def check_inference_route(request):
        allowed = (request.method == "POST" and request.url.path == "/v1/chat/completions") or (
            request.method == "GET"
            and (
                request.url.path in {"/v1/models", "/v1/inference/credentials/self"}
                or re.fullmatch(r"/v1/inference/requests/[0-9a-fA-F-]{36}", request.url.path)
            )
        )
        if request.method in ("POST", "GET") and re.fullmatch(
            r"/v1/models/[a-zA-Z0-9_.-]+/"
            + ("activate" if request.method == "POST" else "activation"),
            request.url.path,
        ):
            return
        if not allowed:
            raise HTTPException(
                403,
                "This credential only calls approved models or reads its own access and requests",
            )

    def access_identity(self, request: Request) -> dict:
        assertion = request.headers.get("cf-access-jwt-assertion", "")
        if self.keys is None or not assertion:
            raise HTTPException(
                401, "Bearer token required", headers={"WWW-Authenticate": "Bearer"}
            )
        if len(assertion) > 16384:
            raise HTTPException(401, "Company sign-in is not valid. Sign in again.")
        try:
            header = jwt.get_unverified_header(assertion)
            if (
                header.get("alg") != "RS256"
                or not isinstance(header.get("kid"), str)
                or not 1 <= len(header["kid"]) <= 256
            ):
                raise jwt.InvalidTokenError()
            # Serialize cache refreshes, including attacker-controlled unknown key IDs.
            with self.key_lock:
                if monotonic() < self.keys_retry_after:
                    raise jwt.PyJWKClientConnectionError("Temporarily unavailable")
                try:
                    key = self.keys.get_signing_key_from_jwt(assertion)
                except jwt.PyJWKClientConnectionError:
                    self.keys_retry_after = monotonic() + 5
                    raise
            claims = jwt.decode(
                assertion,
                key.key,
                algorithms=["RS256"],
                issuer=self.issuer,
                audience=self.settings.access_audience,
                options={"require": ["iss", "aud", "exp", "iat", "nbf", "sub", "email", "type"]},
            )
            if (
                claims["type"] != "app"
                or not isinstance(claims["email"], str)
                or not isinstance(claims["sub"], str)
                or not claims["sub"]
                or any(type(claims[field]) is not int for field in ("exp", "iat", "nbf"))
            ):
                raise jwt.InvalidTokenError()
        except jwt.PyJWKClientConnectionError:
            raise HTTPException(
                503, "Company sign-in verification is unavailable. Try again shortly."
            ) from None
        except (jwt.PyJWTError, ValueError, TypeError):
            # Never return token contents, upstream responses or key-fetch URLs in errors.
            raise HTTPException(401, "Company sign-in is not valid. Sign in again.") from None
        email = claims["email"].lower()
        binding = request.headers.get("x-faraday-member")
        # Access cookies travel automatically. Prevent cross-site reads and require both
        # an exact trusted Origin and a custom header for writes. CORS stays disabled.
        origin = request.headers.get("origin")
        if origin is not None and origin != self.settings.studio_origin:
            raise HTTPException(403, "Use Studio from its configured address.")
        if request.headers.get("sec-fetch-site") not in (None, "same-origin", "none"):
            raise HTTPException(403, "Use Studio from its configured address.")
        if request.method not in {"GET", "HEAD", "OPTIONS"} and (
            origin != self.settings.studio_origin or request.headers.get("x-faraday-csrf") != "1"
        ):
            raise HTTPException(403, "Reload Studio before changing this workspace.")
        principal = {"method": "cloudflare_access", "email": email, "expires_at": claims["exp"]}
        path = request.url.path
        role, member_id = (
            self.directory.membership(self.space, email)
            if self.directory
            else ("admin" if email in self.emails else None, None)
        )
        can_choose = False
        if self.directory and self.space == HOME and binding is None:
            # Directory writes check membership again inside their transaction.
            listing = path == "/v1/workspaces" or path.startswith("/v1/workspaces/")
            explicit = request.query_params.get("choose") == "1"
            chooser = path == "/v1/session" and (not role or explicit)
            if (listing or chooser) and self.directory.listing(email)["workspaces"]:
                if listing:
                    return principal
                if explicit:
                    return {**principal, "role": "chooser"}
                # The chat page uses the ordinary session route. A named workspace or
                # pending invitation must not take precedence over its chat grant.
                can_choose = True
        if role:
            if binding is not None:
                raise HTTPException(403, "Sign-in changed. Reload Studio.")
            if request.method not in {"GET", "HEAD", "OPTIONS"}:
                privileged = path.startswith(
                    ("/v1/operator/", "/v1/trace-credentials", "/v1/inference/credentials")
                )
                if role == "viewer" or (role != "admin" and privileged):
                    raise HTTPException(
                        403,
                        "Ask a workspace administrator for access.",
                        headers={"X-Faraday-Permission": "role"},
                    )
            request.state.workspace_role = role
            # Keep the internal binding out of the public session response.
            request.state.workspace_member_id = member_id
            return principal
        if self.inference_credentials is not None and self.space == HOME:
            try:
                identifier, expires = self.inference_credentials.identify_member(email)
            except InferenceCredentialError:
                pass
            else:
                if request.method == "GET" and request.url.path == "/v1/session":
                    return {
                        **principal,
                        "role": "member",
                        "expires_at": min(expires, claims["exp"]),
                    }
                self.check_inference_route(request)
                if request.method == "POST" and binding != identifier:
                    raise HTTPException(403, "Model access changed. Reload Studio.")
                return {
                    "method": "inference_credential",
                    "credential_id": identifier,
                    "expires_at": min(expires, claims["exp"]),
                }
        if can_choose:
            return {**principal, "role": "chooser"}
        raise HTTPException(403, "This company identity is not allowed to use this workspace.")
