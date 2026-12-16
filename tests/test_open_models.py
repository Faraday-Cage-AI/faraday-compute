"""Discovery is not registration or inference. Exercise the same host, API and MCP contracts."""

import asyncio
import json

import pytest
from fastapi.testclient import TestClient
from pydantic import ValidationError
from test_inference import config
from test_inference import wire as wire
from test_inference_credentials import policy
from test_managed_runs import profile
from test_workspace_mcp import approval, operator, refused, stdio, tool
from typer.testing import CliRunner

from faraday_compute.api import create_app
from faraday_compute.cli import app
from faraday_compute.inference import InferenceService
from faraday_compute.inference_models import InferenceEndpoint
from faraday_compute.inference_setups import SetupCreate, SetupReview
from faraday_compute.open_models import HOSTED, Search, repository, search

INKLING = "thinkingmachines/Inkling"
PRIVATE = "example-lab/My_Model.v2"
FIND = "/v1/inference/open-models/search"


def draft(model, *args):
    return CliRunner().invoke(
        app,
        [
            "inference",
            "setup",
            "from-model",
            model,
            "--name",
            "reviewed-chat",
            "--revision",
            "reviewed-v1",
            "--data-policy-ref",
            "synthetic",
            *args,
        ],
    )


def test_each_preset_builds_an_explicit_configuration():
    seen = set()
    for model, providers in HOSTED.items():
        assert repository.validate_python(model) == model
        for provider, remote in providers.items():
            options = ["--provider", provider]
            if provider == "bedrock":
                options.extend(["--region", "us-east-1", "--aws-account", "123456789012"])
            response = draft(model, *options)
            assert response.exit_code == 0, response.output
            endpoint = InferenceEndpoint.model_validate_json(response.output)
            assert endpoint.model == remote and endpoint.provider == provider
            assert (provider, remote) not in seen
            seen.add((provider, remote))
            if provider == "bedrock":
                assert endpoint.aws.bedrock_api == "converse" and not endpoint.api_key_env
            else:
                assert endpoint.api_key_env == "FIREWORKS_API_KEY"
    assert ("fireworks", "accounts/fireworks/models/inkling") in seen
    assert draft(INKLING, "--provider", "bedrock").exit_code
    assert draft(INKLING + "-Small", "--provider", "fireworks").exit_code
    assert draft(PRIVATE).exit_code
    assert draft(PRIVATE, "--base-url", "http://example.test/v1").exit_code
    assert draft(PRIVATE, "--base-url", "https://example.test/v1").exit_code == 0
    assert draft(PRIVATE, "--base-url", "http://me:secret@example.test/v1").exit_code


def test_exact_selection_and_old_profile_digest(settings):
    p = profile(settings)
    original = p.model_dump(mode="json")
    assert "repository" not in original["models"][0]
    model = original["models"][0]
    catalog = dict(
        available=True, models=[model], training_options=[{"method": "sft", "models": ["tiny"]}]
    )
    # A similar local name, model size or license URL never proves training support.
    assert not search(Search(query=INKLING), [], catalog).items[0].training
    m = profile(settings, models=[dict(model, repository=INKLING)]).models[0]
    catalog["models"] = [m.model_dump(mode="json")]
    rows = search(Search(query="inkling", limit=1), [], catalog)
    assert rows.next_offset == 1 and rows.items[0].training[0].sha256 == "a" * 64
    assert "sft" in rows.items[0].training[0].methods
    small = search(Search(query=INKLING + "-Small"), [], catalog).items
    assert len(small) == 1 and not small[0].training
    wrong_case = search(Search(query=INKLING.lower()), [], catalog).items
    assert wrong_case[0].source == "unlisted" and not wrong_case[0].training
    for name in [
        "../model",
        "https://example.com/model",
        "owner/../../repo",
        "owner/model?token=x",
        "owner/repo.git",
        "owner/repo@rev",
        "a//b",
        "a/hello..world",
    ]:
        with pytest.raises(ValidationError):
            Search(query=name)


def test_training_requires_an_enabled_method_for_that_snapshot(settings):
    model = profile(settings).models[0].model_dump(mode="json")
    model.update(repository=INKLING, methods=["sft", "sft_env", "grpo_env"])
    catalog = dict(available=True, models=[model])
    query = Search(query=INKLING)
    assert search(query, [], catalog).items[0].training == []
    catalog["training_options"] = [{"method": "grpo_env", "models": ["someone-else"]}]
    assert search(query, [], catalog).items[0].training == []
    catalog["training_options"].append({"method": "sft", "models": ["tiny"]})
    (snapshot,) = search(query, [], catalog).items[0].training
    assert snapshot.methods == ["sft"]


def test_unlisted_setup_through_real_stdio(settings, wire):
    response = draft(
        PRIVATE,
        "--base-url",
        wire["url"],
        "--api-key-env",
        "INFERENCE_TEST_KEY",
        "--budget",
        "fixture-budget",
    )
    assert response.exit_code == 0, response.output
    service = InferenceService(settings)
    saved = service.setups.create(SetupCreate(config=json.loads(response.output)))
    assert not service.endpoints()
    review = SetupReview(expected_digest=saved["digest"])
    service.setups.apply(saved["id"], review, approve=True)
    service.close()

    async def exercise():
        async with stdio(api, settings) as client:
            await refused(client, "find_open_models", query="https://untrusted.invalid/canary")
            await refused(client, "find_open_models", base_url="http://canary")
            result = await tool(client, "find_open_models", query=PRIVATE)
            assert result["provider_checked"] is False and result["training_available"] is False
            assert "INFERENCE_TEST_KEY" not in str(result) and wire["url"] not in str(result)
            card = result["items"][0]
            assert card["repository"] == PRIVATE and card["source"] == "workspace"
            assert card["training"] == [] and card["endpoints"][0]["state"] == "configured"
            name = card["endpoints"][0]["name"]
            quote = await tool(
                client, "quote_inference", model=name, prompts=["test"], max_tokens=8
            )
            assert not wire["requests"]
            response = await tool(client, "start_inference", **approval(quote))
            assert response["items"][0]["output"] == "private-answer-canary"
            assert len(wire["requests"]) == 1 and wire["requests"][0][1]["model"] == PRIVATE

    with operator(settings) as api:
        asyncio.run(exercise())


def test_catalog_is_scoped_and_not_a_grant(settings, wire, monkeypatch):
    service = InferenceService(settings)
    service.register(config(wire, model=INKLING))
    app_policy = policy(service)
    service.close()
    with TestClient(
        create_app(settings), headers={"Authorization": "Bearer " + settings.token}
    ) as api:

        def find():
            return api.post(FIND, json={"query": INKLING}).json()["items"][0]

        row = find()
        assert row["endpoints"][0]["state"] == "configured"
        assert row["routes"][0]["model"] == "accounts/fireworks/models/inkling"
        assert "test-model" in str(api.get("/v1/models").json())
        assert "Inkling-Small" not in str(api.get("/v1/models").json())
        monkeypatch.delenv("INFERENCE_TEST_KEY")
        assert find()["endpoints"][0]["state"] == "credentials_missing"
        assert (
            api.post(FIND, json={"query": "owner/model", "provider": "custom"}).status_code == 422
        )
        assert not wire["requests"]
        token = api.post("/v1/inference/credentials", json=app_policy).json()["token"]
        api.headers["Authorization"] = "Bearer " + token
        assert api.post(FIND, json={}).status_code == 403
