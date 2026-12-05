import json
from dataclasses import replace

import pytest
from fastapi.testclient import TestClient
from typer.testing import CliRunner

from faraday_compute.api import create_app
from faraday_compute.cli import app


def test_api_requires_authentication(settings, service):
    with TestClient(create_app(settings, service)) as client:
        assert client.get("/v1/plans").status_code == 401
        assert client.get("/healthz").status_code == 401
        assert client.get("/v1/plans", headers={"Authorization": "Bearer wrong"}).status_code == 401


def test_api_plan_review_submit_flow(settings, service, evaluation):
    headers = {"Authorization": f"Bearer {settings.token}"}
    with TestClient(create_app(settings, service), headers=headers) as client:
        created = client.post("/v1/plans", json=evaluation.model_dump())
        assert created.status_code == 201
        plan = created.json()
        base = f"/v1/plans/{plan['id']}"
        assert client.post(f"{base}/apply").status_code == 409
        assert client.post(f"{base}/approve", json={"digest": "0" * 64}).status_code == 409
        assert client.post(f"{base}/approve", json={"digest": plan["digest"]}).status_code == 200
        assert client.post(f"{base}/apply").json()["status"] == "submitted"
        assert client.get(f"{base}/status").json()["phase"] == "pending"
        assert len(client.get(f"{base}/events").json()) == 4
        assert client.get("/v1/plans/missing").status_code == 404


def test_default_api_cannot_write_cluster(settings, evaluation):
    with TestClient(
        create_app(settings),
        headers={
            "Authorization": f"Bearer {settings.token}",
        },
    ) as client:
        plan = client.post("/v1/plans", json=evaluation.model_dump()).json()
        base = f"/v1/plans/{plan['id']}"
        client.post(f"{base}/approve", json={"digest": plan["digest"]})
        response = client.post(f"{base}/apply")
        assert response.status_code == 503
        assert "disabled" in response.json()["detail"]


def test_short_token_fails_at_startup(settings):
    with pytest.raises(RuntimeError):
        create_app(replace(settings, token="short"))


def test_cli_plan_render_and_review(tmp_path, monkeypatch):
    monkeypatch.setenv("FARADAY_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("FARADAY_TENANT", "demo")
    runner = CliRunner()
    result = runner.invoke(app, ["plan", "examples/evaluation.yaml"])
    assert result.exit_code == 0, result.output
    plan = json.loads(result.output)
    rendered = runner.invoke(app, ["render", plan["id"], "--foundation-only"])
    assert rendered.exit_code == 0
    assert "kind: Namespace" in rendered.output
    assert "kind: Job" not in rendered.output
    result = runner.invoke(app, ["approve", plan["id"], "--digest", plan["digest"]])
    assert result.exit_code == 0, result.output
    assert json.loads(result.output)["status"] == "approved"
    assert runner.invoke(app, ["delete", plan["id"]]).exit_code == 1
