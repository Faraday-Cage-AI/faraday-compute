"""Private checkpoint handoff across real, authenticated project boundaries."""

import time
from dataclasses import replace
from decimal import Decimal
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient
from test_access import access as _access
from test_managed_sagemaker import aws_managed as _aws
from test_managed_sagemaker import stopped_model as _stopped
from test_workspace_mcp import managed_operator_settings
from test_workspaces import login

from faraday_compute.api import create_app

access, aws_managed, stopped_model = _access, _aws, _stopped


def invite(api, owner, space, guest, role="operator", email="guest@example.com"):
    root = f"/v1/workspaces/{space}/invitations"
    res = api.post(root, headers=owner, json=dict(role=role, email=email))
    assert res.status_code == 201, res.text
    assert api.post(root + "/" + res.json()["id"] + "/accept", headers=guest).status_code == 200


@pytest.fixture
def shared(access, aws_managed, stopped_model, tmp_path, monkeypatch):
    runs, cloud, parent = stopped_model
    cfg = managed_operator_settings(access[0], aws_managed, tmp_path, monkeypatch)
    owner, guest = login(access), login(access, "guest@example.com")
    with TestClient(create_app(replace(cfg, apply_enabled=True))) as api:
        # SageMaker rechecks access inside the cloud adapter as well.
        monkeypatch.setattr(aws_managed[1], "runs", api.app.state.managed_runs)
        space = api.post("/v1/workspaces", headers=owner, json={"name": "Document Lab"}).json()[
            "id"
        ]
        invite(api, owner, space, guest)
        spec = dict(
            id=uuid4().hex,
            workspace=space,
            artifact_sha256=runs.journal.get(parent)["result"]["artifact"]["sha256"],
            permissions=["inspect", "serve", "evaluate"],
            allowance_usd="10",
            expires_at=int(time.time()) + 7200,
        )
        yield (
            api,
            owner,
            guest,
            f"/v1/managed-runs/{parent}/shares",
            f"/w/{space}/v1/shared-checkpoints/" + spec["id"],
            spec,
        )


def grant(shared):
    api, owner, _, url, _, spec = shared
    response = api.post(url, headers=owner, json=spec)
    assert response.status_code == 201, response.text
    return "/v1/checkpoint-grants/" + spec["id"]


def review(api, guest, link, action="serve"):
    body = dict(id=uuid4().hex, action=action, seconds=900, requests=3 if action == "serve" else 0)
    quote = api.post(link + "/preview", headers=guest, json=body)
    assert quote.status_code == 200, quote.text
    return {**body, "approval_sha256": quote.json()["approval_sha256"]}


@pytest.mark.parametrize("action", ["serve", "evaluate"])
def test_share_and_revoke(shared, action):
    api, owner, guest, url, link, spec = shared
    assert api.get(url, headers=owner).json()["targets"] == [
        {"id": spec["workspace"], "name": "Document Lab"}
    ]
    admin = grant(shared)
    info = api.get(link, headers=guest)
    assert info.status_code == 200, info.text
    assert info.json()["checkpoint"]["artifact_sha256"] == spec["artifact_sha256"]
    plan = review(api, guest, link, action)
    session = api.post(link + "/sessions", headers=guest, json=plan)
    assert session.status_code == 202, session.text
    assert api.post(link + "/sessions", headers=guest, json=plan).json() == session.json()
    assert api.delete(admin, headers=owner).status_code == 200
    assert api.get(link, headers=guest).status_code == 403
    assert api.post(link + "/sessions", headers=guest, json=plan).status_code == 403
    history = api.get(admin + "/history", headers=owner).json()["items"]
    assert [r["action"] for r in history] == ["revoke", action, "view", "grant"]
    assert api.app.state.managed_runs.journal.get(plan["id"])["stop_requested"]


