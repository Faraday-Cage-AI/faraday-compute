"""Verify checkpoint ownership at real HTTP admission, with an offline AWS fixture."""

import asyncio
import json
from dataclasses import replace

from fastapi.testclient import TestClient
from test_access import access as access
from test_managed_sagemaker import aws_managed as aws_managed
from test_model_inventory import finish_export, saved_model
from test_training_artifact import output as output
from test_workspace_mcp import operator, refused, stdio, tool
from test_workspaces import login

from faraday_compute.api import create_app
from faraday_compute.model_inventory import ModelFilters, ModelInventory
from faraday_compute.store import Conflict

URL = "/v1/trained-models"


def test_member_replay_and_reinvite(access, aws_managed, output, tmp_path):
    fixture, _, _, request = aws_managed
    path = tmp_path / "profile.json"
    path.write_text(fixture.profile.model_dump_json())
    app = create_app(replace(access[0], managed_profile=path, apply_enabled=True))
    runs = app.state.managed_runs
    # Submit to the real journal. No worker thread or provider call.
    runs.controller.start = lambda: None
    runs.controller.accepting = lambda: True
    admin, member = login(access), login(access, "staff@example.com")
    root = "/v1/workspaces/home"
    body = request.model_dump(mode="json")
    for headers in (admin, member):
        headers["X-Faraday-Profile-SHA256"] = runs.profile_sha256()

    with TestClient(app) as api:

        def join():
            invitation = api.post(
                root + "/invitations",
                headers=admin,
                json={"email": "staff@example.com", "role": "operator"},
            )
            assert invitation.status_code == 201, invitation.text
            identifier = invitation.json()["id"]
            assert (
                api.post(root + f"/invitations/{identifier}/accept", headers=member).status_code
                == 200
            )
            return identifier

        def mine(headers):
            return api.get(URL + "?owner=mine", headers=headers)

        mid = join()
        forged = api.post("/v1/managed-runs", headers=admin, json={**body, "submitted_by": mid})
        assert forged.status_code == 422
        admitted = api.post("/v1/managed-runs", headers=member, json=body)
        assert admitted.status_code == 202, admitted.text
        assert mid not in admitted.text
        rid = admitted.json()["id"]
        retry = api.post("/v1/managed-runs", headers=admin, json=body)
        assert retry.status_code == 202 and retry.json()["id"] == rid
        finish_export(runs, output, rid)
        assert mine(admin).json()["items"] == []
        found = mine(member)
        assert mid not in found.text and "staff@example.com" not in found.text
        assert found.json()["items"][0]["metadata"] == {
            "project": fixture.profile.project,
            "owner": "mine",
            "lora_rank": request.recipe.lora_rank,
            "evidence_kind": "synthetic",
            "starting_point": "base",
        }
        detail = api.get(f"{URL}/{rid}", headers=admin)
        assert detail.json()["metadata"]["owner"] == "member"
        assert mid not in detail.text
        token = {"Authorization": "Bearer " + access[0].token}
        assert mine(token).status_code == 409
        assert api.delete(root + "/members/" + mid, headers=admin).status_code == 200
        assert mine(member).status_code == 403
        assert join() != mid
        assert mine(member).json()["items"] == []
        assert runs.journal.get(rid)["submitted_by"] == mid
        assert not runs.inference.requests()


