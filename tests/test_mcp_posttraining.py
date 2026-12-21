"""Exercise the whole synthetic workspace through an actual stdio client on a CPU."""

import asyncio
import csv
import hashlib
import io
import json
import secrets
import time

import httpx
from test_trained_serving import http_server
from test_workspace_mcp import REVIEW, approval, operator, refused, stdio, tool

from faraday_compute.improvement.api import Improvements
from faraday_compute.improvement.contracts import Profile
from faraday_compute.improvement.demo import tiny_model
from faraday_compute.inference import InferenceService
from faraday_compute.inference_budget import InferenceBudget
from faraday_compute.inference_models import InferenceEndpoint
from faraday_compute.trained_serving import ServingLimits, TrainedModel, serving_app
from faraday_compute.training_artifact import TrainingBinding, verify_recommendation
from faraday_compute.training_drafts import TrainingDrafts


def stock_csv():
    text = io.StringIO()
    writer = csv.writer(text)
    writer.writerow(["lot", "ask", "approved", "notes"])
    approved = []
    for i in range(96):
        for level, answer in (("low", "hold"), ("full", "ship")):
            lot = f"lot-{i}"
            prompt = f"{lot} {level}"
            approved.append((lot, prompt, answer))
            writer.writerow([lot, f"   {prompt}  ", answer, "do-not-retain"])
    writer.writerow(["lot-0", "lot-0 low", "hold", "duplicate"])
    writer.writerow(["lot-201", "not enough", "", "missing answer"])
    writer.writerow(["lot-301", "ambiguous low", "hold", "conflict"])
    writer.writerow(["lot-301", "AMBIGUOUS low", "ship", "conflict"])
    return text.getvalue(), approved


async def save_examples(call):
    data, approved = stock_csv()
    preview = await call(
        "preview_paste",
        format="csv",
        content=data,
        evidence_kind="synthetic",
        clean=True,
        group_column="lot",
        prompt_column="ask",
        answer_column="approved",
    )
    assert preview["excluded_records"] == {
        "duplicate": [193],
        "incomplete": [194],
        "conflicting": [195, 196],
    }
    assert preview["count"] == 192 and preview["groups"] == 96
    page = preview
    rows = page["rows"][:]
    while page["next_offset"] is not None:
        assert 0 < page["next_offset"] == len(rows) < len(approved)
        page = await call(
            "review_data", preview_id=preview["preview_id"], offset=page["next_offset"], limit=20
        )
        assert page["rows"]
        rows.extend(page["rows"])
    assert "do-not-retain" not in json.dumps(rows)
    for row, (lot, prompt, answer) in zip(rows, approved, strict=True):
        assert row["prompt"] == prompt and row["answer"] == answer
        assert row["group"] == hashlib.sha256(("faraday-upload-v1\0" + lot).encode()).hexdigest()
    result = await call("save_data", preview_id=preview["preview_id"], **REVIEW)
    print(f"Reviewed {len(rows)} synthetic rows in {preview['groups']} groups.")
    return result["dataset"]["id"]


