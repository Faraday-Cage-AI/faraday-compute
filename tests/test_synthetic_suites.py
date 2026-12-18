import json
from dataclasses import replace
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient
from test_inference import config
from test_inference import wire as _wire

from faraday_compute.api import create_app
from faraday_compute.inference import InferenceService

wire = _wire
BASE = "/v1/data/synthetic-examples"
RECIPE = dict(task="compare", left="Stock", right="Demand", yes="ship", no="hold")


def client(settings):
    return TestClient(create_app(settings), headers={"Authorization": "Bearer " + settings.token})


def suite(rows):
    return dict(
        name="stock-test",
        project="workspace",
        approved_by="reviewer",
        rights_ref="fixture",
        principals=["test"],
        evidence_kind="synthetic",
        approved_for_training_and_evaluation=True,
        approve_retained_copy=True,
        rows=rows,
    )


def test_generation_is_exact_and_reviewable(settings):
    with client(settings) as api:
        for n in [2, 1001, 3.5, True, "20"]:
            assert api.post(BASE, json={**RECIPE, "count": n}).status_code == 422
        for changes in (
            {"left": "Demand"},
            {"yes": "Hold"},
            {"left": "some@example.com"},
            {"edge_percent": 101},
            {"right": "\nBearer credential"},
        ):
            assert api.post(BASE, json={**RECIPE, **changes}).status_code == 422
        spec = {**RECIPE, "count": 1000, "pairs": True, "edge_percent": 37}
        result = api.post(BASE, json=spec).json()
        assert result == api.post(BASE, json=spec).json()
        assert result["count"] == 1000 and result["edge_cases"] == 370
        assert result["labels"] == {"hold": 500, "ship": 500}
        assert result["model_requests"] == 0
        rows = result["rows"]
        assert len({r["group"] for r in rows}) == len({r["prompt"] for r in rows}) == 1000
        assert all(row["answer"] != row["rejected"] for row in rows)
        assert api.post(BASE, json={**spec, "seed": 2}).json()["rows"] != rows
        assert api.get("/v1/data/workspace").json()["artifacts"] == []
        assert api.get("/v1/inference/requests").json() == []
        assert (
            api.post(
                "/v1/data/eval-suites", json={**suite(rows), "approve_retained_copy": False}
            ).status_code
            == 422
        )
        assert api.get("/v1/data/workspace").json()["artifacts"] == []


def test_append_preserves_rows_and_total_distribution(settings):
    with client(settings) as api:
        spec = {**RECIPE, "pairs": True, "edge_percent": 33}
        whole = api.post(BASE, json={**spec, "count": 127}).json()
        pages = [
            api.post(BASE, json={**spec, "count": n, "offset": offset}).json()
            for offset, n in ((0, 60), (60, 1), (61, 66))
        ]
        assert [row for page in pages for row in page["rows"]] == whole["rows"]
        assert sum(p["edge_cases"] for p in pages) == whole["edge_cases"] == 42
        last = api.post(BASE, json={**spec, "count": 1000, "offset": 9000}).json()
        assert last["rows"][-1]["row"] == 10000
        assert {r["group"] for r in last["rows"]}.isdisjoint(r["group"] for r in whole["rows"])
        for offset in (-1, True, 9998):
            assert api.post(BASE, json={**spec, "count": 3, "offset": offset}).status_code == 422


@pytest.mark.parametrize("task", ["difference", "compare", "extract"])
def test_isolated_auto_evals(settings, task):
    with client(settings) as api:
        ident = api.post("/v1/workspaces", json={"name": "eval lab"}).json()["id"]
        prefix = "/w/" + ident
        spec = {
            **RECIPE,
            "task": task,
            "count": 60,
            "edge_percent": 100,
            "pairs": task == "compare",
        }
        preview = api.post(prefix + BASE, json=spec).json()
        result = api.post(prefix + "/v1/data/eval-suites", json=suite(preview["rows"]))
        assert result.status_code == 201, result.text
        report = result.json()["evaluation"]
        assert report["metric"] == preview["metric"] and report["model_requests"] == 0
        assert report["controls"]["wrong_rejected"] == report["counts"]["dev"] > 0
        assert sum(report["counts"].values()) == 60 and min(report["counts"].values()) > 0
        assert report["environment_id"] in api.get(prefix + "/v1/environments").text
        assert api.get("/v1/data/workspace").json()["artifacts"] == []
        assert report["environment_id"] not in api.get("/v1/environments").text
        assert api.get(prefix + "/v1/inference/requests").json() == []


