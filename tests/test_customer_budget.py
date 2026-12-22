"""Customer account onboarding before the first quote. No remote resources."""

import asyncio
from dataclasses import replace
from decimal import Decimal

import pytest
from fastapi.testclient import TestClient
from test_access import access as access
from test_customer_compute import connect
from test_managed_sagemaker import aws_managed as aws_managed
from test_workspace_mcp import operator, stdio, tool

from faraday_compute.api import create_app
from faraday_compute.mcp.compute import customer_preflight
from faraday_compute.workspaces import Invitation, WorkspaceDirectory

ROOT = "/v1/managed-runs"
CREATE = ROOT + "/inference-budget"
PIN = "X-Faraday-Profile-SHA256"
NAME = "first-budget"


@pytest.fixture
def customer(aws_managed, monkeypatch, tmp_path):
    seed, _, cloud, request = aws_managed
    seed.profile.inference_budget = NAME
    path, result = connect(seed, cloud, monkeypatch, tmp_path)
    assert result.exit_code == 0
    settings = replace(seed.settings, managed_profile=path)
    app = create_app(settings)
    runs = app.state.managed_runs
    monkeypatch.setattr(runs.controller, "accepting", lambda: True)
    api = TestClient(app, headers={"Authorization": "Bearer " + settings.token})
    config = dict(
        name=NAME,
        project=runs.profile.project,
        max_usd="1",
        reserve_per_request_usd="0.01",
        max_concurrency=2,
        approval_ref="fixture-only",
    )
    seen = list(cloud.calls)
    yield app, api, request.model_dump(mode="json"), config
    assert cloud.calls == seen
    assert not runs.list()["items"]
    runs.inference.close()


def test_connect_preserves_a_reviewed_split_saved_before_setup(
    aws_managed, settings, monkeypatch, tmp_path
):
    from test_dataset_checks import endpoint
    from test_reviewed_uploads import upload
    from test_source_api import client_for

    runs, _, cloud, _ = aws_managed
    runs.profile.project = "workspace"
    runs.profile.inference_budget = NAME
    with client_for(settings) as before:
        response = before.post(
            "/v1/data/eval-suites",
            json=dict(upload(), project="workspace", approve_retained_copy=True),
        )
        assert response.status_code == 201, response.text
        saved = response.json()
        assert saved["dataset"]["reviewed_upload"] is True
        assert saved["evaluation"]["model_requests"] == 0
    path, result = connect(runs, cloud, monkeypatch, tmp_path)
    assert result.exit_code == 0
    seen = list(cloud.calls)
    app = create_app(replace(runs.settings, managed_profile=path))
    managed = app.state.managed_runs
    monkeypatch.setattr(managed.controller, "accepting", lambda: True)
    api = TestClient(app, headers={"Authorization": "Bearer " + settings.token})
    try:
        dataset = saved["dataset"]["id"]
        data = api.get("/v1/data/workspace").json()
        assert saved["dataset"] in data["artifacts"]
        manifest = api.get(f"/v1/data/artifacts/datasets/{dataset}").json()
        assert manifest["source_eligibility"]["usable"] is True
        report = api.post(endpoint(dataset)).json()
        assert report["dev_sha256"] == saved["evaluation"]["dev_sha256"]
        assert report["model_requests"] == 0
        initial = api.get(ROOT + "/catalog").json()
        headers = {PIN: initial["compute"]["profile_sha256"]}
        budget = dict(
            name=NAME,
            project="workspace",
            max_usd="1",
            reserve_per_request_usd="0.01",
            max_concurrency=2,
            approval_ref="fixture-only",
        )
        assert api.post(CREATE, headers=headers, json=budget).status_code == 201
        quote = api.post(
            ROOT + "/prepare",
            headers=headers,
            json=dict(name="adapter", dataset=dataset, method="sft"),
        )
        assert quote.status_code == 200, quote.text
        assert quote.json()["request"]["source"]["id"] == dataset
        assert quote.json()["reserved"] is False
        assert (
            api.get(ROOT + "/catalog").json()["compute_allowance"] == initial["compute_allowance"]
        )
        assert not managed.list()["items"] and cloud.calls == seen
    finally:
        managed.inference.close()