def test_metadata_bounds_and_mcp(aws_managed, output, settings, monkeypatch):
    from typer.testing import CliRunner

    from faraday_compute.cli import app

    runs, _, _, request = aws_managed
    rid = runs.submit(request, "operator-token", submitted_by="operator")["id"]
    finish_export(runs, output, rid)
    filters = dict(
        owner="operator",
        project=runs.profile.project,
        lora_rank=request.recipe.lora_rank,
        evidence_kind="synthetic",
        starting_point="base",
    )
    monkeypatch.setenv("FARADAY_DATA_DIR", str(runs.settings.data_dir))
    monkeypatch.setenv("FARADAY_TENANT", runs.settings.tenant)
    monkeypatch.delenv("FARADAY_MANAGED_PROFILE", raising=False)
    args = ["managed", "models"]
    for name, value in filters.items():
        args.extend(["--" + name.replace("_", "-"), str(value)])
    listing = CliRunner().invoke(app, args)
    assert listing.exit_code == 0, listing.output
    assert json.loads(listing.output)["items"][0]["metadata"] == filters
    with operator(settings) as api:
        for key, bad in (
            ("owner", "someone@example.com"),
            ("lora_rank", 129),
            ("lora_rank", 0),
            ("project", "../a"),
            ("tags", "secret-canary"),
            ("starting_point", "file"),
        ):
            assert api.get(URL, params={key: bad}).status_code == 422
        for key, value in dict(
            owner="unknown",
            project="another-project",
            lora_rank=127,
            evidence_kind="customer",
            starting_point="checkpoint",
        ).items():
            no = api.get(URL, params={**filters, key: value}).json()
            assert no["items"] == [] and not no["errors"] and no["next_cursor"] is None
        found = api.get(URL, params=filters).json()
        assert found["filters"] == filters and found["items"][0]["metadata"] == filters
        assert found["items"][0]["training"]["max_length"] == request.recipe.max_length

        async def check():
            async with stdio(api, settings) as client:
                out = await tool(client, "list_models", **filters)
                assert out["filters"] == filters and out["items"][0]["metadata"] == filters
                assert out["items"][0]["training"]["max_length"] == request.recipe.max_length
                assert (await tool(client, "model_status", run_id=rid))["metadata"] == filters
                await refused(client, "list_models", owner="mine")
                await refused(client, "list_models", lora_rank=True)
                await refused(client, "list_models", tags="secret-canary")

        asyncio.run(check())
    assert not runs.inference.requests()


def test_metadata_checks_before_paging(aws_managed, output, monkeypatch):
    runs, _, _, request = aws_managed
    ids = []
    for n in range(5):
        identifier, _, _ = saved_model((runs, request), output, name=f"check-{n}")
        ids.append(identifier)
        with runs.store.connection() as db:
            db.execute(
                "UPDATE managed_compute_holds SET held_micro=0,charge_micro=0 WHERE run_id=?",
                (identifier,),
            )
    original = runs.artifact_access
    allowed = {ids[0], ids[2]}

    def access_for(run, **kwargs):
        if run["id"] not in allowed:
            raise Conflict("Source expired")
        return original(run, **kwargs)

    monkeypatch.setattr(runs, "artifact_access", access_for)
    inventory = ModelInventory(runs)
    assert "metadata" not in inventory.get(ids[4])
    assert "max_length" not in inventory.get(ids[4])["training"]
    filters = ModelFilters(project=runs.profile.project, owner="unknown")
    first = inventory.list(filters=filters, limit=1)
    assert [i["id"] for i in first["items"]] == [ids[2]] and first["next_cursor"]
    assert not first["errors"]
    last = inventory.list(filters=filters, limit=1, before=first["next_cursor"])
    assert [i["id"] for i in last["items"]] == [ids[0]] and last["next_cursor"] is None
    allowed.remove(ids[0])
    assert inventory.list(filters=filters, limit=1)["next_cursor"] is None
    assert not inventory.list(filters=filters, limit=1, before=first["next_cursor"])["items"]
    assert not inventory.list(filters=filters, query="check-4")["items"]


