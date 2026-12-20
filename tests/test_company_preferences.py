"""Mixed SageMaker policies. All uploads and AWS responses are local test fixtures."""

from dataclasses import replace

import pytest
from test_managed_sagemaker import aws_managed as aws_managed
from test_managed_sagemaker import evaluating, review_session
from test_reviewed_uploads import URL, upload
from test_source_api import client_for

from faraday_compute import harbor_bridge
from faraday_compute.environment_demo import example
from faraday_compute.environment_service import EnvironmentService
from faraday_compute.managed_models import ManagedProfile, ManagedRunCreate, ManagedRunOptions
from faraday_compute.managed_serving import SavedServing
from faraday_compute.source_models import DatasetSpec
from faraday_compute.store import Conflict


@pytest.fixture
def mixed(aws_managed):
    runs, _, _, _ = aws_managed
    runs.settings = replace(runs.settings, workflow_engine="harbor")
    aws = runs.profile.compute.aws
    aws.harbor_workflows = True
    aws.customer_preferences = True
    aws.enable_thinking = False
    runs.profile.models[0].methods.extend(["sft_env", "grpo_env"])
    assert ManagedProfile.model_validate(runs.profile.model_dump(mode="json")) == runs.profile
    return aws_managed


def save(runs, *, paired=True, name="orders"):
    body = upload()
    body["name"] = name
    if paired:
        for row in body["rows"]:
            row["rejected"] = "wrong"
    with client_for(runs.settings) as client:
        client.app.state.managed_runs = runs
        response = client.post(URL, json=body)
        assert response.status_code == 201, response.text
        return response.json()["dataset"]["id"]


def options(dataset, method="auto", **kw):
    return ManagedRunOptions(name="company", dataset=dataset, method=method, **kw)


def test_operator_only_policy_is_exclusive_and_preserves_old_digests(aws_managed):
    runs = aws_managed[0]
    raw = runs.profile.model_dump(mode="json")
    aws = raw["compute"]["aws"]
    assert "customer_preferences" not in aws
    assert runs.catalog()["customer_preferences"] is False
    for mode in ("synthetic_only", "customer_sft_only"):
        aws.update(harbor_workflows=True, enable_thinking=False)
        aws[mode] = True
        assert ManagedProfile.model_validate(raw).model_dump(mode="json") == raw
        aws["customer_preferences"] = True
        with pytest.raises(ValueError, match="one company data policy"):
            ManagedProfile.model_validate(raw)
        del aws["customer_preferences"]
        aws[mode] = False
    for value in (False, "true", 1):
        aws["customer_preferences"] = value
        with pytest.raises(ValueError):
            ManagedProfile.model_validate(raw)
    aws.update(customer_preferences=True, enable_thinking=True)
    with pytest.raises(ValueError, match="thinking disabled"):
        ManagedProfile.model_validate(raw)


def test_reviewed_company_upload_auto_quotes_and_origin_guards(mixed):
    runs, _, cloud, _ = mixed
    catalog = runs.catalog()
    assert catalog["customer_uploads"] and catalog["customer_preferences"]
    assert not catalog["customer_sft_only"] and not catalog["synthetic_only"]
    assert catalog["compute"]["workflow_training"]
    supervised = save(runs, paired=False)
    dataset = save(runs)
    human = {"feedback_origin": "human", "feedback_ref": "reviewed-fixture"}
    for source, feedback, method in (
        (supervised, {}, "sft"),
        (dataset, {}, "dpo"),
        (dataset, human, "reward"),
    ):
        quote = runs.prepare(options(source, **feedback))
        assert quote["recommendation"]["method"] == method
        assert quote["request"]["recipe"]["method"] == method
        assert quote["request"]["feedback_origin"] == feedback.get("feedback_origin")
        assert quote["data_origin"] == "customer" and quote["reserved"] is False
        assert not runs.prepare(ManagedRunCreate.model_validate(quote["request"]))["reserved"]
    for method in ("auto", "reward"):
        with pytest.raises(Conflict, match="human feedback"):
            runs.prepare(options(dataset, method, feedback_origin="synthetic", feedback_ref="x"))
    with pytest.raises(Conflict, match="training examples"):
        runs.prepare(options(supervised, "dpo"))
    with pytest.raises(Conflict, match="registered base model"):
        runs.prepare(options(dataset, "dpo", model="missing"))
    runs.profile.models[0].methods.remove("dpo")
    with pytest.raises(Conflict, match="feedback source"):
        runs.prepare(options(dataset))
    assert not cloud.calls and not runs.list()["items"]


