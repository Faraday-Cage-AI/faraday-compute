"""Provider-free checkpoint branching tests, including the real operator and stdio MCP."""

import asyncio
import json
from decimal import Decimal
from uuid import uuid4

import pytest
from test_base_check import finish
from test_base_check import start as start_check
from test_checkpoint_comparison import update_record
from test_managed_sagemaker import (
    aws_managed as aws_managed,
)
from test_managed_sagemaker import evaluating, exported
from test_managed_sagemaker import stopped_model as stopped_model

from faraday_compute.checkpoint_comparison import compare_base, compare_models
from faraday_compute.managed_models import ManagedRunCreate, ManagedRunOptions
from faraday_compute.managed_serving import SavedServing
from faraday_compute.model_inventory import ModelInventory
from faraday_compute.store import Conflict


def options(runs, identifier, **changes):
    parent = runs.journal.get(identifier)
    return ManagedRunOptions.model_validate(
        {
            "start_from": identifier,
            "method": "sft",
            "name": "second-pass",
            "dataset": parent["source"]["id"],
            "max_steps": 4,
            **changes,
        }
    )


def launch(runs, preview):
    return runs.submit(
        ManagedRunCreate.model_validate(preview["request"]),
        "reviewer",
        preview["workflow"]["profile_sha256"],
        preview["workflow"]["version_sha256"],
    )


def test_starting_weights_are_the_only_model_channel(stopped_model, aws_managed, monkeypatch):
    runs, cloud, parent = stopped_model
    original = runs.get(parent)
    quote = runs.prepare(options(runs, parent))
    body = quote["request"]
    assert body["serving_requests"] == 0
    assert body["evaluation"] == original["request"]["evaluation"]
    assert body["recipe"] == {**original["request"]["recipe"], "max_steps": 4}
    start = body["weights_from"]
    assert start["model_sha256"] == original["progress"]["artifact"]["model_sha256"]
    assert start["test_sha256"] == original["progress"]["evaluation"]["dataset_sha256"]
    assert quote["workflow"]["model_sha256"] == start["model_sha256"]
    assert not quote["reserved"] and Decimal(quote["inference_hold_usd"]) == 0
    assert runs.get(parent) == original and not cloud.calls
    child = launch(runs, quote)
    assert launch(runs, quote) == child
    assert len(runs.list()["items"]) == 2
    assert not cloud.calls and {m["stage"] for m in child["compute"]} == {"training", "serving"}
    request = ManagedRunCreate.model_validate(body)
    fixture = (*aws_managed[:3], request)
    staged, job = exported(fixture, weights="second SFT weights")
    key = staged["id"]
    assert key == child["id"]
    backend = aws_managed[1]
    assert job["EnableNetworkIsolation"]
    expected = backend.storage.prefix(staged) + "/data/weights/" + start["model_sha256"] + "/"
    assert backend.storage.channels(staged)["model"] == expected
    assert (
        backend.storage.channels(staged)["data"]
        == backend.storage.prefix(staged) + "/data/examples/"
    )
    control = json.loads((runs.files.folder(key) / "control/training.json").read_text())
    assert control["base_model_sha256"] == start["model_sha256"]
    assert control["artifact_binding"]["run_id"] == key
    assert control["artifact_binding"]["max_steps"] == 4
    assert "resume_from_checkpoint" not in control
    contract = backend.storage.inputs(staged)
    names = [f["key"][len(expected) :] for f in contract["files"] if f["key"].startswith(expected)]
    assert set(names) == {
        "config.json",
        "model.safetensors",
        "tokenizer_config.json",
        "tokenizer.json",
    }
    assert all(
        "optimizer" not in f["key"] and "test.jsonl" not in f["key"] for f in contract["files"]
    )
    _, endpoint = evaluating(fixture, monkeypatch, prepared=(staged, job))
    runs.controller.tick(key)
    assert runs.get(key)["phase"] == "stopping"
    cloud.objects.pop(endpoint)
    for _ in range(5):
        runs.controller.tick(key)
    assert runs.get(key)["phase"] == "stopped"
    info = ModelInventory(runs).get(key)
    assert info["weights_from"] == start and info["base_sha256"] == start["model_sha256"]
    assert info["model_sha256"] != start["model_sha256"]
    assert compare_models(runs, parent, key)["difference"]["accuracy_points"] == 0
    assert runs.get(parent) == original
    assert SavedServing(runs).quote(key, 60, 1)["artifact_sha256"] == info["artifact_sha256"]
    assert sum(n == "create_training_job" for n, _ in cloud.calls) == 1

    next_pass = runs.prepare(options(runs, key))["request"]["weights_from"]
    assert next_pass["model_sha256"] == info["model_sha256"]
    assert next_pass["catalog_sha256"] == start["catalog_sha256"]
    monkeypatch.setenv(
        "FARADAY_SAGEMAKER_BASE_EVAL_DIGEST", runs.profile.compute.aws.serving_image.split("@")[1]
    )
    cloud.calls.clear()
    check = start_check(runs, key, "base")
    finish(runs, cloud, check)
    assert compare_base(runs, key)["comparison"]["baseline"]["run_id"] == check


