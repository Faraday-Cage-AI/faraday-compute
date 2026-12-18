"""The read-only catalog and the approved MCP save share Studio's draft contract."""

import asyncio
import json

import httpx
from fastapi.testclient import TestClient
from test_improvement import aws_workspace as aws_workspace
from test_improvement import workspace as workspace

from faraday_compute.api import create_app
from faraday_compute.improvement.api import Improvements
from faraday_compute.mcp.operator import Operator
from faraday_compute.mcp.server import call


def test_options_are_scoped_and_omit_paths_and_ambiguous_profiles(settings, workspace):
    drafts, req, profile, profiles = workspace
    source = drafts.get(req.draft_id)["source"]["id"]
    route = "/v1/improvements/draft-options"
    listing = "/v1/training-drafts"
    query = {"source_id": source}
    with TestClient(create_app(settings), raise_server_exceptions=False) as client:
        assert client.get(route, params=query).status_code == 401
        client.headers["Authorization"] = f"Bearer {settings.token}"
        response = client.get(route, params=query)
        assert response.status_code == 200 and response.headers["cache-control"] == "no-store"
        assert "private-canary" not in response.text
        options = response.json()
        assert [x["model_choice"] for x in options["choices"]] == ["tiny"]
        assert options["test_count"] == 54 and options["dev_groups"] > 1
        row = client.get(listing).json()["items"][0]
        assert row["improvement_target"] == "local"
        assert "source" not in row and "policies" not in json.dumps(row)
        assert "improvement_target" not in drafts.get(req.draft_id)
        assert client.get(route, params={**query, "method": "grpo_env"}).status_code == 409
        assert client.get(route, params={**query, "path": "/private-canary"}).status_code == 422
        assert client.get(route, params={"source_id": "1" * 64}).status_code == 404
        profiles.write_text(
            json.dumps(
                [
                    profile,
                    {**profile, "source_id": source},
                    {**profile, "model_choice": "other", "tenant": "other"},
                    {**profile, "model_choice": "another", "project": "another"},
                    {**profile, "model_choice": "hidden", "source_id": "b" * 64},
                    {**profile, "model_choice": "/private-canary"},
                ]
            )
        )
        assert client.get(route, params=query).json()["choices"] == []
        assert "improvement_target" not in client.get(listing).json()["items"][0]
        profiles.write_text("bad config")
        assert client.get(route, params=query).status_code == 409
        assert client.get(listing).json()["items"][0]["digest"] == req.draft_digest


def test_mcp_from_approved_data_to_exact_draft_without_compute(settings, workspace):
    drafts, req, profile, profiles = workspace
    params = dict(name="approved-stock", source_id=drafts.get(req.draft_id)["source"]["id"])
    preview, save = "preview_improvement_draft", "save_improvement_draft"

    async def exercise():
        op = Operator(
            "http://127.0.0.1",
            settings.token,
            "home",
            transport=httpx.ASGITransport(app=create_app(settings)),
        )
        async with op.http:
            profiles.write_text("[]")
            empty = await call(op, preview, params)
            assert empty.structured_content["next"] == "configure_local_profile"
            profiles.write_text(json.dumps([profile, {**profile, "model_choice": "org/model"}]))
            many = await call(op, preview, params)
            assert many.structured_content["next"] == "choose_model"
            assert "review_id" not in many.structured_content
            assert "private-canary" not in many.content[0].text
            chosen = dict(params, model_choice="tiny")
            for patch in (
                {"max_steps": 5},
                {"max_steps": True},
                {"model_choice": "/private-canary"},
            ):
                response = await call(op, preview, {**chosen, **patch})
                assert response.is_error and "private-canary" not in response.content[0].text
            proposal = (await call(op, preview, chosen)).structured_content
            identifier = proposal["draft"]["id"]
            assert proposal["draft"]["spec"]["max_steps"] == 4
            args = dict(
                review_id=proposal["review_id"], approved_digest=proposal["digest"], approved=True
            )
            for patch in (
                {"approved": False},
                {"approved": "true"},
                {"approved_digest": "c" * 64},
                {"name": "changed"},
            ):
                assert (await call(op, save, {**args, **patch})).is_error
            profiles.write_text(json.dumps([{**profile, "batch_size": 2}]))
            assert (await call(op, save, args)).is_error
            assert len(drafts.list()["items"]) == 1
            profiles.write_text(json.dumps([profile]))
            original = op.request

            async def changing(route, *args, **kwargs):
                response = await original(route, *args, **kwargs)
                if route.startswith("improvements/draft-options?"):
                    response["test_count"] += 1
                return response

            op.request = changing
            assert (await call(op, save, args)).is_error
            assert len(drafts.list()["items"]) == 1
            op.request = original
            result = await call(op, save, args)
            assert not result.is_error
            saved = result.structured_content
            assert saved["draft_id"] == identifier
            assert saved["draft_digest"] == drafts.get(identifier)["digest"]
            assert (await call(op, save, args)).is_error
            assert len(drafts.list()["items"]) == 2
            catalog = (await call(op, "improvement_drafts", {})).structured_content
            assert catalog["items"][0]["draft_digest"] == saved["draft_digest"]
            check = await call(
                op,
                "preview_improvement",
                dict(draft_id=identifier, draft_digest=saved["draft_digest"]),
            )
            assert not check.is_error
            assert not Improvements(drafts).root.exists()

    asyncio.run(exercise())


def test_new_drafts_cannot_clone_a_pinned_aws_preset(settings, aws_workspace):
    drafts, req, profile, path = aws_workspace
    with TestClient(create_app(settings)) as client:
        client.headers["Authorization"] = f"Bearer {settings.token}"
        query = {"source_id": profile["source_id"]}
        response = client.get("/v1/improvements/draft-options", params=query)
        assert response.json()["choices"] == []
        assert "function_arn" not in response.text
        item = client.get("/v1/training-drafts").json()["items"][0]
        assert item["digest"] == req.draft_digest and item["improvement_target"] == "aws"
        profile["aws"]["preset"]["draft_digest"] = "a" * 64
        path.write_text(json.dumps([profile]))
        assert "improvement_target" not in client.get("/v1/training-drafts").json()["items"][0]
        assert not client.get("/v1/improvements").json()["items"]