def test_direct_import_cannot_bypass_review_and_sft_variants_remain_supported(mixed):
    runs, _, cloud, _ = mixed
    original = save(runs)
    store = runs.drafts.artifacts
    spec = DatasetSpec.model_validate(store.metadata("datasets", original)["spec"])
    imported = store.build(spec)["id"]
    assert imported != original
    for method in ("sft", "dpo", "auto"):
        with pytest.raises(Conflict, match="reviewed company text upload"):
            runs.prepare(options(imported, method))
    dataset = save(runs, paired=False)
    with client_for(runs.settings) as client:
        client.app.state.managed_runs = runs
        url = f"/v1/data/datasets/{dataset}/training-variants"
        preview = client.post(url + "/preview", json={"recipe": "format-v1"}).raise_for_status()
        approval = {
            "recipe": "format-v1",
            "selected": [preview.json()["variants"][0]["id"]],
            "approved_by": "reviewer",
            "approved_for_training": True,
        }
        child = client.post(url, json=approval).raise_for_status().json()["dataset"]["id"]
        assert runs.prepare(options(child))["recommendation"]["method"] == "sft"
    assert not cloud.calls


def test_only_synthetic_harbor_is_allowed(mixed, monkeypatch):
    runs, _, cloud, _ = mixed
    monkeypatch.setattr(harbor_bridge, "runtime_available", lambda: True)
    service = EnvironmentService(runs.settings, runs.inference)
    spec, content = example(runs.settings.tenant)
    spec.policy.project = runs.profile.project
    for origin in ("customer", "synthetic"):
        manifest = service.create(spec.model_copy(update={"evidence_kind": origin}), content)
        for method in ("sft_env", "grpo_env"):
            request = options(manifest["id"], method, batch_size=4, gradient_accumulation_steps=1)
            if origin == "customer":
                with pytest.raises(Conflict, match="Harbor and tools"):
                    runs.prepare(request)
            else:
                assert runs.prepare(request)["training_file"] == "train.grpo.jsonl"
    assert not cloud.calls


def test_company_grpo_needs_a_completed_matching_human_reward_run(mixed):
    runs, _, cloud, _ = mixed
    runs.profile.models.append(
        runs.profile.models[0].model_copy(
            update={"kind": "reward-model", "name": "static", "reward_sha256": "a" * 64}
        )
    )
    dataset = save(runs)
    with pytest.raises(Conflict, match="completed human feedback"):
        runs.prepare(options(dataset, "grpo", reward_model="static"))
    feedback = {"feedback_origin": "human", "feedback_ref": "reviewed-fixture"}
    reward = runs.prepare(options(dataset, "reward", **feedback))
    rid = runs.submit(ManagedRunCreate.model_validate(reward["request"]), "test")["id"]
    name = "reward-" + rid
    policy = options(dataset, "grpo", reward_model=name)
    with pytest.raises(Conflict, match="completed reward model"):
        runs.prepare(policy)
    # Stub the completed reward receipt in the local journal. No controller dispatch.
    with runs.store.connection() as db:
        db.execute("BEGIN IMMEDIATE")
        run = runs.journal.get(rid, db)
        for phase in ("staging", "training", "verifying"):
            run = runs.journal.save(db, run, phase=phase)
        runs.journal.save(
            db,
            run,
            phase="artifact_ready",
            result={
                "cleanup_complete": True,
                "artifact": {"kind": "reward-model", "model_sha256": "b" * 64},
                "training": {**feedback, "reward_model_sha256": "c" * 64},
            },
        )
    quote = runs.prepare(policy)
    assert quote["training_file"] == "train.rl.jsonl" and quote["reserved"] is False
    assert quote["request"]["reward_model"] == name
    other = save(runs, name="different-orders")
    with pytest.raises(Conflict, match="same dataset"):
        runs.prepare(options(other, "grpo", reward_model=name))
    assert not cloud.calls