def test_stale_approval_or_swapped_file_never_reaches_aws(stopped_model):
    runs, cloud, parent = stopped_model
    preview = runs.prepare(options(runs, parent))
    request = ManagedRunCreate.model_validate(preview["request"])
    with pytest.raises(Conflict, match="Review the workflow"):
        runs.submit(request, "test")
    with pytest.raises(Conflict):
        runs.submit(request, "test", reviewed_workflow="0" * 64)
    child = launch(runs, preview)
    (runs.files.folder(parent) / "output/merged/model.safetensors").write_text("changed")
    for _ in range(6):
        runs.controller.tick(child["id"])
    assert runs.get(child["id"])["phase"] in {"failed", "attention"}
    assert not any(k.startswith("create") for k, _ in cloud.calls)


def test_mcp_weights_require_an_exact_quote(stopped_model, settings, monkeypatch):
    from test_workspace_mcp import approval, operator, refused, stdio, tool

    from faraday_compute import api

    runs, cloud, parent = stopped_model
    monkeypatch.setattr(api, "ManagedRuns", lambda *args: runs)
    monkeypatch.setattr(api, "ManagedController", lambda *args: runs.controller)
    monkeypatch.setattr(runs.controller, "start", lambda: None)
    monkeypatch.setattr(runs.controller, "close", lambda: None)
    with operator(settings) as http:

        async def exercise():
            params = options(runs, parent).model_dump(mode="json", exclude_unset=True)
            async with stdio(http, settings, max_hold="0.01") as tiny:
                plan = await tool(tiny, "quote_training", **params)
                assert plan["inspect_only"] and "approval_digest" not in plan
            async with stdio(http, settings, max_hold="5") as client:
                plan = await tool(client, "quote_training", **params)
                assert plan["request"]["weights_from"]["run_id"] == parent
                assert (
                    plan["workflow"]["model_sha256"]
                    == plan["request"]["weights_from"]["model_sha256"]
                )
                await refused(client, "start_training", **approval(plan, approved=False))
                outcome = await tool(client, "start_training", **approval(plan))
                assert outcome["weights_from"] == plan["request"]["weights_from"]
                await refused(client, "start_training", **approval(plan))
                assert len(runs.list()["items"]) == 2

        asyncio.run(exercise())
    assert not cloud.calls


@pytest.mark.parametrize(
    "field", ["catalog_sha256", "artifact_sha256", "model_sha256", "test_sha256"]
)
def test_bound_digests_cannot_change_after_preview(stopped_model, field):
    runs, cloud, parent = stopped_model
    preview = runs.prepare(options(runs, parent))
    preview["request"]["weights_from"][field] = "f" * 64
    with pytest.raises(Conflict):
        launch(runs, preview)
    assert len(runs.list()["items"]) == 1 and not cloud.calls


def test_no_silent_fallback_on_missing_parent_or_changed_recipe(stopped_model):
    runs, cloud, parent = stopped_model
    for changes in ({"method": "dpo"}, {"serving_requests": 1}, {"short_answers": True}):
        with pytest.raises(ValueError):
            options(runs, parent, **changes)
    for changes in ({"model": "other"}, {"dataset": "1" * 64}):
        with pytest.raises(Conflict):
            runs.prepare(options(runs, parent, **changes))
    with pytest.raises(KeyError):
        runs.prepare(options(runs, parent, start_from=uuid4()))
    preview = runs.prepare(options(runs, parent))
    preview["request"].pop("weights_from")
    with pytest.raises(Conflict, match="workflow"):
        launch(runs, preview)
    assert len(runs.list()["items"]) == 1 and not cloud.calls


@pytest.mark.parametrize(
    "change", ["failed", "session", "incomplete", "catalog", "corrupt", "revoked"]
)
def test_blocked_after_preview_before_a_hold(stopped_model, monkeypatch, change):
    runs, cloud, parent = stopped_model
    preview = runs.prepare(options(runs, parent))
    if change == "failed":
        update_record(runs, parent, lambda r: r["result"]["evaluation"].update(gate_passed=False))
    elif change == "session":
        update_record(runs, parent, lambda r: r.update(serving_from={"run_id": uuid4().hex}))
    elif change == "incomplete":
        update_record(runs, parent, lambda r: r["result"].pop("cleanup_complete"))
    elif change == "catalog":
        update_record(runs, parent, lambda r: r["model"].update(sha256="e" * 64))
    elif change == "corrupt":
        (runs.files.folder(parent) / "output/training-artifact.json").write_bytes(b"{}")
    else:

        def deny(*args, **kwargs):
            raise Conflict("Revoked source")

        monkeypatch.setattr(runs.drafts.eligibility, "require", deny)
    with pytest.raises(Conflict):
        launch(runs, preview)
    assert len(runs.list()["items"]) == 1 and not cloud.calls


def test_withdrawal_after_admission_stops_before_staging(stopped_model, monkeypatch):
    runs, cloud, parent = stopped_model
    child = launch(runs, runs.prepare(options(runs, parent)))["id"]

    def deny(*args, **kwargs):
        raise Conflict("Revoked source")

    monkeypatch.setattr(runs.drafts.eligibility, "require", deny)
    for _ in range(6):
        runs.controller.tick(child)
    assert runs.get(child)["phase"] in {"failed", "attention"}
    assert not any(name.startswith("create") for name, _ in cloud.calls)


def test_legacy_approval_unchanged_and_ineligible_models_have_no_implicit_parent(aws_managed):
    runs, _, cloud, request = aws_managed
    preview = runs.prepare(request)
    assert "weights_from" not in preview["request"]
    assert preview["workflow"]["model_sha256"] == runs.profile.models[0].sha256
    assert runs.submit(request, "tester")["phase"] == "queued"
    assert not cloud.calls