def test_project_and_permission_boundaries(shared, access):
    api, owner, guest, url, link, spec = shared
    spec.update(permissions=["inspect"], allowance_usd="0")
    admin = grant(shared)
    outsider = login(access, "outside@example.com")
    assert api.get(link, headers=outsider).status_code == 403
    assert api.get(link).status_code in (401, 403)
    info = api.get(link, headers=guest).json()
    assert set(info["checkpoint"]) == {
        "name",
        "model",
        "project",
        "run_id",
        "artifact_sha256",
        "evaluation",
    }
    assert "example.com" not in str(info)
    other = api.post("/v1/workspaces", headers=owner, json={"name": "Second project"}).json()["id"]
    assert api.get(link.replace(spec["workspace"], other), headers=owner).status_code == 403
    assert api.get(url, headers=guest).status_code == 403
    assert api.delete(admin, headers=guest).status_code == 403
    assert api.get(admin + "/history", headers=guest).status_code == 403
    assert api.get(link + "/download", headers=guest).status_code == 404
    assert (
        api.post(url, headers=owner, json={**spec, "permissions": ["download"]}).status_code == 422
    )
    for action in ["evaluate", "serve"]:
        body = dict(id=uuid4().hex, action=action, seconds=60, requests=int(action == "serve"))
        assert api.post(link + "/preview", headers=guest, json=body).status_code == 403
        assert (
            api.post(
                link + "/sessions", headers=guest, json={**body, "approval_sha256": "0" * 64}
            ).status_code
            == 403
        )


def test_approval_budget_and_replay(shared):
    api, owner, guest, url, link, spec = shared
    assert api.post(url, headers=owner, json={**spec, "allowance_usd": 0}).status_code == 422
    assert (
        api.post(url, headers=owner, json={**spec, "artifact_sha256": "f" * 64}).status_code == 409
    )
    assert api.post(url, headers=owner, json={**spec, "expires_at": 1}).status_code == 409
    spec["permissions"] = ["serve"]
    grant(shared)
    assert "checkpoint" not in api.get(link, headers=guest).json()
    plan = review(api, guest, link)
    path = link + "/sessions"
    assert api.post(path, headers=owner, json=plan).status_code == 409
    assert api.post(path, headers=guest, json={**plan, "seconds": 600}).status_code == 409
    assert (
        api.post(
            path, headers=guest, json={**plan, "action": "evaluate", "requests": 0}
        ).status_code
        == 403
    )
    assert api.post(path, headers=guest, json=plan).status_code == 202
    assert api.post(path, headers=guest, json={**plan, "requests": 1}).status_code == 409
    assert api.post(path, headers=guest, json={**plan, "id": uuid4().hex}).status_code == 409
    assert Decimal(api.get(link, headers=guest).json()["remaining_usd"]) < 10
    assert api.post(path + "/" + plan["id"] + "/stop", headers=guest).json()["stop_requested"]


def test_allowance_denies_preview_and_start(shared):
    api, owner, guest, url, link, spec = shared
    spec["allowance_usd"] = "0.000001"
    admin = grant(shared)
    body = dict(id=uuid4().hex, action="serve", seconds=60, requests=1)
    assert api.post(link + "/preview", headers=guest, json=body).status_code == 409
    assert (
        api.post(
            link + "/sessions", headers=guest, json={**body, "approval_sha256": "a" * 64}
        ).status_code
        == 409
    )
    assert len(api.get(admin + "/history", headers=owner).json()["items"]) == 1


@pytest.mark.parametrize("change", ["expiry", "membership", "source"])
def test_invalidated_during_use(shared, change, monkeypatch):
    from types import SimpleNamespace

    from faraday_compute import checkpoint_sharing
    from faraday_compute.store import Conflict

    api, owner, guest, _, link, spec = shared
    admin = grant(shared)
    plan = review(api, guest, link)
    path = link + "/sessions"
    runs = api.app.state.managed_runs
    assert api.post(path, headers=guest, json=plan).status_code == 202
    runs.controller.check(plan["id"])
    if change == "expiry":
        monkeypatch.setattr(
            checkpoint_sharing, "time", SimpleNamespace(time=lambda: spec["expires_at"])
        )
    elif change == "membership":
        member = runs.journal.get(plan["id"])["serving_from"]["checkpoint_share"]["member"]
        url = f"/v1/workspaces/{spec['workspace']}/members/" + member
        assert api.patch(url, headers=owner, json={"role": "viewer"}).status_code == 200
        info = api.get(link, headers=guest).json()
        assert not info["can_run"] and "session" not in info
        assert api.post(path, headers=guest, json=plan).status_code == 403
        assert api.delete(url, headers=owner).status_code == 200
    else:

        def withdrawn(*args):
            raise Conflict("Private source details")

        monkeypatch.setattr(runs.drafts.eligibility, "require", withdrawn)
    for result in [api.get(link, headers=guest), api.post(path, headers=guest, json=plan)]:
        assert result.status_code in (403, 409) and "Private source" not in result.text
    if change == "membership":
        invite(api, owner, spec["workspace"], guest)
        assert api.get(link, headers=guest).status_code == 200
    with pytest.raises(Conflict):
        runs.controller.check(plan["id"])
    runs.controller.tick(plan["id"])
    assert runs.get(plan["id"])["phase"] in {"failed", "stopping", "stopped"}
    assert api.delete(admin, headers=owner).status_code == 200