@pytest.mark.parametrize("edge_percent", [0, 37, 100])
def test_order_release_is_reproducible_and_replays_the_real_input_format(settings, edge_percent):
    from string import ascii_uppercase

    from faraday_compute.local_lora.orders import identity, require_order

    spec = dict(task="order_release", count=96, edge_percent=edge_percent, pairs=True, seed=9)
    with client(settings) as api:
        data = api.post(BASE, json=spec).json()
        assert data["version"] == "order-release-v1"
        assert data["labels"] == {"ship": 24, "hold": 72}
        assert data["model_requests"] == 0
        rows = data["rows"]
        assert api.post(BASE, json={**spec, "count": 19}).json()["rows"] == rows[:19]
        assert api.post(BASE, json={**spec, "count": 77, "offset": 19}).json()["rows"] == rows[19:]
        assert len({r["group"] for r in rows}) == 96
        assert api.post(BASE, json={**spec, "seed": 10}).json()["rows"] != rows
        edges = 0
        for block in (rows[:48], rows[48:]):
            assert {require_order(r["prompt"]).qa for r in block} == set(ascii_uppercase)
            for row in block:
                assert row["group"] == identity(row["prompt"])
                order = require_order(row["prompt"])
                balance = order.stock - order.reserved - order.order
                if order.qa not in "AB":
                    assert balance >= 0
                edges += abs(balance) <= 1
                assert row["answer"] == ("ship" if order.qa in "AB" and balance >= 0 else "hold")
                assert {row["answer"], row["rejected"]} == {"ship", "hold"}
        assert edges == data["edge_cases"] == (96 * edge_percent + 50) // 100
        for bad in ({"yes": "allow"}, {"left": "changed"}, {"task": "compare"}):
            assert api.post(BASE, json={**spec, **bad}).status_code == 422


def check_generator_schema(schema):
    from jsonschema import Draft202012Validator

    validator = Draft202012Validator(schema)
    assert not any("default" in schema["properties"][field] for field in ("left", "right"))
    assert validator.is_valid({"task": "order_release"})
    assert not validator.is_valid({"task": "order_release", "left": "Changed"})
    for task in ("compare", "difference", "extract"):
        assert validator.is_valid({**RECIPE, "task": task})
        for fields in ({}, {"left": "Stock"}, {"right": "Demand"}):
            assert not validator.is_valid({"task": task, **fields})


def test_order_release_through_workspace_mcp_and_restart(settings):
    import asyncio

    from test_workspace_mcp import REVIEW, operator, refused, stdio, tool

    async def exercise(api):
        recipe = dict(task="order_release", seed=83, count=48, pairs=True)
        async with stdio(api, settings) as first:
            tools = (await first.list_tools()).tools
            check_generator_schema(
                next(t.input_schema for t in tools if t.name == "preview_synthetic")
            )
            preview = await tool(first, "preview_synthetic", **recipe)
            assert preview["groups"] == 48 and preview["model_requests"] == 0
        async with stdio(api, settings) as current:
            # A stopped client loses its pending review, never the reproducible recipe.
            await refused(current, "save_data", **REVIEW, preview_id=preview["preview_id"])
            second = await tool(current, "preview_synthetic", **recipe)
            assert preview["rows"] == second["rows"]
            key = second["preview_id"]
            page, rows = second, second["rows"][:]
            while page["next_offset"] is not None:
                page = await tool(current, "review_data", preview_id=key, offset=len(rows))
                rows.extend(page["rows"])
            assert rows == api.post(BASE, json=recipe).json()["rows"]
            saved = await tool(current, "save_data", preview_id=key, **REVIEW)
            evaluation = saved["evaluation"]
            assert sum(evaluation["counts"].values()) == 48
            assert evaluation["controls"]["wrong_rejected"] == evaluation["counts"]["dev"] > 0
            assert evaluation["model_requests"] == 0
            await refused(current, "save_data", preview_id=key, **REVIEW)

    with operator(settings) as api:
        schema = api.get("/openapi.json").json()["components"]["schemas"]["SyntheticExamples"]
        check_generator_schema(schema)
        asyncio.run(exercise(api))


def test_harbor_build_from_generated_rows(settings):
    pytest.importorskip("harbor")
    with client(replace(settings, workflow_engine="harbor")) as api:
        data = api.post(BASE, json={**RECIPE, "count": 60}).json()
        result = api.post("/v1/data/eval-suites", json=suite(data["rows"]))
        assert result.status_code == 201, result.text
        report = result.json()["evaluation"]
        assert report["harbor"]["checked"] == min(3, report["counts"]["dev"])
        assert report["engine"] == "harbor" and report["model_requests"] == 0


