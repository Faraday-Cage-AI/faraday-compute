"""Real signatures and API requests; no company credentials or external requests."""

import io
import json
import time
import urllib.error
from dataclasses import replace

import jwt
import pytest
from cryptography.hazmat.primitives.asymmetric import rsa
from fastapi.testclient import TestClient

from faraday_compute.api import create_app
from faraday_compute.config import Settings


def test_company_session_credential_management_requires_same_origin_write(access):
    from uuid import uuid4

    settings, token, _, _ = access
    body = dict(
        request_id=str(uuid4()),
        name="fixture-service",
        capture=dict(
            project="synthetic",
            workflow="test-workflow",
            evidence_kind="synthetic",
            source_ref="synthetic:service",
        ),
    )
    headers = {"Cf-Access-Jwt-Assertion": token()}
    with TestClient(create_app(settings)) as client:
        assert client.post("/v1/trace-credentials", headers=headers, json=body).status_code == 403
        headers.update(Origin=settings.studio_origin, **{"X-Faraday-CSRF": "1"})
        response = client.post("/v1/trace-credentials", headers=headers, json=body)
        assert response.status_code == 201
        key = response.json()
        assert key["created_by"] == "operator@example.com"
        scope_headers = {**headers, "Authorization": "Bearer " + key["token"]}
        assert client.get("/v1/session", headers=scope_headers).status_code == 403
        assert (
            client.post(
                "/v1/trace-credentials/" + key["id"] + "/revoke", headers=headers
            ).status_code
            == 200
        )


@pytest.fixture
def access(settings, monkeypatch):
    settings = replace(
        settings,
        access_team="test-company",
        access_audience="a" * 64,
        access_emails=("operator@example.com",),
        studio_origin="https://studio.example.com",
    )
    private_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    jwk = json.loads(jwt.algorithms.RSAAlgorithm.to_jwk(private_key.public_key()))
    jwk.update(kid="test-key", alg="RS256", use="sig")
    requests = []
    unavailable = []

    build_opener = urllib.request.build_opener

    class Opener:
        def open(self, request, timeout):
            if request.full_url.startswith("http://127.0.0.1:"):
                return build_opener(urllib.request.ProxyHandler({})).open(request, timeout=timeout)
            requests.append((request.full_url, timeout))
            if unavailable:
                raise urllib.error.URLError("upstream-private-error")
            return io.BytesIO(json.dumps({"keys": [jwk]}).encode())

    monkeypatch.setattr("urllib.request.build_opener", lambda *args: Opener())

    def token(*, missing=(), headers=None, key=None, **changes):
        now = int(time.time())
        claims = {
            "iss": "https://test-company.cloudflareaccess.com",
            "aud": [settings.access_audience],
            "email": "operator@example.com",
            "sub": "test-user",
            "iat": now,
            "nbf": now,
            "exp": now + 300,
            "type": "app",
            **changes,
        }
        for field in missing:
            claims.pop(field)
        return jwt.encode(
            claims,
            key or private_key,
            algorithm="RS256",
            headers={"kid": "test-key", **(headers or {})},
        )

    return settings, token, requests, unavailable


def test_company_identity_opens_operator_workspace_without_shared_secret(access):
    settings, token, requests, _ = access
    assertion = token()
    with TestClient(create_app(settings)) as client:
        headers = {"Cf-Access-Jwt-Assertion": assertion}
        session = client.get("/v1/session", headers=headers)
        assert session.status_code == 200
        assert session.json() == {
            "method": "cloudflare_access",
            "email": "operator@example.com",
            "expires_at": jwt.decode(assertion, options={"verify_signature": False})["exp"],
            "tenant": settings.tenant,
            "role": "operator",
        }
        assert session.headers["cache-control"] == "no-store"
        assert assertion not in session.text and settings.token not in session.text
        assert client.get("/v1/data/workspace", headers=headers).status_code == 200
        check = client.get("/v1/trace-credentials/self", headers=headers)
        assert check.status_code == 403
        assert "X-Faraday-Authentication" not in check.headers
        assert client.get("/v1/session", headers=headers).status_code == 200
        assert requests == [("https://test-company.cloudflareaccess.com/cdn-cgi/access/certs", 5)]


