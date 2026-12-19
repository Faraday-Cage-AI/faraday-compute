"""Company identities, separate workspace stores and a single installation token."""

from dataclasses import replace

from fastapi.testclient import TestClient
from test_access import access as _access

from faraday_compute.api import create_app

access = _access
ROOT = "/v1/workspaces"


def login(access, email="operator@example.com"):
    return {
        "Cf-Access-Jwt-Assertion": access[1](email=email),
        "Origin": access[0].studio_origin,
        "X-Faraday-CSRF": "1",
    }


def test_workspace_lifecycle_and_isolated_readback(access, model):
    settings = access[0]
    owner, other = login(access), login(access, "guest@example.com")
    with TestClient(create_app(settings)) as api:
        assert api.get(ROOT, headers=other).status_code == 403
        assert (
            api.post(
                ROOT, headers={**owner, "X-Faraday-CSRF": ""}, json={"name": "Lab"}
            ).status_code
            == 403
        )
        result = api.post(ROOT, headers=owner, json={"name": "  Document    Lab "})
        assert result.status_code == 201, result.text
        space = result.json()["id"]
        assert result.json()["name"] == "Document Lab"
        assert api.post(ROOT, headers=owner, json={"name": "document lab"}).status_code == 409
        assert api.post(ROOT, headers=owner, json={"name": "../../"}).status_code == 422
        target = f"/w/{space}/v1"
        controls = f"{ROOT}/{space}"
        assert api.get(target + "/data/workspace", headers=other).status_code == 403
        assert api.get(target + "/session", headers=owner).json()["tenant"] == space
        assert api.post(target + "/operator/drain", headers=owner).status_code == 403
        assert api.get("/healthz", headers=owner).status_code == 200
        payload = model.model_dump(mode="json")
        assert api.post(target + "/plans", headers=owner, json=payload).status_code == 409
        plan = api.post(target + "/plans", headers=owner, json={**payload, "tenant": space})
        assert plan.status_code == 201, plan.text
        assert api.get("/v1/plans", headers=owner).json() == []
        assert api.get("/v1/plans/" + plan.json()["id"], headers=owner).status_code == 404
        assert (
            api.get(target + "/data/workspace", headers=owner).json()["cluster_configured"] is False
        )
        assert api.post(target + "/data/demo", headers=owner).status_code == 201
        assert api.get("/v1/data/workspace", headers=owner).json()["artifacts"] == []
        assert api.get(target + ROOT, headers=owner).status_code == 404
        assert api.get("/w/ws-0000000000000000/v1/plans", headers=owner).status_code == 404
        body = {"email": "Guest@EXAMPLE.com", "role": "viewer"}
        res = api.post(controls + "/invitations", headers=owner, json=body)
        assert res.status_code == 201, res.text
        invitation = res.json()["id"]
        assert api.post(controls + "/invitations", headers=owner, json=body).status_code == 409
        assert api.get("/v1/session", headers=other).json()["role"] == "chooser"
        assert api.get("/v1/plans", headers=other).status_code == 403
        listing = api.get(ROOT, headers=other).json()
        assert (
            len(listing["workspaces"]) == 1 and listing["workspaces"][0]["invitation"] == invitation
        )
        assert not listing["can_create"]
        assert api.get(target + "/plans", headers=other).status_code == 403
        assert api.get(controls + "/members", headers=other).status_code == 403
        join = controls + "/invitations/" + invitation + "/accept"
        assert api.post(join, headers=owner).status_code == 403
        assert api.post(join, headers=other).status_code == 200
        assert api.post(join, headers=other).status_code == 403
        assert api.get(target + "/plans", headers=other).json()[0]["id"] == plan.json()["id"]
        assert api.post(ROOT, headers=other, json={"name": "No"}).status_code == 403
        impact = target + "/data/datasets/" + "a" * 64 + "/impact"
        assert api.get(impact, headers=other).status_code == 403
        assert api.get(impact, headers=owner).status_code == 404
        blocked = api.post(target + "/data/demo", headers=other)
        assert blocked.status_code == 403 and "X-Faraday-Authentication" not in blocked.headers
        assert api.post(controls + "/invitations", headers=other, json=body).status_code == 403
        member = controls + "/members/" + invitation
        assert api.patch(member, headers=other, json={"role": "admin"}).status_code == 403
        assert api.patch(member, headers=owner, json={"role": "operator"}).status_code == 200
        assert api.post(target + "/data/demo", headers=other).status_code == 201
        assert api.post(target + "/trace-credentials", headers=other, json={}).status_code == 403
        assert api.get("/v1/data/workspace", headers=other).status_code == 403
    with TestClient(create_app(settings)) as api:
        assert len(api.get(target + "/plans", headers=other).json()) == 1
        assert api.get(target + "/data/workspace", headers=other).json()["artifacts"]
        assert api.delete(member, headers=owner).status_code == 200
        assert api.get(target + "/plans", headers=other).status_code == 403
        assert api.get(ROOT, headers=other).status_code == 403
        assert api.post(join, headers=other).status_code == 403


def test_home_recovery_and_revocation(access):
    settings = replace(access[0], access_emails=("operator@example.com", "two@example.com"))
    owner, two = login(access), login(access, "two@example.com")
    url = ROOT + "/home/members"
    with TestClient(create_app(settings)) as api:
        first, second = api.get(url, headers=owner).json()
        assert first["protected"] and not second["protected"]
        assert api.delete(url + "/" + first["id"], headers=two).status_code == 409
        assert api.delete(url + "/" + second["id"], headers=owner).status_code == 200
        assert api.get("/v1/session", headers=two).status_code == 403
    with TestClient(create_app(settings)) as api:
        assert api.get("/v1/session", headers=two).status_code == 403
        assert api.get("/v1/session", headers=owner).status_code == 200


def test_pending_cancel_reissue_and_expiry(access, monkeypatch):
    options = {"email": "guest@example.com", "role": "operator"}
    owner, guest = login(access), login(access, "guest@example.com")
    with TestClient(create_app(access[0])) as api:
        url = ROOT + "/home/invitations"
        assert (
            api.post(url, headers=owner, json={**options, "email": "*@example.com"}).status_code
            == 422
        )
        old = api.post(url, headers=owner, json=options).json()["id"]
        assert api.delete(ROOT + "/home/members/" + old, headers=owner).status_code == 200
        new = api.post(url, headers=owner, json=options).json()["id"]
        assert old != new
        assert api.post(url + "/" + old + "/accept", headers=guest).status_code == 403
        from faraday_compute import workspaces

        monkeypatch.setattr(workspaces, "time", type("Clock", (), {"time": lambda: 10**10}))
        assert api.post(url + "/" + new + "/accept", headers=guest).status_code == 403
        assert api.get(ROOT + "/home/members", headers=owner).json()[-1]["status"] == "expired"


def test_token_only_creates_without_faking_invitations(settings):
    headers = {"Authorization": "Bearer " + settings.token}
    with TestClient(create_app(settings)) as api:
        space = api.post(ROOT, headers=headers, json={"name": "Team"}).json()["id"]
        result = api.get("/w/" + space + "/v1/data/workspace", headers=headers)
        assert result.json()["tenant"] == space
        assert (
            api.post(
                ROOT + "/" + space + "/invitations",
                headers=headers,
                json={"email": "a@example.com", "role": "admin"},
            ).status_code
            == 409
        )
        assert api.get(ROOT, headers={"Authorization": "Bearer wrong"}).status_code == 401