async def train_and_test(call, source, record_testsuite_property):
    proposal = await call("preview_improvement_draft", name="lot-stock", source_id=source)
    assert proposal["draft"]["model"]["model_choice"] == "tiny-stock"
    assert proposal["draft"]["source"]["evidence_kind"] == "synthetic"
    assert not (await call("improvement_drafts"))["items"]
    saved = await call(
        "save_improvement_draft",
        review_id=proposal["review_id"],
        approved_digest=proposal["digest"],
        approved=True,
    )
    preview = await call(
        "preview_improvement",
        draft_id=saved["draft_id"],
        draft_digest=saved["draft_digest"],
        trials=3,
        min_accuracy_pct=80,
    )
    plan = preview["plan"]
    key = plan["run_id"]
    assert plan["source_id"] == source and plan["method"] == "sft"
    assert not plan.get("aws") and plan["evidence_kind"] == "synthetic"
    assert plan["steps_per_trial"] == 40 and plan["trials"] == 3
    assert plan["train_count"] + plan["search_count"] + plan["confirmation_count"] == 160
    run = await call(
        "start_improvement", review_id=preview["review_id"], approved_run_id=key, approved=True
    )
    async with asyncio.timeout(200):
        while run["state"] == "running":
            await asyncio.sleep(0.25)
            run = await call("improvement_status", run_id=key)
    assert run["state"] == "recommended" and run["confirmation"]["regressions"] == 0
    assert (await call("final_test_status", run_id=key))["test"] is None
    review = await call("preview_final_test", run_id=key)
    reserved = review["plan"]
    assert reserved["cases"] == 32 and reserved["evidence_kind"] == "synthetic"
    assert reserved["artifact_sha256"] == run["artifact_sha256"]
    assert reserved["source_id"] == source and reserved["trial"] == run["recommended_trial"]
    await call(
        "start_final_test",
        review_id=review["review_id"],
        approved_test_id=review["test_id"],
        approved=True,
    )
    async with asyncio.timeout(200):
        while True:
            final = (await call("final_test_status", run_id=key))["test"]
            if final["state"] != "running":
                break
            await asyncio.sleep(0.25)
    assert final["plan"] == reserved
    assert final["state"] == "completed" and final["decision"] == "improved"
    assert final["regressions"] == 0
    record_testsuite_property(
        "synthetic-stock-test",
        f"Final test on 32 cases. Base {final['baseline']['correct']}, "
        f"checkpoint {final['candidate']['correct']}, regressions {final['regressions']}.",
    )
    return reserved


async def predict_in_workspace(call, client, plan, target):
    args = dict(
        run_id=plan["run_id"],
        evidence_kind="synthetic",
        examples=[{"prompt": "lot-999 low"}, {"prompt": "lot-999 full"}],
    )
    preview = await call("preview_checkpoint_prediction", **args)
    assert preview["plan"]["checkpoint"] == plan
    assert preview["review_id"] == preview["plan"]["review_id"]
    assert preview["plan"]["calls_per_input"] == [0, 0]
    assert "lot-999" not in json.dumps(preview)
    approval = dict(
        review_id=preview["review_id"],
        approved=True,
        approved_prediction_id=preview["prediction_id"],
    )
    for update in ({"approved": False}, {"approved_prediction_id": "a" * 64}, {"examples": []}):
        await refused(client, "predict_checkpoint", compute_target=target, **(approval | update))
    result = await call("predict_checkpoint", **approval)
    assert result["artifact_sha256"] == plan["artifact_sha256"]
    assert result["prediction_id"] == preview["prediction_id"]
    assert result["provider_requests"] == 0 and not result["retained"]
    assert result["seconds"] > 0 and "lot-999" not in json.dumps(result)
    assert [row["output"].strip() for row in result["predictions"]] == ["hold", "ship"]
    for row in result["predictions"]:
        assert row["status"] == "answered" and row["replayed_calls"] == 0
        assert row["input_tokens"] > 0 and row["output_tokens"] > 0 and row["ms"] > 0
    await refused(client, "predict_checkpoint", compute_target=target, **approval)
    print("Checked new inputs via MCP without registering an endpoint.")


def register_candidate(settings, url, digest):
    # The host owns the local route. The client never supplies a URL or path.
    service = InferenceService(settings)
    try:
        service.budgets.create(
            InferenceBudget(
                name="sample-only",
                project="workspace",
                max_usd="0.02",
                reserve_per_request_usd="0.01",
                max_concurrency=1,
                approval_ref="Synthetic ledger on loopback only",
            )
        )
        return service.register(
            InferenceEndpoint.model_validate(
                {
                    "name": "tiny-stock",
                    "budget": "sample-only",
                    "provider": "custom",
                    "base_url": url,
                    "model": "tiny-stock",
                    "model_revision": digest,
                    "api_key_env": "SYNTHETIC_STOCK_TOKEN",
                    "data_policy_ref": "Local synthetic stock",
                    "limits": {"max_requests": 2, "max_output_tokens": 4, "max_input_chars": 48},
                    "pricing": {
                        "input_usd_per_million": 0,
                        "output_usd_per_million": 0,
                        "reviewed_on": "2026-12-18",
                        "source": "Local test, no metered API",
                    },
                }
            )
        )
    finally:
        service.close()