def test_one_approved_draft_pins_budget_and_rejects_invalid_model_output(settings, wire):
    service = InferenceService(settings)
    endpoint = service.register(config(wire))
    service.close()
    spec = dict(
        model="test-model",
        request_id=str(uuid4()),
        endpoint_digest=endpoint["digest"],
        budget_digest=endpoint["budget"]["digest"],
        approve_one_request=True,
        brief="Ship when stock covers demand",
    )
    draft = BASE + "/draft"
    with client(settings) as api:
        assert api.post(draft, json={**spec, "approve_one_request": False}).status_code == 422
        assert api.post(draft, json={**spec, "brief": "person@example.com"}).status_code == 422
        assert api.post(draft, json={**spec, "budget_digest": "0" * 64}).status_code == 409
        assert not wire["requests"]
        wire["payload"] = {
            "choices": [{"message": {"content": json.dumps(RECIPE)}, "finish_reason": "stop"}],
            "usage": wire["usage"],
        }
        first = api.post(draft, json=spec)
        assert first.status_code == 200, first.text
        assert first.json()["recipe"] == RECIPE and first.json()["model_requests"] == 1
        assert api.post(draft, json=spec).status_code >= 400
        assert len(wire["requests"]) == 1
        wire.pop("payload")
        res = api.post(draft, json={**spec, "request_id": str(uuid4())})
        assert res.status_code == 422 and "private-answer" not in res.text
        assert len(wire["requests"]) == 2
        assert api.get("/v1/data/workspace").json()["artifacts"] == []


def test_saved_upload_can_grow_without_compute_or_holdout_changes(settings):
    with client(settings) as api:
        rows = api.post(BASE, json={**RECIPE, "count": 40}).json()["rows"]
        parent = api.post(
            "/v1/data/eval-suites", json={**suite(rows), "evidence_kind": "customer"}
        ).json()["dataset"]
        url = "/v1/data/datasets/" + parent["id"] + "/training-variants"
        spec = {"recipe": "format-v1", "limit": 5}
        choices = api.post(url + "/preview", json=spec).json()["variants"]
        assert len(choices) == 5
        approval = {
            **spec,
            "selected": [v["id"] for v in choices],
            "approved_by": "reviewer",
            "approved_for_training": True,
        }
        assert api.post(url, json={**approval, "limit": 4}).status_code == 409
        child = api.post(url, json=approval).json()["dataset"]
        assert child["counts"]["train"] == parent["counts"]["train"] + 5
        for split in ("dev.eval.jsonl", "test.eval.jsonl"):
            assert child["files"][split] == parent["files"][split]
        assert (
            api.post(
                "/v1/data/datasets/" + child["id"] + "/benchmark-plan",
                json={"approve_retained_copy": True},
            ).status_code
            == 200
        )
        api.app.state.synthetic_only = True
        assert api.post(url + "/preview", json=spec).status_code == 409
        assert api.post(url, json=approval).status_code == 409
        assert (
            api.post(
                "/v1/data/eval-suites", json={**suite(rows), "evidence_kind": "customer"}
            ).status_code
            == 409
        )


def test_local_qualification_allows_only_reviewed_synthetic_project(settings):
    from test_managed_runs import create_budget, profile

    configured = profile(settings)
    path = settings.data_dir / "qualification.json"
    path.write_text(configured.model_dump_json())
    create_budget(settings).close()
    with client(replace(settings, managed_profile=path)) as api:
        assert api.get("/v1/data/workspace").json()["synthetic_only"]
        rows = api.post(BASE, json={**RECIPE, "count": 60}).json()["rows"]
        body = suite(rows)
        url = "/v1/data/eval-suites"
        assert api.post(url, json=body).status_code == 409
        body["project"] = configured.project
        customer = {**body, "evidence_kind": "customer"}
        assert api.post(url, json=customer).status_code == 409
        space = api.post("/v1/workspaces", json={"name": "No paid compute"}).json()["id"]
        assert (
            api.post(f"/w/{space}" + url, json={**customer, "project": "workspace"}).status_code
            == 409
        )
        assert api.get("/v1/data/workspace").json()["artifacts"] == []
        result = api.post(url, json=body)
        assert result.status_code == 201, result.text
        data = result.json()
        assert data["evaluation"]["counts"] == data["dataset"]["counts"]
        assert data["evaluation"]["model_requests"] == 0
        assert api.get("/v1/managed-runs").json()["items"] == []
        assert api.get(f"/w/{space}/v1/data/workspace").json()["artifacts"] == []