def test_first_budget_must_match_the_reviewed_profile(customer):
    app, api, request, config = customer

    def catalog():
        return api.get(ROOT + "/catalog").json()

    initial = catalog()
    assert initial["available"] and initial["inference_allowance"] is None
    assert initial["customer_budget"] == {"name": NAME, "status": "missing"}
    response = api.post(ROOT + "/prepare", json=request)
    assert response.status_code == 409 and "inference budget" in response.json()["detail"]
    pin = initial["compute"]["profile_sha256"]
    headers = {PIN: pin}
    for invalid in ({}, {PIN: "b" * 64}, {PIN: "bad"}, [(PIN, pin), (PIN, pin)]):
        assert api.post(CREATE, headers=invalid, json=config).status_code == 409
    for key in ("name", "project"):
        assert api.post(CREATE, headers=headers, json={**config, key: "other"}).status_code == 409
    for change in ({"max_usd": "0"}, {"reserve_per_request_usd": "1.1"}, {"approval_ref": ""}):
        assert api.post(CREATE, headers=headers, json={**config, **change}).status_code == 422
    assert catalog()["customer_budget"] == initial["customer_budget"]
    assert api.post(CREATE, headers=headers, json=config).status_code == 201
    assert api.post(CREATE, headers=headers, json=config).status_code == 409
    ready = catalog()
    assert ready["customer_budget"] == {"name": NAME, "status": "ready"}
    assert ready["inference_allowance"]["remaining_requests"] == 100
    assert "fixture-only" not in str(ready)
    quote = api.post(ROOT + "/prepare", headers=headers, json=request)
    assert quote.status_code == 200, quote.text
    assert quote.json()["profile_sha256"] == pin
    assert catalog()["compute_allowance"] == initial["compute_allowance"]
    record = api.get("/v1/inference/budgets/" + NAME).json()
    assert record["requests"] == 0 and Decimal(record["held_usd"]) == 0


@pytest.mark.parametrize(
    "broken", [None, "{}", '{"config":{"name":"first-budget"},"digest":"wrong"}']
)
def test_unreadable_budget_is_not_a_missing_budget(customer, broken):
    app, api, request, config = customer
    runs = app.state.managed_runs
    headers = {PIN: runs.profile_sha256()}
    assert api.post(CREATE, headers=headers, json=config).status_code == 201
    healthy = runs.catalog()
    with runs.store.connection() as db:
        if broken is None:
            db.execute("DELETE FROM inference_budgets WHERE name=?", (NAME,))
        else:
            db.execute("UPDATE inference_budgets SET body=? WHERE name=?", (broken, NAME))
    response = api.get(ROOT + "/catalog")
    assert response.status_code == 200
    catalog = response.json()
    assert catalog["customer_budget"] == {"name": NAME, "status": "unavailable"}
    assert catalog["inference_budget_unavailable"] is True
    assert catalog["inference_allowance"] is None
    assert catalog["compute_allowance"] == healthy["compute_allowance"]
    assert catalog["compute"] == healthy["compute"]
    assert api.post(CREATE, headers=headers, json=config).status_code == 409
    declined = api.post(ROOT + "/prepare", headers=headers, json=request)
    assert declined.status_code == 409 and "integrity" in declined.text
    assert runs.catalog()["compute_holds"] == healthy["compute_holds"]


def test_other_project_budget_is_never_rebound(customer):
    _, api, request, config = customer
    foreign = {**config, "project": "other-billing-project"}
    assert api.post("/v1/inference/budgets", json=foreign).status_code == 201
    catalog = api.get(ROOT + "/catalog").json()
    assert catalog["customer_budget"] == {"name": NAME, "status": "wrong_project"}
    assert catalog["inference_allowance"] is None and foreign["project"] not in str(catalog)
    assert api.post(ROOT + "/prepare", json=request).status_code == 409
    assert (
        api.post(
            CREATE, headers={PIN: catalog["compute"]["profile_sha256"]}, json=config
        ).status_code
        == 409
    )
    assert (
        api.get("/v1/inference/budgets/" + NAME).json()["config"]["project"] == foreign["project"]
    )