def test_each_company_input_must_authorize_target():
    from faraday_compute.checkpoint_sharing import AccessDenied, _source

    target = "ws-" + "a" * 16
    policy = {"principals": [target]}
    _source({"evidence_kind": "customer", "policies": [policy]}, target)
    for policies in ([], [policy, {"principals": ["*"]}], [{}]):
        with pytest.raises(AccessDenied):
            _source({"evidence_kind": "customer", "policies": policies}, target)


@pytest.mark.parametrize("action", ["evaluate", "serve"])
def test_shared_controller_and_private_prompt(shared, stopped_model, monkeypatch, action):
    from faraday_compute import inference
    from faraday_compute.portability import Completion

    api, owner, guest, _, link, spec = shared
    admin = grant(shared)
    plan = review(api, guest, link, action)
    session = plan["id"]
    runs = api.app.state.managed_runs
    cloud = stopped_model[1]
    assert api.post(link + "/sessions", headers=guest, json=plan).status_code == 202
    for _ in range(3):
        runs.controller.tick(session)
    saved = runs.get(session)
    assert saved["phase"] == "candidate", saved.get("progress")
    endpoint = next(k for k in cloud.objects if isinstance(k, tuple) and k[0] == "endpoint")
    cloud.objects[endpoint]["EndpointStatus"] = "InService"
    runs.controller.tick(session)
    runs.controller.tick(session)
    info = api.get(link, headers=guest).json()["session"]
    path = link + "/sessions/" + session + "/prompt"
    body = dict(id=uuid4().hex, prompt="private example")
    if action == "evaluate":
        assert info["evaluation"]["gate_passed"]
        assert api.post(path, headers=guest, json=body).status_code == 403
        return
    assert info["phase"] == "serving", runs.get(session)["progress"]
    seen = []

    def answer(target, messages):
        seen.append(messages[0]["content"])
        return Completion("answer", prompt_tokens=2, completion_tokens=1, usage_reported=True)

    monkeypatch.setattr(inference, "AwsCompleter", lambda _: answer)
    result = api.post(path, headers=guest, json=body)
    assert result.json() == {"answer": "answer"}, result.text
    assert api.delete(admin, headers=owner).status_code == 200
    assert api.post(path, headers=guest, json={**body, "id": uuid4().hex}).status_code == 403
    assert not runs.inference.endpoint("managed-" + session, usage=False)["enabled"]
    assert seen == ["private example"]
    history = api.get(admin + "/history", headers=owner)
    assert '"prompt"' in history.text and "private example" not in history.text


def test_project_links_paginate_across_revocations(shared):
    api, owner, guest, url, link, spec = shared
    spec.update(permissions=["inspect"], allowance_usd="0")
    identifiers = []
    for index in range(21):
        if index:
            spec["id"] = uuid4().hex
        identifiers.append(spec["id"])
        path = grant(shared)
        if index in (1, 17):
            assert api.delete(path, headers=owner).status_code == 200
    first = api.get(url, headers=owner)
    assert first.status_code == 200, first.text
    data = first.json()
    assert [row["id"] for row in data["items"]] == identifiers[:0:-1]
    second = api.get(url, params={"before": data["next_before"]}, headers=owner).json()
    assert second["next_before"] is None
    assert [row["id"] for row in second["items"]] == identifiers[:1]
    assert api.get(link, headers=guest).status_code == 200
    old = "/v1/checkpoint-grants/" + second["items"][0]["id"]
    assert api.delete(old, headers=owner).status_code == 200
    assert api.get(link, headers=guest).status_code == 403
