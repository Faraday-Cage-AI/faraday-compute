"""Two workspaces, signed test identities, real loopback HTTP, no remote requests."""

from dataclasses import replace
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient
from test_access import access as _access
from test_inference import config, request
from test_inference import wire as _wire
from test_inference_credentials import policy

from faraday_compute.api import create_app
from faraday_compute.inference import InferenceService
from faraday_compute.inference_credentials import InferenceCredentialError

access = _access
wire = _wire


@pytest.fixture
def team(access, wire):
    settings, token, _, _ = access
    service = InferenceService(settings)
    service.register(config(wire))
    service.register(config(wire, name="unlisted"))

    def headers(email):
        return {
            "Cf-Access-Jwt-Assertion": token(email=email),
            "Origin": settings.studio_origin,
            "X-Faraday-CSRF": "1",
        }

    with TestClient(create_app(settings)) as api:
        yield settings, service, api, headers
    service.close()


def grant(team, email="one@example.com", **changes):
    _, service, api, headers = team
    return api.post(
        "/v1/inference/credentials/members",
        headers=headers("operator@example.com"),
        json={**policy(service, **changes), "member_email": email},
    )


def test_company_member_calls_only_pinned_models_and_reads_only_own_receipts(team, wire):
    settings, service, api, headers = team
    one, two = headers("one@example.com"), headers("two@example.com")
    issued = grant(team, "One@example.com", max_requests=1, max_output_tokens=8)
    assert issued.status_code == 201, issued.text
    member = issued.json()
    one["X-Faraday-Member"] = member["id"]
    assert member["member_email"] == "one@example.com"
    assert not {"token", "token_hash"} & member.keys()
    assert grant(team, "two@example.com").status_code == 201
    assert grant(team).status_code == 409
    assert grant(team, "OPERATOR@example.com").status_code == 403
    assert grant(team, "*@example.com").status_code == 422
    session = api.get("/v1/session", headers=one).json()
    assert session["role"] == "member" and session["email"] == "one@example.com"
    assert set(session) == {"role", "method", "email", "tenant", "expires_at"}
    assert api.get("/v1/session", headers=headers("other@example.com")).status_code == 403
    for path in ("inference/credentials", "inference/budgets", "managed-runs", "traces"):
        assert api.get("/v1/" + path, headers=one).status_code == 403
    assert api.post("/v1/inference/credentials/members", headers=one, json={}).status_code == 403
    assert api.get("/v1/models", headers=one).json()["data"] == [
        {"id": "test-model", "object": "model", "owned_by": "application"}
    ]
    assert (
        api.get("/v1/models", headers={**one, "Origin": "https://other.example"}).status_code == 403
    )
    url = "/v1/chat/completions"
    body = request().model_dump(mode="json")
    assert api.post(url, headers={**one, "X-Faraday-CSRF": ""}, json=body).status_code == 403
    assert (
        api.post(url, headers={**two, "X-Faraday-Member": member["id"]}, json=body).status_code
        == 403
    )
    assert api.post(url, headers=two, json=body).status_code == 403
    assert api.post(url, headers=one, json={**body, "model": "unlisted"}).status_code == 403
    assert not wire["requests"]
    key = str(uuid4())
    answer = api.post(
        url, headers={**one, "Idempotency-Key": key, "X-Faraday-Queue-Seconds": "15"}, json=body
    )
    assert answer.status_code == 200, answer.text
    assert wire["requests"][0][1]["max_tokens"] == 8
    receipt = "/v1/inference/requests/" + key
    assert api.get(receipt, headers=one).json() == answer.json()["faraday"]
    assert api.get(receipt, headers=two).status_code == 404
    assert api.post(url, headers=one, json=body).status_code >= 400
    assert len(wire["requests"]) == 1
    url = "/v1/inference/credentials/self"
    assert api.get(url, headers=one).json()["status"] == "exhausted"
    assert api.get(url, headers=two).json()["used"] == 0
    assert (
        api.post(
            "/v1/inference/credentials/" + member["id"] + "/revoke",
            headers=headers("operator@example.com"),
        ).status_code
        == 200
    )
    assert api.get("/v1/session", headers=one).status_code == 403
    assert api.get(receipt, headers=one).status_code == 403
    assert grant(team).status_code == 201
    assert api.get(receipt, headers=one).status_code == 404


def test_named_workspace_does_not_displace_chat_session(team):
    _, _, api, headers = team
    operator = headers("operator@example.com")
    chat = headers("one@example.com")
    assert grant(team).status_code == 201
    space = api.post("/v1/workspaces", headers=operator, json={"name": "Lab"}).json()["id"]
    base = f"/v1/workspaces/{space}/invitations"
    invitation = api.post(
        base, headers=operator, json={"email": "one@example.com", "role": "viewer"}
    ).json()["id"]
    for accepted in (False, True):
        if accepted:
            assert api.post(f"{base}/{invitation}/accept", headers=chat).status_code == 200
        assert api.get("/v1/session", headers=chat).json()["role"] == "member"
        assert api.get("/v1/session?choose=1", headers=chat).json()["role"] == "chooser"
        assert api.get("/v1/inference/credentials/self", headers=chat).status_code == 200
        assert api.get("/v1/data/workspace", headers=chat).status_code == 403
        assert api.get(f"/w/{space}/v1/data/workspace", headers=chat).status_code == (
            200 if accepted else 403
        )


def test_member_access_is_scoped_to_tenant_and_access_application(
    team, tmp_path, access, another_database
):
    settings, _, api, headers = team
    assert grant(team).status_code == 201
    one = headers("one@example.com")
    assert api.get("/v1/session", headers=one).status_code == 200
    other = replace(
        settings,
        tenant="other",
        data_dir=tmp_path / "other",
        access_audience="b" * 64,
        database_url=another_database(),
    )
    with TestClient(create_app(other)) as separate:
        assert separate.get("/v1/session", headers=one).status_code == 401
        new = {
            **one,
            "Cf-Access-Jwt-Assertion": access[1](
                email="one@example.com", aud=other.access_audience
            ),
        }
        assert separate.get("/v1/session", headers=new).status_code == 403
    # A changed audience on the same workspace must invalidate the binding.
    changed = InferenceService(replace(settings, access_audience=other.access_audience))
    try:
        with pytest.raises(InferenceCredentialError, match="No active"):
            changed.credentials.identify_member("one@example.com")
    finally:
        changed.close()
    with pytest.raises(ValueError, match="tenant"):
        create_app(replace(settings, tenant="other"))


def test_no_member_grant_on_token_only_workspace(settings, wire):
    service = InferenceService(settings)
    service.register(config(wire))
    with TestClient(create_app(settings)) as api:
        response = api.post(
            "/v1/inference/credentials/members",
            headers={"Authorization": "Bearer " + settings.token},
            json={**policy(service), "member_email": "one@example.com"},
        )
        assert response.status_code == 403
    service.close()