def test_viewer_only_reads_the_budget_status(customer, access):
    app, _, _, config = customer
    cfg = replace(access[0], managed_profile=app.state.managed_runs.settings.managed_profile)
    directory = WorkspaceDirectory(cfg)
    email = "readonly@example.com"
    invite = directory.invite(
        "home", "operator@example.com", Invitation(email=email, role="viewer")
    )
    directory.accept("home", email, invite["id"])
    viewer = create_app(cfg)
    api = TestClient(
        viewer,
        headers={
            "Cf-Access-Jwt-Assertion": access[1](email=email, sub="guest"),
            "Origin": cfg.studio_origin,
            "X-Faraday-CSRF": "1",
        },
    )
    try:
        catalog = api.get(ROOT + "/catalog").json()
        assert catalog["customer_budget"]["status"] == "missing"
        assert (
            api.post(
                ROOT + "/verify-connection", headers={PIN: catalog["compute"]["profile_sha256"]}
            ).status_code
            == 403
        )
        assert (
            api.post(
                CREATE, headers={PIN: catalog["compute"]["profile_sha256"]}, json=config
            ).status_code
            == 403
        )
        assert api.get(ROOT + "/catalog").json()["customer_budget"]["status"] == "missing"
    finally:
        viewer.state.managed_runs.inference.close()


def test_guide_identifies_missing_budget_before_the_first_upload(customer, monkeypatch):
    from faraday_compute.mcp import guide

    _, api, _, _ = customer

    async def empty(*_args):
        return {
            "items": [],
            "operator_truncated": False,
            "next_offset": None,
            "integrity_errors": [],
        }

    async def catalog(*_args):
        return api.get(ROOT + "/catalog").json()

    monkeypatch.setattr(guide.data, "workspace", empty)
    monkeypatch.setattr(guide.training, "training_catalog", catalog)
    assert asyncio.run(guide.prepare(None, "train"))[2] == "budgets"


def test_budget_setup_guides_mcp_and_blocks_paused_quotes(customer):
    app, api, request, config = customer
    runs = app.state.managed_runs

    async def exercise(remote):
        async with stdio(remote, runs.settings) as client:
            for status in ("missing", "paused", "ready"):
                ready = status == "ready"
                listed = await tool(client, "list_compute_targets")
                target = listed["targets"][0]
                assert target["customer_budget"] == {"name": NAME, "status": status}
                assert target["managed_training_available"] is ready
                check = target["customer_preflight"]
                catalog = await tool(client, "training_catalog")
                assert catalog["customer_budget"] == target["customer_budget"]
                assert "fixture-only" not in str(catalog)
                selected = await tool(
                    client, "next_step", goal="train", dataset_id=request["source"]["id"]
                )
                assert selected["dataset_check"]["profile_sha256"] == runs.profile_sha256()
                suggested = [call["tool"] for call in selected["calls"]]
                if ready:
                    assert suggested == ["training_catalog", "quote_training"]
                else:
                    assert selected["studio_path"] == check["studio_path"]
                    assert suggested == ["training_catalog"]
                simulated = dict(catalog, synthetic_only=False, customer_uploads=True)
                assert (
                    customer_preflight(simulated, Decimal("15"))["ready_for_training_quote"]
                    is ready
                )
                if ready:
                    assert api.post(ROOT + "/prepare", json=request).status_code == 200
                    break
                assert "inference_budget_" + status in check["blockers"]
                assert check["studio_path"] == "/studio/budgets?workspace=home"
                guide = await tool(client, "next_step", goal="train")
                assert guide["studio_path"] == check["studio_path"]
                assert [c["tool"] for c in guide["calls"]] == ["training_catalog"]
                assert api.post(ROOT + "/prepare", json=request).status_code == 409
                if status == "missing":
                    assert (
                        api.post(
                            CREATE, headers={PIN: runs.profile_sha256()}, json=config
                        ).status_code
                        == 201
                    )
                assert (
                    api.post(
                        "/v1/inference/budgets/" + NAME + "/state",
                        json={"enabled": status == "paused", "reason": "fixture toggle"},
                    ).status_code
                    == 200
                )

    with operator(runs.settings, active_app=app) as remote:
        asyncio.run(exercise(remote))