async def predict(settings, call, client, plan, target, monkeypatch):
    path = Improvements(TrainingDrafts(settings)).root / plan["run_id"] / f"trial-{plan['trial']}"
    digest = plan["artifact_sha256"]
    manifest = verify_recommendation(path, digest)
    binding = TrainingBinding.model_validate(manifest["binding"])
    assert binding.tenant == settings.tenant and binding.method == "sft"
    token = secrets.token_urlsafe(40)
    monkeypatch.setenv("SYNTHETIC_STOCK_TOKEN", token)
    limits = ServingLimits(
        model="tiny-stock",
        max_input_tokens=96,
        max_output_tokens=4,
        max_requests=2,
        expires_at=int(time.time()) + 120,
    )
    runtime = TrainedModel(path, binding, digest, limits)
    try:
        with http_server(serving_app(runtime, token)) as url:
            async with httpx.AsyncClient(trust_env=False) as http:
                assert (await http.get(url + "/models")).status_code == 401
            entry = register_candidate(settings, url, digest)
            prompts = ["lot-999 low", "lot-999 full"]
            request = dict(model="tiny-stock", prompts=prompts, max_tokens=4, delivery="sequential")
            quote = await call("quote_inference", **request)
            assert quote["endpoint_digest"] == entry["digest"]
            assert quote["total_hold_usd"] == "0.020000" and not quote["capture"]["enabled"]
            assert runtime.used == quote["model_requests_made"] == 0
            args = approval(quote)
            result = await call("start_inference", **args)
            await refused(client, "start_inference", compute_target=target, **args)
            for reply, key, expected in zip(
                result["items"], quote["request_ids"], ["hold", "ship"], strict=True
            ):
                record = await call("inference_status", request_id=key)
                assert record["id"] == key
                assert record == {
                    **reply["receipt"],
                    "workspace_id": "home",
                    "compute_target": target,
                }
                assert record["status"] == "completed" and record["usage"]["total_tokens"] > 0
                assert reply["output"].strip() == expected
            assert runtime.used == 2
            print("Verified low → hold and full → ship through the local model API.")
    finally:
        runtime.close()


def test_mcp_stock_from_csv_to_private_inference(
    settings, monkeypatch, offline_model_kernels, record_testsuite_property
):
    model = settings.data_dir / "tiny"
    profile = Profile(
        tenant=settings.tenant,
        project="workspace",
        method="sft",
        model_choice="tiny-stock",
        base_model_path=str(model),
        base_model_sha256=tiny_model(model),
        step_limit=40,
        batch_size=8,
        max_length=128,
        max_completion_length=4,
        max_rank=8,
        start=dict(learning_rate=0.002, lora_rank=4),
        timeout_seconds=180,
    )
    profiles = settings.data_dir / "local-profiles.json"
    profiles.write_text(json.dumps([profile.model_dump()]))
    monkeypatch.setenv("FARADAY_IMPROVEMENT_PROFILES", str(profiles))
    monkeypatch.setenv("CUDA_VISIBLE_DEVICES", "")
    monkeypatch.setenv("AWS_EC2_METADATA_DISABLED", "true")

    async def run():
        with operator(settings) as api:
            async with stdio(api, settings) as client:
                targets = (await tool(client, "list_compute_targets"))["targets"]
                assert len(targets) == 1
                target = "default"

                async def call(name, /, **args):
                    return await tool(client, name, compute_target=target, **args)

                source = await save_examples(call)
                plan = await train_and_test(call, source, record_testsuite_property)
                await predict_in_workspace(call, client, plan, target)
                await predict(settings, call, client, plan, target, monkeypatch)

    asyncio.run(run())
