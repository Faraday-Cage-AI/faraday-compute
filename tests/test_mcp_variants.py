"""Exercise a complete dataset revision over real MCP stdio with no compute or provider calls."""

import asyncio
import json

import httpx
from test_workspace_mcp import REVIEW, operator, refused, stdio, tool

from faraday_compute.mcp.operator import Operator
from faraday_compute.mcp.server import call
from faraday_compute.order_practice import order_decision


def test_stdio_review_variant_ids_save_once_and_recheck_split(settings):
    async def exercise():
        async with stdio(api, settings, workspace) as client:
            tools = {t.name: t for t in (await client.list_tools()).tools}
            assert tools["preview_training_variants"].annotations.read_only_hint
            assert not tools["save_training_variants"].annotations.read_only_hint
            cap = await tool(client, "capabilities")
            assert "save_training_variants" in cap["requires_approval"]
            data = await tool(client, "preview_synthetic", task="order_release", count=96)
            parent = await tool(client, "save_data", **REVIEW, preview_id=data["preview_id"])
            source = parent["dataset"]
            request = {"dataset_id": source["id"]}
            await refused(client, "preview_training_variants", **request, limit=21)
            before = await tool(client, "workspace")
            preview = await tool(client, "preview_training_variants", **request, limit=3)
            assert preview["workspace_id"] == workspace
            assert preview["dataset_id"] == source["id"]
            assert preview["recipe"] == "reservation-v1"
            assert preview["model_requests"] == 0
            assert len(preview["variants"]) == 3
            for row in preview["variants"]:
                assert row["answer"] == order_decision(row["prompt"])
                assert row["original_answer"] == order_decision(row["original"])
                assert row["answer"] != row["original_answer"]
            selected = [v["id"] for v in preview["variants"][:2]]
            body = dict(
                preview_id=preview["preview_id"],
                selected=selected,
                approved_for_training=True,
                approved_by="reviewer",
            )
            for patch in [
                {"approved_for_training": False},
                {"approved_for_training": 1},
                {"selected": selected * 2},
                {"selected": ["0" * 64]},
                {"approved_by": "password=canary"},
                {"recipe": "format-v1"},
                {"dataset_id": "1" * 64},
            ]:
                await refused(client, "save_training_variants", **(body | patch))
            assert before == await tool(client, "workspace")
            receipt = await tool(client, "save_training_variants", **body)
            await refused(client, "save_training_variants", **body)
            assert receipt["holdout_sha256"] == preview["holdout_sha256"]
            assert "path" not in str(receipt)
            child = receipt["dataset"]
            assert child["id"] != source["id"]
            assert child["training_variants"] == dict(
                source_dataset=source["id"], recipe="reservation-v1", added=len(selected)
            )
            assert child["counts"] == dict(source["counts"], train=source["counts"]["train"] + 2)
            check = await tool(client, "check_dataset", dataset_id=child["id"])
            assert check["model_requests"] == 0
            assert check["dev_sha256"] == parent["evaluation"]["dev_sha256"]
            await refused(client, "preview_training_variants", dataset_id=child["id"])

            # The built-in numeric generator emits real JSON integers, not strings.
            bare = await tool(
                client,
                "preview_synthetic",
                task="compare",
                left="Available",
                right="Requested",
                count=96,
                edge_percent=50,
                input_format="json",
            )
            table = await tool(client, "save_data", **REVIEW, preview_id=bare["preview_id"])
            numeric = await tool(
                client, "preview_training_variants", dataset_id=table["dataset"]["id"]
            )
            assert numeric["recipe"] == "boundary-v1" and numeric["rule"]["left"] == "Available"
            assert len(numeric["variants"]) == 10
            for row in numeric["variants"]:
                data = json.loads(row["prompt"])
                assert all(type(v) is int for v in data.values())
                assert row["answer"] == (
                    "ship" if data["Available"] >= data["Requested"] else "hold"
                )
                assert row["answer"] != row["original_answer"]
        async with stdio(api, settings, workspace) as fresh:
            await refused(fresh, "save_training_variants", **body)
        assert not api.get("/v1/data/workspace").json()["artifacts"]
        assert not api.get(f"/w/{workspace}/v1/inference/requests").json()

    with operator(settings) as api:
        workspace = api.post("/v1/workspaces", json={"name": "Synthetic orders"}).json()["id"]
        asyncio.run(exercise())


def test_preview_rejects_wrong_dataset_or_private_input_and_checks_save_receipt(settings):
    dataset_id = "1" * 64
    row = dict(
        id="2" * 64,
        source_row=3,
        original="canary",
        original_answer="answer",
        prompt='{"request":"canary"}',
        answer="answer",
    )
    result = dict(
        dataset=dataset_id,
        evidence_kind="customer",
        recipe="format-v1",
        training_rows=7,
        max_additions=990,
        holdout_sha256={"dev": "a" * 64, "test": "b" * 64},
        variants=[row],
    )
    writes = []
    preview_status = 200

    def respond(request):
        path = request.url.path
        if path.endswith("/session"):
            data = dict(method="operator_token", role="operator", tenant="demo")
        elif path.endswith("/preview"):
            assert json.loads(request.content) == {"limit": 10, "recipe": "auto"}
            return httpx.Response(preview_status, json=result)
        else:
            body = json.loads(request.content)
            writes.append(body)
            data = {
                "dataset": {
                    "id": "3" * 64,
                    "evidence_kind": "customer",
                    "counts": {"train": 8, "dev": 2, "test": 1},
                    "training_variants": {
                        "source_dataset": dataset_id,
                        "recipe": "format-v1",
                        "added": 1,
                    },
                    "files": {"dev.eval.jsonl": "a" * 64, "test.eval.jsonl": "f" * 64},
                }
            }
        return httpx.Response(200, json=data)

    async def exercise():
        nonlocal preview_status
        op = Operator(
            "http://localhost", settings.token, "home", transport=httpx.MockTransport(respond)
        )
        request = dict(dataset_id=dataset_id)
        async with op.http:
            name = "preview_training_variants"
            # Even malformed payloads and HTTP conflict responses must not echo the
            # original examples, source ID or variant IDs into the MCP error.
            for status, kind in [(200, "customer"), (200, None), (409, "customer")]:
                preview_status = status
                result["evidence_kind"] = kind
                denied = await call(op, name, request)
                assert denied.is_error and not denied.structured_content
                assert not any(
                    secret in denied.content[0].text for secret in ("canary", dataset_id, row["id"])
                )
                assert not op.pending
            preview_status = 200
            request["include_customer_examples"] = True
            for changes in [
                {"dataset": "3" * 64},
                {"recipe": "reference-v1"},
                {"variants": [row, row]},
                {"variants": [dict(row, prompt="person@example.org")]},
                {"variants": [dict(row, answer="password=canary")]},
            ]:
                prior = dict(result)
                result.update(changes)
                failed = await call(op, name, request)
                assert failed.is_error and "canary" not in failed.content[0].text
                result.update(prior)
            assert not op.pending
            ok = await call(op, name, request)
            assert not ok.is_error and "canary" in ok.content[0].text
            assert "canary" not in str(op.pending)
            body = dict(
                preview_id=ok.structured_content["preview_id"],
                selected=[row["id"]],
                approved_for_training=True,
                approved_by="reviewer",
            )
            # An unverifiable write is consumed too. No automatic or manual retry of this preview.
            for _ in range(2):
                refused = await call(op, "save_training_variants", body)
                assert refused.is_error and not refused.structured_content
            assert len(writes) == 1 and writes[0]["recipe"] == "format-v1"
            assert not op.pending

    asyncio.run(exercise())