def test_exact_dataset_paging_cli_and_mcp(aws_managed, output, settings, monkeypatch):
    from test_reviewed_uploads import URL as upload_path
    from test_reviewed_uploads import upload
    from test_source_api import client_for
    from typer.testing import CliRunner

    from faraday_compute.cli import app
    from faraday_compute.managed_models import ManagedRunCreate, ManagedRunOptions

    runs, _, cloud, _ = aws_managed
    body = {**upload(), "evidence_kind": "synthetic"}
    with client_for(settings) as client:
        client.app.state.managed_runs = runs
        dataset = client.post(upload_path, json=body).json()["dataset"]["id"]
        body["rows"][0]["answer"] = "changed"
        other = client.post(upload_path, json=body).json()["dataset"]["id"]
    assert other != dataset

    def publish(source):
        quote = runs.prepare(ManagedRunOptions(name="orders", dataset=source, method="sft"))
        key = runs.submit(ManagedRunCreate.model_validate(quote["request"]), "tester")["id"]
        finish_export(runs, output, key)
        return key

    older, newer, unrelated = publish(dataset), publish(dataset), publish(other)
    filters = {"dataset_id": dataset, "kind": "causal-lm"}
    with operator(settings) as api:
        assert api.get(URL, params={"dataset_id": dataset[:12]}).status_code == 422
        found = api.get(URL, params={**filters, "limit": 1}).json()
        assert found["filters"] == filters and [m["id"] for m in found["items"]] == [newer]
        assert found["next_cursor"]
        more = api.get(URL, params={**filters, "before": found["next_cursor"], "limit": 1}).json()
        assert [m["id"] for m in more["items"]] == [older] and more["next_cursor"] is None
        assert not api.get(URL, params={**filters, "query": unrelated}).json()["items"]

        async def check():
            async with stdio(api, settings) as client:
                result = await tool(client, "list_models", **filters)
                assert result["filters"] == filters
                assert [m["id"] for m in result["items"]] == [newer, older]
                await refused(client, "list_models", dataset_id=dataset[:8])

        asyncio.run(check())

    monkeypatch.setenv("FARADAY_DATA_DIR", str(runs.settings.data_dir))
    monkeypatch.setenv("FARADAY_TENANT", runs.settings.tenant)
    monkeypatch.delenv("FARADAY_MANAGED_PROFILE", raising=False)
    cli = CliRunner().invoke(app, ["managed", "models", "--dataset-id", other])
    assert cli.exit_code == 0, cli.output
    assert [m["id"] for m in json.loads(cli.output)["items"]] == [unrelated]

    def withdrawn(*args, **kwargs):
        raise Conflict("Source withdrawn")

    monkeypatch.setattr(runs, "artifact_access", withdrawn)
    hidden = ModelInventory(runs).list(filters=ModelFilters(dataset_id=dataset), limit=1)
    assert not hidden["items"] and not hidden["errors"] and hidden["next_cursor"] is None
    assert not runs.inference.requests() and not cloud.calls


def test_mcp_requires_the_selected_dataset_even_when_the_filter_is_echoed(aws_managed, output):
    from types import SimpleNamespace
    from unittest.mock import AsyncMock

    import pytest

    from faraday_compute.mcp.operator import Problem
    from faraday_compute.mcp.serving import Inventory, list_models

    runs, _, _, request = aws_managed
    key, _, _ = saved_model((runs, request), output)
    model = ModelInventory(runs).get(key)
    filters = {"dataset_id": request.source.id}
    for source in (
        {"kind": "datasets", "id": "0" * 64},
        {"kind": "environments", "id": request.source.id},
    ):
        page = {"items": [{**model, "source": source}], "errors": [], "filters": filters}
        op = SimpleNamespace(request=AsyncMock(return_value=page))
        with pytest.raises(Problem, match="dataset changed"):
            asyncio.run(list_models(op, Inventory(**filters)))


def test_training_limits_skip_missing_or_invalid_records():
    from faraday_compute.model_inventory import training_limits

    assert training_limits({}) == {}
    assert training_limits({"max_length": 50000, "sample_every_steps": True}) == {}
    assert training_limits({"max_length": 512, "sample_every_steps": 8, "ignored": "other"}) == {
        "max_length": 512,
        "sample_every_steps": 8,
    }
