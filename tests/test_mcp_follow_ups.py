"""Bounded, single-use support reviews via MCP. No provider calls."""

import asyncio
import json

import httpx
from test_workspace_mcp import REVIEW, operator, refused, stdio, tool

from faraday_compute.follow_ups import FollowUpRequest
from faraday_compute.mcp.operator import Operator
from faraday_compute.mcp.server import call


def test_stdio_support_review_save_subset_and_recheck_held_out_cases(settings):
    async def exercise():
        async with stdio(api, settings, workspace) as client:
            tools = {t.name: t for t in (await client.list_tools()).tools}
            assert tools["preview_follow_ups"].annotations.read_only_hint
            assert not tools["save_follow_ups"].annotations.read_only_hint
            cap = await tool(client, "capabilities")
            assert "save_follow_ups" in cap["requires_approval"]
            content = "id,question,answer\n" + "".join(
                f"case-{i},Can I change delivery {i}?,Original reply for delivery {i}\n"
                for i in range(40)
            )
            data = await tool(
                client,
                "preview_paste",
                format="csv",
                prompt_column="question",
                content=content,
                evidence_kind="synthetic",
            )
            saved = await tool(client, "save_data", **REVIEW, preview_id=data["preview_id"])
            parent = saved["dataset"]
            base = dict(dataset_id=parent["id"], evidence_kind="synthetic", limit=3)
            change = "I can only receive the delivery in the morning."
            before = await tool(client, "workspace")
            await refused(client, "preview_follow_ups", **base, situation="custom")
            sample = await tool(client, "preview_follow_ups", **base, situation="mixed")
            assert len({c["change"] for c in sample["cases"]}) == 3
            preview = await tool(
                client, "preview_follow_ups", **base, situation="custom", change=change
            )
            assert preview["workspace_id"] == workspace and preview["model_requests"] == 0
            assert preview["dataset_id"] == parent["id"] and len(preview["cases"]) == 3
            assert "Original reply" not in str(preview)
            for row in preview["cases"]:
                assert row["prompt"] == row["original"] + "\n\nFollow-up\n" + change
            reply = dict(
                id=preview["cases"][1]["id"],
                answer="I will check the available times.",
                model_assisted=True,
            )
            body = dict(
                preview_id=preview["preview_id"],
                change=change,
                approved_by="reviewer",
                approved_for_training=True,
                replies=[reply],
            )
            for patch in [
                {"approved_for_training": False},
                {"approved_for_training": 1},
                {"change": None},
                {"change": "A different message"},
                {"replies": [reply, reply]},
                {"replies": [dict(reply, id=sample["cases"][0]["id"])]},
                {"replies": [dict(reply, answer="canary@example.org")]},
                {"replies": [dict(reply, prompt="canary")]},
                {"dataset_id": parent["id"]},
            ]:
                await refused(client, "save_follow_ups", **(body | patch))
            assert await tool(client, "workspace") == before
            receipt = await tool(client, "save_follow_ups", **body)
            await refused(client, "save_follow_ups", **body)
            child = receipt["dataset"]
            assert child["id"] != parent["id"]
            assert child["counts"] == dict(parent["counts"], train=parent["counts"]["train"] + 1)
            assert child["training_variants"] == dict(
                source_dataset=parent["id"], recipe="follow-up-v1", added=1
            )
            assert receipt["holdout_sha256"] == preview["holdout_sha256"]
            assert receipt["model_requests"] == 0 and reply["answer"] not in str(receipt)
            check = await tool(client, "check_dataset", dataset_id=child["id"])
            assert check["dev_sha256"] == saved["evaluation"]["dev_sha256"]
            await refused(
                client,
                "preview_follow_ups",
                **(base | {"dataset_id": child["id"]}),
                situation="mixed",
            )
        assert not api.get("/v1/data/workspace").json()["artifacts"]
        assert not api.get(f"/w/{workspace}/v1/inference/requests").json()

    with operator(settings) as api:
        workspace = api.post("/v1/workspaces", json={"name": "Support preview"}).json()["id"]
        asyncio.run(exercise())


def test_customer_preview_requires_opt_in_and_pinned_profile_and_checks_receipt(settings):
    dataset = "1" * 64
    pin = "3" * 64
    spec = FollowUpRequest(evidence_kind="customer", situation="custom", change="canary change")
    row = dict(
        id="2" * 64,
        source_row=3,
        original="canary request",
        change=spec.change,
        prompt="canary request\n\nFollow-up\ncanary change",
    )
    result = dict(
        dataset=dataset,
        evidence_kind="customer",
        training_rows=6,
        max_additions=990,
        holdout_sha256={"dev": "a" * 64, "test": "b" * 64},
        cases=[row],
        model_requests=0,
    )
    calls = []

    def respond(request):
        if request.url.path.endswith("/session"):
            return httpx.Response(
                200, json=dict(method="operator_token", role="operator", tenant="demo")
            )
        calls.append(request)
        if request.url.path.endswith("/preview"):
            return httpx.Response(200, json={**result, "preview_digest": spec.digest(result)})
        return httpx.Response(
            201,
            json={
                "dataset": {
                    "id": "f" * 64,
                    "evidence_kind": "customer",
                    "counts": {"train": 7, "dev": 2, "test": 2},
                    "training_variants": {
                        "source_dataset": dataset,
                        "recipe": "follow-up-v1",
                        "added": 1,
                    },
                    "files": {"dev.eval.jsonl": "a" * 64, "test.eval.jsonl": "c" * 64},
                }
            },
        )

    async def exercise():
        op = Operator(
            "http://localhost", settings.token, "home", transport=httpx.MockTransport(respond)
        )
        args = dict(dataset_id=dataset, profile_sha256=pin, **spec.model_dump())
        name = "preview_follow_ups"
        async with op.http:
            assert (await call(op, name, args)).is_error
            assert not calls
            args["include_customer_examples"] = True
            for patch in [
                {"cases": [dict(row, answer="canary")]},
                {"cases": [dict(row, prompt="canary")]},
                {"evidence_kind": "synthetic"},
                {"dataset": "8" * 64},
                {"cases": [row, row]},
                {"model_requests": 1},
            ]:
                previous = result.copy()
                result.update(patch)
                denied = await call(op, name, args)
                assert denied.is_error and "canary" not in denied.content[0].text and not op.pending
                result.update(previous)
            preview = (await call(op, name, args)).structured_content
            assert preview["cases"] == [row] and "canary" not in str(op.pending)
            assert json.loads(calls[-1].content) == spec.model_dump()
            body = dict(
                preview_id=preview["preview_id"],
                approved_by="ops",
                approved_for_training=True,
                replies=[{"id": row["id"], "answer": "Reviewed reply"}],
                change=spec.change,
            )
            failed = await call(op, "save_follow_ups", body)
            assert failed.is_error and "holdout" in failed.content[0].text
            assert all(req.headers["X-Faraday-Profile-SHA256"] == pin for req in calls)
            assert json.loads(calls[-1].content)["preview_digest"] == preview["preview_digest"]
            assert not op.pending

    asyncio.run(exercise())