@pytest.mark.parametrize(
    "changes",
    [
        {"iss": "https://attacker.cloudflareaccess.com"},
        {"iss": "https://test-company.cloudflareaccess.com/"},
        {"aud": ["b" * 64]},
        {"exp": 1},
        {"nbf": 4102444800},
        {"iat": 4102444800},
        {"type": "org"},
        {"sub": ""},
        {"email": ["operator@example.com"]},
        {"exp": True},
        {"missing": ("email",)},
        {"missing": ("nbf",)},
        {"missing": ("exp",)},
    ],
)
def test_invalid_company_claims_fail_closed(access, changes):
    settings, token, _, _ = access
    assertion = token(**changes)
    with TestClient(create_app(settings)) as client:
        response = client.get("/v1/session", headers={"Cf-Access-Jwt-Assertion": assertion})
        assert response.status_code == 401
        assert response.headers["x-faraday-authentication"] == "company"
        assert assertion not in response.text


def test_forged_identity_signature_and_service_tokens_do_not_authorize(access):
    settings, token, _, _ = access
    wrong_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    with TestClient(create_app(settings)) as client:
        for assertion in (
            "forged-token",
            "a" * 16385,
            token(key=wrong_key),
            jwt.encode({"email": "operator@example.com"}, "", algorithm="none"),
            token(sub="", missing=("email",), common_name="machine.access"),
        ):
            response = client.get("/v1/plans", headers={"Cf-Access-Jwt-Assertion": assertion})
            assert response.status_code == 401
        assert (
            client.get(
                "/v1/plans", headers={"Cf-Access-Authenticated-User-Email": "operator@example.com"}
            ).status_code
            == 401
        )
        assert (
            client.get(
                "/v1/plans",
                headers={
                    "Cf-Access-Jwt-Assertion": token(email="unapproved@example.com"),
                    "Cf-Access-Authenticated-User-Email": "operator@example.com",
                },
            ).status_code
            == 403
        )


def test_unknown_key_cannot_choose_fetch_url_or_force_repeated_refresh(access):
    settings, token, requests, _ = access
    with TestClient(create_app(settings)) as client:
        for i in range(3):
            response = client.get(
                "/v1/session",
                headers={
                    "Cf-Access-Jwt-Assertion": token(
                        headers={"kid": f"unknown-{i}", "jku": "http://169.254.169.254"}
                    )
                },
            )
            assert response.status_code == 401
        assert requests == [("https://test-company.cloudflareaccess.com/cdn-cgi/access/certs", 5)]


def test_verification_outage_fails_closed_without_leaking_details(access):
    settings, token, requests, unavailable = access
    unavailable.append(True)
    with TestClient(create_app(settings)) as client:
        response = client.get("/v1/session", headers={"Cf-Access-Jwt-Assertion": token()})
        assert response.status_code == 503
        assert "upstream-private-error" not in response.text
        assert "cloudflareaccess.com" not in response.text
        assert (
            client.get("/v1/session", headers={"Cf-Access-Jwt-Assertion": token()}).status_code
            == 503
        )
        assert len(requests) == 1  # Failed key fetches have a short retry cooldown.
        # Recovery/CLI access remains independent of the identity provider.
        response = client.get("/healthz", headers={"Authorization": f"Bearer {settings.token}"})
        assert response.status_code == 200


def test_explicit_invalid_bearer_does_not_fall_back_to_cookie_identity(access):
    settings, token, _, _ = access
    with TestClient(create_app(settings)) as client:
        for authorization in ("Bearer wrong", "Basic ignored", ""):
            response = client.get(
                "/v1/session",
                headers={"Authorization": authorization, "Cf-Access-Jwt-Assertion": token()},
            )
            assert response.status_code == 401


