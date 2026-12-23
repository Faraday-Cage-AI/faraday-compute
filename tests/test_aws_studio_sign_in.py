"""A signed-in probe must exercise the operator without serving a workspace."""

import json
import runpy
from dataclasses import replace
from pathlib import Path

import botocore.session
import pytest
from fastapi.testclient import TestClient
from test_access import access as access
from test_managed_sagemaker import Session
from test_managed_sagemaker import aws_managed as aws_managed

from faraday_compute.workspaces import HOME, WorkspaceDirectory

script = runpy.run_path(str(Path(__file__).resolve().parents[1] / "deploy/aws/studio/sign_in.py"))
fingerprint = script["fingerprint"]
sign_in_app = script["sign_in_app"]
PROBE = "ab" * 16
URL = "/v1/session?probe=" + PROBE
RELEASE = "1" * 64


def test_reviewed_release_includes_python_and_every_studio_chunk(tmp_path):
    assets = tmp_path / "studio"
    assets.mkdir()
    api = tmp_path / "api.py"
    api.write_text("app = 1")
    with pytest.raises(ValueError):
        fingerprint(tmp_path)
    (assets / "200.html").write_text("Studio")
    chunk = assets / "app.js"
    chunk.write_text("v1")
    before = fingerprint(tmp_path)
    (tmp_path / "__pycache__").mkdir()
    (tmp_path / "__pycache__/app.pyc").write_text("cache")
    assert fingerprint(tmp_path) == before
    api.write_text("app = 2")
    updated = fingerprint(tmp_path)
    assert before != updated
    chunk.write_text("v2")
    assert fingerprint(tmp_path) not in {before, updated}
    chunk.unlink()
    assert fingerprint(tmp_path) not in {before, updated}
    chunk.symlink_to(api)
    with pytest.raises(ValueError):
        fingerprint(tmp_path)


@pytest.fixture
def operator(access, aws_managed, tmp_path, monkeypatch):
    settings, token, *_ = access
    runs, _, cloud, _ = aws_managed
    profile_path = tmp_path / "synthetic.json"
    profile = runs.profile.model_dump(mode="json")
    profile["compute"]["aws"]["synthetic_only"] = True
    profile["max_active_runs"] = 1
    profile_path.write_text(json.dumps(profile))
    settings = replace(
        settings,
        managed_profile=profile_path,
        access_emails=(*settings.access_emails, "second@example.com"),
        apply_enabled=False,
    )
    monkeypatch.setenv("FARADAY_CLOUD_ONLY", "1")
    monkeypatch.setattr(botocore.session, "Session", lambda: Session(cloud))
    cloud.calls.clear()
    return settings, token, cloud


def test_requires_isolation_and_company_sign_in(operator):
    settings, _, _ = operator
    for unsafe in [
        replace(settings, access_team=""),
        replace(settings, database_url=""),
        replace(settings, access_emails=()),
        replace(settings, apply_enabled=True),
        replace(settings, managed_profile=None),
    ]:
        with pytest.raises(ValueError):
            sign_in_app(unsafe, RELEASE)


def test_only_an_authorized_signed_in_operator_can_prove_the_release(operator):
    settings, token, cloud = operator
    directory = WorkspaceDirectory(settings)

    def role(value):
        with directory.store.connection() as db:
            db.execute(
                "UPDATE workspace_members SET role=? WHERE realm=? AND space=? AND email=?",
                (value, directory.realm, HOME, "second@example.com"),
            )

    app = sign_in_app(settings, RELEASE)
    with TestClient(app, base_url=settings.studio_origin) as client:
        assert not app.state.managed_runs.controller.accepting()
        assert client.get(URL).status_code == 401
        bearer = {"Authorization": f"Bearer {settings.token}"}
        assert client.get(URL, headers=bearer).status_code == 403
        key = "Cf-Access-Jwt-Assertion"
        assert client.get(URL, headers={key: token(aud=["b" * 64])}).status_code == 401
        assert client.get(URL, headers={key: token(email="other@example.com")}).status_code == 403
        signed = {key: token()}
        assert client.get(URL, headers={**signed, **bearer}).status_code == 403
        assert client.get(URL, headers={**signed, "Host": "other.example.com"}).status_code == 404
        response = client.get(URL, headers=signed)
        assert response.status_code == 200
        assert response.headers["Cache-Control"] == "no-store"
        assert response.json() == {
            "check": "studio-company-sign-in/v1",
            "release": RELEASE,
            "probe": PROBE,
        }
        second = {key: token(email="second@example.com")}
        role("viewer")
        assert client.get(URL, headers=second).status_code == 403
        role("operator")
        assert client.get(URL, headers=second).status_code == 200
        for route in (
            "/v1/session",
            URL + "&choose=1",
            "/v1/session?probe=oops",
            "/v1/managed-runs/catalog",
            "/v1/inference/requests",
            "/v1/environments/worker",
            "/w/home" + URL,
            "/openapi.json",
            "/studio/",
        ):
            assert client.get(route, headers=signed).status_code == 404
        assert client.post(URL, headers=signed).status_code == 404
        assert client.post("/v1/managed-runs", headers=signed).status_code == 404
    assert [op for op, _ in cloud.calls] == [
        "get_caller_identity",
        "get_public_access_block",
        "get_bucket_encryption",
        "get_bucket_location",
    ]