def test_company_preference_saved_model_rechecks_active_policy(mixed, monkeypatch):
    runs, backend, cloud, _ = mixed
    dataset = save(runs)
    quote = runs.prepare(options(dataset, "dpo"))
    request = ManagedRunCreate.model_validate(quote["request"])
    run, key = evaluating((runs, backend, cloud, request), monkeypatch)
    for operation in ("create_training_job", "create_model"):
        (call,) = [body for name, body in cloud.calls if name == operation]
        assert call["EnableNetworkIsolation"] is True
    parent = run["id"]
    runs.controller.tick(parent)
    assert runs.get(parent)["phase"] == "serving"
    runs.stop(parent, "operator")
    runs.controller.tick(parent)
    cloud.objects.pop(key)
    for _ in range(5):
        runs.controller.tick(parent)
    assert runs.get(parent)["phase"] == "stopped"
    cloud.calls.clear()
    body = review_session(runs, parent)
    aws = runs.profile.compute.aws
    aws.customer_preferences = False
    aws.customer_sft_only = True
    with pytest.raises(Conflict, match="supervised text"):
        SavedServing(runs).submit(parent, body, "operator")
    aws.customer_sft_only = False
    aws.synthetic_only = True
    with pytest.raises(Conflict, match="synthetic data only"):
        review_session(runs, parent)
    assert not cloud.calls


def test_stdio_media_to_reviewed_preference_quotes(mixed, tmp_path, monkeypatch):
    import asyncio
    import sys

    from mcp import Client, StdioServerParameters
    from test_workspace_mcp import REVIEW, managed_operator_settings, operator, tool

    runs, _, cloud, _ = mixed
    settings = managed_operator_settings(runs.settings, mixed, tmp_path, monkeypatch)
    folder = (tmp_path / "media").resolve()
    folder.mkdir()
    records = ["file,group,answer,rejected"]
    for i in range(60):
        (folder / f"{i}.txt").write_text(f"Order {i} has {i % 2} available. Deliver one.")
        pair = "ship,hold" if i % 2 else "hold,ship"
        records.append(f"{i}.txt,case-{i},{pair}")
    (folder / "media.csv").write_text("\n".join(records))

    async def exercise(api):
        params = StdioServerParameters(
            command=sys.executable,
            args=["-m", "faraday_compute.mcp"],
            env={
                "FARADAY_URL": str(api.base_url),
                "FARADAY_API_TOKEN": settings.token,
                "FARADAY_MCP_MEDIA_DIR": str(folder),
                "FARADAY_CLOUD_ONLY": "1",
            },
        )
        async with Client(params) as client:
            catalog = await tool(client, "training_catalog")
            assert catalog["customer_preferences"] and not catalog["customer_sft_only"]
            preview = await tool(client, "preview_media", approve_local_extraction=True)
            assert preview["count"] == 60 and preview["recommendation"]["method"] == "dpo"
            review = REVIEW | dict(
                project=catalog["project"],
                preview_id=preview["preview_id"],
                approve_retained_copy=False,
            )
            result = await tool(client, "save_data", **review)
            dataset = result["dataset"]["id"]
            human = {"feedback_origin": "human", "feedback_ref": "fixture"}
            for method, extra in [("dpo", {}), ("reward", human)]:
                quote = await tool(
                    client,
                    "quote_training",
                    dataset=dataset,
                    name="orders",
                    method="auto",
                    inspect_only=True,
                    **extra,
                )
                assert quote["inspect_only"] and quote["request"]["recipe"]["method"] == method
            assert not cloud.calls

    with operator(settings) as api:
        asyncio.run(exercise(api))