@pytest.mark.parametrize(
    "extra",
    [
        {},
        {"Origin": "https://studio.example.com"},
        {"X-Faraday-CSRF": "1"},
        {"Origin": "https://attacker.example", "X-Faraday-CSRF": "1"},
        {"Origin": "null", "X-Faraday-CSRF": "1"},
        {
            "Origin": "https://studio.example.com",
            "X-Faraday-CSRF": "1",
            "Sec-Fetch-Site": "same-site",
        },
    ],
)
def test_company_writes_require_exact_origin_and_custom_header(access, evaluation, extra):
    settings, token, _, _ = access
    with TestClient(create_app(settings)) as client:
        headers = {"Cf-Access-Jwt-Assertion": token(), **extra}
        response = client.post("/v1/plans", headers=headers, json=evaluation.model_dump())
        assert response.status_code == 403
        assert client.post("/v1/traces/retention/check", headers=headers).status_code == 403
        assert client.post("/v1/traces/environment-plan", headers=headers).status_code == 403
        assert client.post("/v1/traces/environments", headers=headers).status_code == 403
        assert client.post("/v1/training-drafts", headers=headers).status_code == 403
        draft = "/v1/training-drafts/00000000-0000-0000-0000-000000000000"
        assert client.patch(draft, headers=headers).status_code == 403
        assert client.post(draft + "/plan", headers=headers).status_code == 403
        assert client.get("/v1/plans", headers={"Cf-Access-Jwt-Assertion": token()}).json() == []


def test_same_origin_write_succeeds_and_cross_site_reads_fail(access, evaluation):
    settings, token, _, _ = access
    with TestClient(create_app(settings)) as client:
        headers = {
            "Cf-Access-Jwt-Assertion": token(),
            "Origin": settings.studio_origin,
            "X-Faraday-CSRF": "1",
            "Sec-Fetch-Site": "same-origin",
        }
        assert (
            client.post("/v1/plans", headers=headers, json=evaluation.model_dump()).status_code
            == 201
        )
        headers["Sec-Fetch-Site"] = "cross-site"
        assert client.get("/v1/plans", headers=headers).status_code == 403
        headers["Sec-Fetch-Site"] = "same-origin"
        headers["Origin"] = "https://attacker.example"
        assert client.get("/v1/plans", headers=headers).status_code == 403


def test_company_headers_are_ignored_when_not_configured(settings, access):
    _, token, requests, _ = access
    with TestClient(create_app(settings)) as client:
        assert (
            client.get("/v1/session", headers={"Cf-Access-Jwt-Assertion": token()}).status_code
            == 401
        )
        response = client.get("/v1/session", headers={"Authorization": f"Bearer {settings.token}"})
        assert response.json()["method"] == "operator_token"
        assert requests == []


@pytest.mark.parametrize(
    "changes",
    [
        {"access_team": ""},
        {"access_audience": ""},
        {"access_emails": ()},
        {"studio_origin": ""},
        {"access_team": "https://attacker.example"},
        {"access_audience": "wrong"},
        {"access_emails": ("*@example.com",)},
        {"studio_origin": "http://studio.example.com"},
        {"studio_origin": "https://user@studio.example.com"},
        {"studio_origin": "https://studio.example.com/path"},
    ],
)
def test_partial_or_unsafe_sign_in_configuration_fails_startup(access, changes):
    settings, _, _, _ = access
    with pytest.raises(ValueError):
        create_app(replace(settings, **changes))


def test_access_settings_load_explicit_environment(monkeypatch):
    monkeypatch.setenv("FARADAY_ACCESS_TEAM", "test-company")
    monkeypatch.setenv("FARADAY_ACCESS_AUDIENCE", "a" * 64)
    monkeypatch.setenv("FARADAY_ACCESS_EMAILS", " Operator@Example.com ,second@example.com ")
    monkeypatch.setenv("FARADAY_STUDIO_ORIGIN", "https://studio.example.com")
    settings = Settings.from_env()
    assert settings.access_team == "test-company"
    assert settings.access_audience == "a" * 64
    assert settings.access_emails == ("operator@example.com", "second@example.com")
    assert settings.studio_origin == "https://studio.example.com"
