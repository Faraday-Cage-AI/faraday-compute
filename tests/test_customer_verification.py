"""No-spend customer operator checks using a local provider double."""

import asyncio
import json
import os
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from datetime import UTC, datetime
from decimal import Decimal
from threading import Event

import pytest
from fastapi.testclient import TestClient
from test_customer_compute import connect
from test_managed_sagemaker import ACCOUNT
from test_managed_sagemaker import aws_managed as aws_managed
from test_workspace_mcp import operator, refused, stdio, tool
from typer.testing import CliRunner

from faraday_compute.api import create_app
from faraday_compute.managed_cli import managed
from faraday_compute.managed_compute_budget import serving_preview_limit, stage_amounts
from faraday_compute.model_snapshot import inspect_model
from faraday_compute.reward_artifact import write_manifest
from faraday_compute.store import Conflict

ROOT = "/v1/managed-runs"
VERIFY = ROOT + "/verify-connection"
PIN = "X-Faraday-Profile-SHA256"
READS = [
    "get_caller_identity",
    "get_public_access_block",
    "get_bucket_encryption",
    "get_bucket_location",
]


@pytest.fixture
def bound(aws_managed, monkeypatch, tmp_path):
    seed, _, cloud, request = aws_managed
    path, result = connect(seed, cloud, monkeypatch, tmp_path)
    assert result.exit_code == 0
    app = create_app(replace(seed.settings, managed_profile=path))
    runs = app.state.managed_runs
    monkeypatch.setattr(runs.controller, "accepting", lambda: True)
    api = TestClient(app, headers={"Authorization": "Bearer " + runs.settings.token})
    cloud.calls.clear()
    try:
        yield app, runs, api, cloud, request
    finally:
        runs.inference.close()


def test_verify_before_enabling_jobs(aws_managed, tmp_path, monkeypatch):
    seed, _, cloud, request = aws_managed
    path, result = connect(seed, cloud, monkeypatch, tmp_path)
    assert result.exit_code == 0
    settings = replace(seed.settings, managed_profile=path, apply_enabled=False)
    app = create_app(settings)
    runs = app.state.managed_runs
    auth = {"Authorization": "Bearer " + settings.token}
    headers = {PIN: runs.profile_sha256()}
    cloud.calls.clear()
    with TestClient(app, headers=auth) as api:
        before = api.get(ROOT + "/catalog").json()
        assert before["customer_setup_only"] and before["available"] is False
        assert not runs.controller.accepting() and not runs.controller.thread
        assert runs.controller.lock is not None
        assert not cloud.calls
        denied = api.post(VERIFY, headers={PIN: "a" * 64})
        assert denied.status_code == 409 and not cloud.calls
        body = request.model_dump(mode="json")
        for route in (ROOT + "/prepare", ROOT):
            denied = api.post(route, headers=headers, json=body)
            assert denied.status_code == 409 and "setup mode" in denied.text
        assert not cloud.calls
        checked = api.post(VERIFY, headers=headers, json={"model": request.model})
        assert checked.status_code == 200
        assert checked.json()["customer_setup_only"] and checked.json()["status"] == "verified"
        assert checked.json()["model_files"]["status"] == "present"
        assert [op for op, _ in cloud.calls] == READS
        with monkeypatch.context() as changed:
            changed.setattr(
                cloud, "get_bucket_location", lambda **kw: {"LocationConstraint": "other"}
            )
            assert api.post(VERIFY, headers=headers).status_code == 409
        assert runs.catalog() == before and not runs.list()["items"]
        assert all(op in READS for op, _ in cloud.calls)
        # An enabled controller cannot start a worker against the same state.
        second = create_app(replace(settings, apply_enabled=True)).state.managed_runs
        try:
            with pytest.raises(BlockingIOError):
                second.controller.start()
        finally:
            second.controller.close()
            second.inference.close()
    assert not runs.controller.setup_only and runs.controller.lock is None
    with pytest.raises(Conflict):
        runs.verify_customer_connection(headers[PIN], allow_setup=True)
    # Same profile and data, full provider preflight on explicit operator restart.
    cloud.calls.clear()
    with TestClient(create_app(replace(settings, apply_enabled=True)), headers=auth) as api:
        active = api.get(ROOT + "/catalog").json()
        assert active["available"] and "customer_setup_only" not in active
        assert active["compute"] == before["compute"]
        assert [op for op, _ in cloud.calls] == READS
        receipt = api.post(VERIFY, headers=headers)
        assert receipt.status_code == 200 and "customer_setup_only" not in receipt.json()
        assert api.post(ROOT + "/prepare", headers=headers, json=body).status_code == 200
        assert not api.get(ROOT).json()["items"]


def test_disabled_unbound_operator_still_requires_provisioning(aws_managed, tmp_path):
    seed, _, cloud, _ = aws_managed
    path = tmp_path / "unbound.json"
    path.write_text(seed.profile.model_dump_json())
    cfg = replace(seed.settings, managed_profile=path, apply_enabled=False)
    cloud.calls.clear()
    with pytest.raises(Conflict, match="provisioning is disabled"):
        with TestClient(create_app(cfg)):
            pytest.fail("A generic disabled controller must not advertise customer setup")
    assert not cloud.calls


def test_setup_cannot_abandon_approved_work(bound):
    _, runs, api, cloud, request = bound
    response = api.post(
        ROOT, headers={PIN: runs.profile_sha256()}, json=request.model_dump(mode="json")
    )
    assert response.status_code == 202
    cloud.calls.clear()
    staged = create_app(replace(runs.settings, apply_enabled=False))
    with pytest.raises(Conflict, match="active runs"):
        with TestClient(staged):
            pytest.fail("Setup mode must not take over active work")
    controller = staged.state.managed_runs.controller
    assert controller.lock is None and not controller.setup_only
    assert not cloud.calls and runs.get(response.json()["id"])["phase"] == "queued"


def test_mcp_setup_orders_keep_the_approved_customer_profile(aws_managed, tmp_path, monkeypatch):
    from test_workspace_mcp import REVIEW

    seed, _, cloud, _ = aws_managed
    seed.profile.project = "starter-orders"
    seed.profile.compute.aws.synthetic_only = True
    path, result = connect(seed, cloud, monkeypatch, tmp_path)
    assert result.exit_code == 0
    settings = replace(seed.settings, managed_profile=path, apply_enabled=False)
    app = create_app(settings)
    runs = app.state.managed_runs
    cloud.calls.clear()

    async def exercise(remote):
        async with stdio(remote, settings) as client:
            catalog = await tool(client, "training_catalog")
            pin = catalog["compute"]["profile_sha256"]
            plan = await tool(client, "next_step", goal="train")
            preview_call = plan["calls"][-1]
            assert preview_call["tool"] == "preview_record_practice"
            args = preview_call["arguments"]
            assert args["profile_sha256"] == pin
            await refused(client, preview_call["tool"], **{**args, "profile_sha256": "0" * 64})
            preview = await tool(client, preview_call["tool"], **args)
            assert preview["count"] == 60 and preview["groups"] == 15
            assert preview["version"] == "order-notes-v1"
            assert preview["split_preview"]["counts"] == {"train": 36, "dev": 12, "test": 12}
            assert preview["model_requests"] == 0
            assert preview["save_destination"] == {
                "customer_compute": catalog["customer_compute"],
                "profile_sha256": pin,
                "project": "starter-orders",
            }
            assert ACCOUNT not in str(preview)
            assert "profile_sha256" not in preview["recipe"]
            review = {**REVIEW, "project": "starter-orders", "preview_id": preview["preview_id"]}
            await refused(client, "save_data", **{**review, "project": "workspace"})
            # A changed profile must invalidate a save even in the same project.
            with monkeypatch.context() as changed:
                changed.setattr(runs.profile, "approval_ref", "different")
                await refused(client, "save_data", **review)
                assert not any(
                    r.get("project") == "starter-orders"
                    for r in (await tool(client, "workspace"))["items"]
                )
            fresh = await tool(client, preview_call["tool"], **args)
            saved = await tool(
                client,
                "save_data",
                **{**review, "preview_id": fresh["preview_id"]},
                expected_preview_sha256=preview["preview_sha256"],
            )
            assert saved["dataset"]["evidence_kind"] == "synthetic"
            assert saved["dataset"]["project"] == "starter-orders"
            assert saved["evaluation"]["model_requests"] == 0
            assert saved["evaluation"]["counts"] == preview["split_preview"]["counts"]
            guide = await tool(client, "next_step", goal="train")
            assert "preview_record_practice" not in [c["tool"] for c in guide["calls"]]
            selected = await tool(
                client,
                "next_step",
                goal="train",
                dataset_id=saved["dataset"]["id"],
                expected_profile_sha256=pin,
                expected_dev_sha256=saved["evaluation"]["dev_sha256"],
            )
            assert selected["dataset_check"]["project"] == "starter-orders"
            assert [c["tool"] for c in selected["calls"]] == [
                "training_catalog",
                "verify_compute_connection",
            ]
            assert selected["calls"][-1]["arguments"]["profile_sha256"] == pin
            # The fixture's original dataset is in a different project.
            await refused(
                client,
                "next_step",
                goal="train",
                dataset_id=aws_managed[-1].source.id,
                expected_profile_sha256=pin,
            )

    with TestClient(app), operator(settings, active_app=app) as remote:
        asyncio.run(exercise(remote))
        assert runs.controller.setup_only and not runs.list()["items"]
    assert not cloud.calls


def test_mcp_reopens_the_reviewed_dataset_on_the_same_compute_account(bound, monkeypatch):
    from test_mcp_guide import follow

    app, runs, _, cloud, request = bound
    dataset = request.source.id

    async def exercise(remote):
        async with stdio(remote, runs.settings) as client:
            before = await tool(client, "training_catalog")
            report = await tool(client, "check_dataset", dataset_id=dataset)
            selection = {
                "dataset_id": dataset,
                "expected_dev_sha256": report["dev_sha256"],
                "expected_profile_sha256": before["compute"]["profile_sha256"],
                "expected_workspace": "home",
                "expected_tenant": runs.settings.tenant,
            }
            plan = await tool(client, "next_step", goal="train", **selection)
            assert plan["dataset_check"]["dataset_id"] == dataset
            assert plan["dataset_check"]["project"] == before["project"]
            assert plan["dataset_check"]["dev_sha256"] == report["dev_sha256"]
            assert plan["dataset_check"]["counts"] == report["counts"]
            assert ACCOUNT not in str(plan)
            assert "sources" not in str(plan)
            assert "rights_ref" not in str(plan)
            calls = await follow(client, plan)
            assert list(calls) == ["training_catalog", "quote_training"]
            quote = calls["quote_training"]
            assert quote["inspect_only"] and "approval_digest" not in quote
            assert quote["reserved"] is False and quote["request"]["source"]["id"] == dataset
            assert quote["request"]["recipe"]["method"] == "dpo"
            assert quote["customer_compute"] == before["customer_compute"]
            assert quote["compute"]["profile_sha256"] == selection["expected_profile_sha256"]
            assert (await tool(client, "training_catalog")) == before

            compare = await tool(client, "next_step", goal="compare", **selection)
            assert compare["dataset_check"] == plan["dataset_check"]
            history = (await follow(client, compare))["list_runs"]
            assert history["dataset_id"] == dataset and history["model_requests_made"] == 0
            assert history["training_scores"]["items"] == []

            for change in (
                {"expected_dev_sha256": "0" * 64},
                {"expected_profile_sha256": "0" * 64},
                {"expected_workspace": "ws-" + "0" * 16},
                {"dataset_id": "0" * 64},
                {"dataset_id": None},
                {"run_id": str(request.id)},
            ):
                await refused(client, "next_step", goal="train", **{**selection, **change})
            for goal in ("sample", "auto", "infer", "runs", "budgets"):
                await refused(client, "next_step", goal=goal, **selection)
            # A switch after the handoff must invalidate the suggested estimate too.
            with monkeypatch.context() as changed:
                changed.setattr(runs.profile, "approval_ref", "different")
                await refused(client, "next_step", goal="compare", **selection)
                await refused(client, "quote_training", **plan["calls"][-1]["arguments"])
            assert not (await tool(client, "list_runs", kind="training"))["items"]

    with operator(runs.settings, active_app=app) as remote:
        asyncio.run(exercise(remote))
    assert not cloud.calls


def test_mcp_guides_setup_without_approving_jobs(aws_managed, tmp_path, monkeypatch):
    seed, _, cloud, request = aws_managed
    path, result = connect(seed, cloud, monkeypatch, tmp_path)
    assert result.exit_code == 0
    settings = replace(seed.settings, managed_profile=path, apply_enabled=False)
    cloud.calls.clear()

    async def exercise(remote):
        async with stdio(remote, settings) as client:
            target = (await tool(client, "list_compute_targets"))["targets"][0]
            assert target["connected"] and target["customer_setup_only"] is True
            assert not target["training_available"] and not target["managed_training_available"]
            assert "customer_setup_only" in target["customer_preflight"]["blockers"]
            catalog = await tool(client, "training_catalog")
            assert catalog["customer_setup_only"] and not catalog["available"]
            pin = catalog["compute"]["profile_sha256"]
            guide = await tool(client, "next_step", goal="train")
            assert guide["title"] == "Verify customer compute"
            assert guide["calls"][-1]["tool"] == "verify_compute_connection"
            assert guide["calls"][-1]["arguments"]["profile_sha256"] == pin
            await refused(
                client,
                "quote_training",
                name="example",
                dataset=request.source.id,
                model=request.model,
                method="sft",
                inspect_only=True,
            )
            assert not cloud.calls
            receipt = await tool(
                client, "verify_compute_connection", model=request.model, profile_sha256=pin
            )
            assert receipt["customer_setup_only"] and receipt["status"] == "verified"
            assert receipt["model_files"]["status"] == "present"

    with operator(settings) as remote:
        asyncio.run(exercise(remote))
    assert [op for op, _ in cloud.calls] == READS


@pytest.mark.parametrize(
    "damage", ["directory", "tokenizer", "link", "empty", "index", "shards", "fifo", "oversized"]
)
def test_check_model_and_refuse_unusable_files_before_any_hold(bound, damage):
    _, runs, api, cloud, request = bound
    headers = {PIN: runs.profile_sha256()}
    before = runs.catalog()
    selection = {"model": request.model}
    root = runs.files.model_folder(runs.profile.models[0].model_dump())
    weight = root / "model.safetensors"
    body = request.model_dump(mode="json")
    assert api.post(ROOT + "/prepare", headers=headers, json=body).status_code == 200
    if damage == "directory":
        root.rename(root.with_name("absent"))
    elif damage == "tokenizer":
        (root / "tokenizer_config.json").unlink()
    elif damage == "link":
        weight.rename(root / "hidden-name")
        weight.symlink_to(root / "hidden-name")
    elif damage == "empty":
        weight.write_bytes(b"")
    elif damage == "shards":
        weight.rename(root / "model-00001-of-00002.safetensors")
    elif damage == "index":
        (root / "model.safetensors.index.json").write_text(
            json.dumps({"weight_map": {"private-name": "private.safetensors"}})
        )
    elif damage == "fifo":
        os.mkfifo(root / "hidden-name")
    elif damage == "oversized":
        with weight.open("wb") as stream:
            stream.truncate(5 * 1024**3 + 1)
    checked = api.post(VERIFY, headers=headers, json=selection)
    assert checked.status_code == 200
    assert checked.json()["status"] == "model_unavailable"
    assert checked.json()["model_files"] == {
        **selection,
        "status": "oversized" if damage == "oversized" else "unavailable",
    }
    inspected = api.post(ROOT + "/prepare?include_blocked=true", headers=headers, json=body)
    assert inspected.status_code == 200
    preview = inspected.json()
    assert preview["launch_blocked"] == {"reason": "model_files"}
    assert preview["next_action"] == "restore_model_files"
    assert not preview["reserved"] and "saved_model" not in preview
    for route in (ROOT + "/prepare", ROOT):
        denied = api.post(route, headers=headers, json=body)
        assert denied.status_code == 409
        assert "5 GiB" in denied.text if damage == "oversized" else "model" in denied.text
        for private in (str(root), "hidden-name", "private-name", "private.safetensors", ACCOUNT):
            assert private not in checked.text + denied.text
    assert runs.catalog() == before
    assert not runs.list()["items"] and not cloud.data
    assert all(name in READS for name, _ in cloud.calls)


@pytest.mark.parametrize("damage", ["missing", "changed", "inventory"])
def test_reward_receipt_required_for_registered_and_saved_inputs(bound, tmp_path, damage):
    _, runs, api, cloud, request = bound
    base = runs.profile.models[0]
    root = tmp_path / "rating"
    root.mkdir()
    for name in ("config.json", "tokenizer_config.json", "tokenizer.json", "model.safetensors"):
        (root / name).write_text("synthetic reward model")
    digest = write_manifest(root, "d" * 64, "synthetic", "rating")
    snapshot = inspect_model(root)["sha256"]
    reward = base.model_copy(
        update={
            "name": "rating",
            "kind": "reward-model",
            "sha256": snapshot,
            "reward_sha256": digest,
        }
    )
    runs.profile.models.append(reward)
    target = runs.files.model_folder(reward.model_dump())
    root.rename(target)
    headers = {PIN: runs.profile_sha256()}
    selection = {"model": "rating"}
    checked = api.post(VERIFY, headers=headers, json=selection)
    assert checked.status_code == 200 and checked.json()["model_files"]["status"] == "present"
    proposal = request.model_copy(update={"reward_model": "rating"})
    runs.files.check_training_files(proposal, base, None, None)
    manifest = target / "reward-manifest.json"
    if damage == "missing":
        manifest.unlink()
    elif damage == "changed":
        manifest.write_text("{}")
    else:
        (target / "extra.json").write_text("{}")
    checked = api.post(VERIFY, headers=headers, json=selection)
    assert checked.status_code == 200 and checked.json()["status"] == "model_unavailable"
    with pytest.raises(Conflict, match="reward model files"):
        runs.files.check_training_files(proposal, base, None, None)
    binding = {"run_id": "b" * 32, "sha256": snapshot, "reward_sha256": digest}
    saved = runs.files.folder(binding["run_id"]) / "output" / "merged"
    saved.parent.mkdir(parents=True)
    target.rename(saved)
    proposal = proposal.model_copy(update={"reward_model": "reward-" + binding["run_id"]})
    with pytest.raises(Conflict, match="reward model files"):
        runs.files.check_training_files(proposal, base, binding, None)
    assert all(name in READS for name, _ in cloud.calls)
    assert not runs.list()["items"]


def test_only_registered_models_and_approved_local_paths_are_read(bound, monkeypatch):
    _, runs, api, cloud, request = bound
    digest = runs.profile_sha256()
    headers = {PIN: digest}
    selection = {"model": request.model}
    assert api.post(VERIFY, headers=headers, json={"model": "unlisted"}).status_code == 409
    assert api.post(VERIFY, headers=headers, json={"model": "../local-file"}).status_code == 422
    assert (
        api.post(VERIFY, headers=headers, json={**selection, "path": "/missing"}).status_code == 422
    )
    assert not cloud.calls

    def unexpected(*args, **kwargs):
        pytest.fail("Weight bytes were read during the metadata check")

    monkeypatch.setattr("faraday_compute.model_snapshot.regular_digest", unexpected)
    receipt = api.post(VERIFY, headers=headers, json=selection).json()
    assert receipt["model_files"] == {**selection, "status": "present"}
    assert receipt["status"] == "verified"
    assert (
        api.post(
            ROOT + "/prepare", headers=headers, json=request.model_dump(mode="json")
        ).status_code
        == 200
    )
    args = [
        "verify-connection",
        str(runs.settings.managed_profile),
        "--workspace",
        "home",
        "--profile-sha256",
        digest,
        "--model",
        request.model,
    ]
    cli = CliRunner().invoke(managed, args)
    assert cli.exit_code == 0 and json.loads(cli.output)["model_files"] == receipt["model_files"]
    runs.files.model_folder(runs.profile.models[0].model_dump()).rename(runs.files.root / "missing")
    missing = CliRunner().invoke(managed, args)
    assert missing.exit_code == 1 and json.loads(missing.output)["status"] == "model_unavailable"
    assert not runs.list()["items"]


@pytest.mark.parametrize("change", ["missing", "changed"])
def test_post_approval_snapshot_failure_skips_gpu_and_frees_concurrency(bound, change):
    _, runs, api, cloud, request = bound
    headers = {PIN: runs.profile_sha256()}
    body = request.model_dump(mode="json")
    response = api.post(ROOT, headers=headers, json=body)
    assert response.status_code == 202
    key = response.json()["id"]
    hold = runs.catalog()["compute_allowance"]["held_usd"]
    assert float(hold) > 0
    weights = runs.files.model_folder(runs.profile.models[0].model_dump()) / "model.safetensors"
    if change == "missing":
        weights.unlink()
    else:
        weights.write_text("other weights")
    for _ in range(5):
        runs.controller.tick(key)
    end = runs.journal.get(key)
    assert end["phase"] == "failed" and end["result"]["cleanup_complete"]
    assert "model" in end["result"]["reason"].lower()
    assert not cloud.data and all(name in READS for name, _ in cloud.calls)
    with runs.store.connection() as db:
        assert runs.journal.operation(db, key, "training/Job") is None
    # Existing holds still require evidence. Never infer a zero charge from a missing receipt.
    after = runs.catalog()["compute_allowance"]
    assert not after["active_runs"] and after["held_usd"] == hold
    assert api.post(ROOT, headers=headers, json=body).json()["id"] == key
    assert len(runs.list()["items"]) == 1


def install_args(runs, request, source):
    return [
        "install-model",
        str(runs.settings.managed_profile),
        "--workspace",
        "home",
        "--profile-sha256",
        runs.profile_sha256(),
        "--model",
        request.model,
        "--source",
        str(source),
    ]


def test_cli_installs_exact_registered_snapshot_once_then_reuses(bound, tmp_path):
    _, runs, api, cloud, request = bound
    current = runs.catalog()
    target = runs.files.model_folder(runs.profile.models[0].model_dump())
    source = tmp_path / "source-snapshot"
    target.rename(source)
    args = install_args(runs, request, source)
    runner = CliRunner()
    first = runner.invoke(managed, args)
    assert first.exit_code == 0, first.output
    receipt = json.loads(first.output)
    assert receipt["model"] == request.model and receipt["status"] == "copied"
    assert receipt["files"] > 0 and receipt["bytes"] > 0 and receipt["sha256"] == target.name
    assert str(target) not in first.output and ACCOUNT not in first.output
    inode = target.stat().st_ino
    source.rename(tmp_path / "removed")
    second = runner.invoke(managed, args)
    assert second.exit_code == 0 and json.loads(second.output) == {**receipt, "status": "reused"}
    assert target.stat().st_ino == inode
    assert [op for op, _ in cloud.calls] == READS * 2
    assert runs.catalog() == current and not runs.list()["items"]
    again = api.post(VERIFY, headers={PIN: runs.profile_sha256()}, json={"model": request.model})
    assert again.json()["model_files"]["status"] == "present"
    accepted = api.post(
        ROOT, headers={PIN: runs.profile_sha256()}, json=request.model_dump(mode="json")
    )
    assert accepted.status_code == 202 and not cloud.data


@pytest.mark.parametrize(
    "problem",
    ["account", "profile", "unregistered", "symlink", "mismatch", "occupied", "mount", "overlap"],
)
def test_install_never_replaces_existing_files_or_copies_unapproved_sources(
    bound, tmp_path, monkeypatch, problem
):
    _, runs, _, cloud, request = bound
    target = runs.files.model_folder(runs.profile.models[0].model_dump())
    source = tmp_path / "local-private-source"
    target.rename(source)
    args = install_args(runs, request, source)
    if problem == "account":
        monkeypatch.setattr(
            cloud, "get_bucket_location", lambda **kw: {"LocationConstraint": "changed"}
        )
    elif problem == "profile":
        args[5] = "a" * 64
    elif problem == "unregistered":
        args[7] = "unknown"
    elif problem == "symlink":
        (source / "link").symlink_to(source / "model.safetensors")
    elif problem == "mismatch":
        (source / "model.safetensors").write_bytes(b"private")
    elif problem == "occupied":
        target.mkdir()
        (target / "marker").write_text("untouched")
    elif problem == "mount":
        runs.files.root.rename(tmp_path / "missing-volume")
    elif problem == "overlap":
        args[-1] = str(target.parent)
    result = CliRunner().invoke(managed, args)
    assert result.exit_code == 1, result.output
    assert ACCOUNT not in result.output and str(tmp_path) not in result.output
    if problem in {"profile", "unregistered"}:
        assert not cloud.calls
    if problem == "occupied":
        assert (
            list(target.iterdir()) == [target / "marker"]
            and (target / "marker").read_text() == "untouched"
        )
    else:
        assert not target.exists()
    assert not list(target.parent.glob(".faraday-*"))
    if problem == "mount":
        assert not runs.files.root.exists()
    assert not runs.list()["items"] and all(op in READS for op, _ in cloud.calls)


def test_serving_suggestion_keeps_overhead_cleanup_and_whole_second_rounding():
    rates = dict(rate=Decimal("1.515"), overhead=Decimal("0.10"), cleanup=1800)
    balance = Decimal("1.145502")
    limit = serving_preview_limit(available=balance, seconds=900, **rates)
    assert limit == 684
    assert stage_amounts(0, limit, serving_only=True, **rates)["serving"] <= balance
    assert stage_amounts(0, limit + 1, serving_only=True, **rates)["serving"] > balance
    for available in (Decimal(0), Decimal(2)):
        assert serving_preview_limit(available=available, seconds=900, **rates) is None
    assert serving_preview_limit(available=balance, seconds=600, **rates) is None


def test_studio_checkpoint_inference_preview_tracks_reuse_and_release(bound, monkeypatch):
    from test_managed_sagemaker import evaluating
    from test_mcp_guide import follow

    app, runs, api, cloud, request = bound
    run, endpoint = evaluating((runs, runs.controller.backend, cloud, request), monkeypatch)
    key = run["id"]
    runs.controller.tick(key)
    assert runs.get(key)["phase"] == "serving"
    path = f"{ROOT}/{key}/serve?prefer_warm=true&serving_requests=1"
    pin = runs.profile_sha256()
    artifact = api.get(f"/v1/trained-models/{key}").json()["artifact_sha256"]
    selected = dict(
        goal="infer",
        run_id=key,
        expected_profile_sha256=pin,
        expected_artifact_sha256=artifact,
        expected_workspace="home",
        expected_tenant=runs.settings.tenant,
    )
    wrong = "0" * 64
    assert api.get(path, headers={PIN: wrong}).status_code == 409
    assert api.get(path, headers=[(PIN, pin), (PIN, pin)]).status_code == 409
    assert api.get(path, headers={PIN: pin}).json()["action"] == "reuse"

    async def review(action):
        before = runs.catalog()
        async with stdio(remote, runs.settings, max_hold="99") as client:
            for change in (
                {"expected_profile_sha256": wrong},
                {"expected_artifact_sha256": wrong},
                {"expected_dev_sha256": wrong},
                {"dataset_id": wrong},
                {"goal": "runs"},
                {"run_id": None},
            ):
                await refused(client, "next_step", **(selected | change))
            plan = await tool(client, "next_step", **selected)
            checked = plan["model_check"]
            assert checked["profile_sha256"] == pin and checked["artifact_sha256"] == artifact
            assert checked["customer_compute"] == before["customer_compute"]
            assert plan["model_requests"] == 0 and not plan["reserved"]
            params = plan["calls"][0]["arguments"]
            assert params["inspect_only"] and params["serving_requests"] == 1
            if action == "start":
                assert before["serving_preview_seconds"] == 684
                assert checked["suggested_seconds"] == params["serving_seconds"] == 684
            assert params["expected_profile_sha256"] == pin
            assert params["expected_artifact_sha256"] == artifact
            for field in ("expected_profile_sha256", "expected_artifact_sha256"):
                await refused(client, "quote_serving", **(params | {field: wrong}))
            quote = (await follow(client, plan))["quote_serving"]
            assert quote["action"] == action and quote["inspect_only"] and not quote["reserved"]
            assert quote["profile_sha256"] == pin and quote["artifact_sha256"] == artifact
            assert quote["customer_compute"] == before["customer_compute"]
            assert (
                not quote["run_id"]
                and "approval_digest" not in quote
                and "quote_sha256" not in quote
            )
            assert ACCOUNT not in str(quote)
            if action in {"reuse", "inspect"}:
                assert quote["serving"]["session_id"] == key
                assert quote["additional_compute_hold_usd"] == "0.000000"
                if action == "inspect":
                    assert quote["next_action"] == "review_session"
                    assert quote["serving"]["state"] == "budget_unavailable"
                    assert quote["serving"]["available"] is False
            else:
                assert quote["serving_requests"] == 1 and float(quote["total_hold_usd"]) > 0
                assert quote["host_limit"]["status"] == "within_limit"
        after = runs.catalog()
        for name in ("inference_allowance", "compute_allowance"):
            assert before[name] == after[name]
        assert len(runs.list()["items"]) == 1

    with operator(runs.settings, active_app=app) as remote:
        asyncio.run(review("reuse"))
        with runs.store.connection() as db:
            db.execute("UPDATE inference_budgets SET enabled=0")
        assert api.get(path, headers={PIN: pin}).status_code == 409
        assert api.get(path + "&include_blocked=true", headers={PIN: wrong}).status_code == 409
        asyncio.run(review("inspect"))
        with runs.store.connection() as db:
            db.execute("UPDATE inference_budgets SET enabled=1")
        runs.stop(key, "operator")
        runs.controller.tick(key)
        cloud.objects.pop(endpoint)
        for _ in range(5):
            runs.controller.tick(key)
        assert runs.get(key)["phase"] == "stopped"
        capacity = runs.journal.capacity_with_holds

        def limited(db, profile):
            allowance, holds = capacity(db, profile)
            allowance["available_usd"] = str(runs._amounts(0, 684, serving_from=True)["serving"])
            return allowance, holds

        monkeypatch.setattr(runs.journal, "capacity_with_holds", limited)
        asyncio.run(review("start"))
    assert sum(name == "create_endpoint" for name, _ in cloud.calls) == 1


def test_mcp_file_check_stays_on_selected_profile(bound):
    app, runs, _, cloud, request = bound

    async def exercise(remote):
        async with stdio(remote, runs.settings) as client:
            args = {"profile_sha256": runs.profile_sha256()}
            await refused(client, "verify_compute_connection", model="unlisted", **args)
            assert not cloud.calls
            receipt = await tool(client, "verify_compute_connection", model=request.model, **args)
            assert receipt["model_files"] == {"model": request.model, "status": "present"}
            runs.files.model_folder(runs.profile.models[0].model_dump()).rename(
                runs.files.root / "missing"
            )
            result = await tool(client, "verify_compute_connection", model=request.model, **args)
            assert (
                result["status"] == "model_unavailable"
                and result["model_files"]["status"] == "unavailable"
            )
            assert str(runs.files.root) not in str(result)
            quote = dict(
                name="example",
                dataset=request.source.id,
                model=request.model,
                method="sft",
                serving_requests=2,
            )
            preview = await tool(client, "quote_training", inspect_only=True, **quote)
            assert preview["launch_blocked"] == {"reason": "model_files"}
            assert preview["next_action"] == "restore_model_files"
            assert not preview["reserved"] and "approval_digest" not in preview
            assert "request_fit" not in preview and "stage_budget" not in preview
            await refused(client, "quote_training", **quote)

    with operator(runs.settings, active_app=app) as remote:
        asyncio.run(exercise(remote))
    assert [op for op, _ in cloud.calls] == READS * 2
    assert not runs.list()["items"]


def test_operator_verification_is_pinned_and_reads_only(bound):
    _, runs, api, cloud, _ = bound
    backend = runs.controller.backend
    backend._guard_checks["existing-job"] = 1
    before = api.get(ROOT + "/catalog").json()
    digest = before["compute"]["profile_sha256"]
    headers = {PIN: digest}
    for invalid in ({}, {PIN: "a" * 64}, [(PIN, digest), (PIN, digest)]):
        assert api.post(VERIFY, headers=invalid).status_code == 409
    assert not cloud.calls
    response = api.post(VERIFY, headers=headers)
    assert response.status_code == 200, response.text
    assert response.headers["cache-control"] == "no-store"
    receipt = response.json()
    assert datetime.fromisoformat(receipt.pop("checked_at")).tzinfo == UTC
    assert receipt == dict(
        status="verified",
        customer_compute=before["customer_compute"],
        profile_sha256=digest,
        project=before["project"],
        checks=[
            "workload_identity",
            "bucket_owner",
            "bucket_region",
            "public_access_block",
            "encryption",
        ],
    )
    assert ACCOUNT not in response.text and runs.profile.compute.aws.bucket not in response.text
    assert [op for op, _ in cloud.calls] == READS
    assert all(payload["ExpectedBucketOwner"] == ACCOUNT for _, payload in cloud.calls[1:])
    assert backend._guard_checks == {"existing-job": 1}
    assert before == api.get(ROOT + "/catalog").json()
    assert not runs.list()["items"]

    profile = runs.settings.managed_profile
    untouched = profile.read_bytes()
    args = ["verify-connection", str(profile), "--workspace", "home", "--profile-sha256"]
    runner = CliRunner()
    for values in ([*args, "0" * 64], [*args[:3], "ws-" + "1" * 16, args[4], digest]):
        assert runner.invoke(managed, values).exit_code == 1
    assert [op for op, _ in cloud.calls] == READS
    cli = runner.invoke(managed, [*args, digest])
    assert cli.exit_code == 0, cli.output
    result = json.loads(cli.output)
    result.pop("checked_at")
    assert result == receipt
    assert profile.read_bytes() == untouched
    assert [op for op, _ in cloud.calls] == READS * 2


@pytest.mark.parametrize("failure", READS)
def test_operator_rechecks_drift_without_exposing_provider_errors(bound, monkeypatch, failure):
    _, runs, api, cloud, _ = bound
    headers = {PIN: runs.profile_sha256()}
    assert api.post(VERIFY, headers=headers).status_code == 200

    def changed(**kwargs):
        if failure == "get_caller_identity":
            return {"Account": "changed", "Arn": "do-not-display"}
        if failure == "get_bucket_location":
            return {"LocationConstraint": "different"}
        if failure == "get_public_access_block":
            return {"PublicAccessBlockConfiguration": {"BlockPublicAcls": False}}
        raise OSError("do-not-display")

    with monkeypatch.context() as m:
        m.setattr(cloud, failure, changed)
        bad = api.post(VERIFY, headers=headers)
        assert bad.status_code == 409
        assert "do-not-display" not in bad.text and ACCOUNT not in bad.text
    assert api.post(VERIFY, headers=headers).status_code == 200
    assert not runs.list()["items"]


def test_only_one_live_check_and_no_stale_success(bound, monkeypatch):
    _, runs, api, cloud, _ = bound
    pin = runs.profile_sha256()
    headers = {PIN: pin}
    entered, release = Event(), Event()
    original = cloud.get_bucket_location

    def pause(**kwargs):
        entered.set()
        assert release.wait(5)
        return original(**kwargs)

    monkeypatch.setattr(cloud, "get_bucket_location", pause)
    with ThreadPoolExecutor(max_workers=1) as pool:
        future = pool.submit(api.post, VERIFY, headers=headers)
        try:
            assert entered.wait(5)
            assert api.post(VERIFY, headers=headers).status_code == 409
            runs.profile.project = "different"
        finally:
            release.set()
        assert future.result(timeout=5).status_code == 409
    assert [op for op, _ in cloud.calls] == READS


def test_mcp_verification_reuses_selected_workspace_without_gpu(bound):
    app, runs, _, cloud, _ = bound

    async def exercise(remote):
        async with stdio(remote, runs.settings) as client:
            catalog = await tool(client, "training_catalog")
            digest = catalog["compute"]["profile_sha256"]
            await refused(client, "verify_compute_connection", profile_sha256="b" * 64)
            assert not cloud.calls
            result = await tool(client, "verify_compute_connection", profile_sha256=digest)
            assert result["customer_compute"] == catalog["customer_compute"]
            assert result["profile_sha256"] == digest and result["status"] == "verified"
            assert result["workspace_id"] == "home" and result["compute_target"] == "default"
            assert ACCOUNT not in str(result)

    with operator(runs.settings, active_app=app) as remote:
        asyncio.run(exercise(remote))
    assert [op for op, _ in cloud.calls] == READS
    assert not runs.list()["items"]


@pytest.mark.parametrize("stage", ["before_upload", "before_training"])
def test_verified_destination_drift_stops_dispatch(bound, monkeypatch, stage):
    _, runs, api, cloud, request = bound
    headers = {PIN: runs.profile_sha256()}
    assert api.post(VERIFY, headers=headers).status_code == 200
    response = api.post(ROOT, headers=headers, json=request.model_dump(mode="json"))
    assert response.status_code == 202, response.text
    run = response.json()["id"]
    changed = []
    original = cloud.get_bucket_location

    def check_location(**kwargs):
        if stage == "before_upload" or cloud.data:
            changed.append(True)
            return {"LocationConstraint": "changed"}
        return original(**kwargs)

    monkeypatch.setattr(cloud, "get_bucket_location", check_location)
    for _ in range(5):
        runs.controller.tick(run)
    assert changed
    assert bool(cloud.data) == (stage == "before_training")
    assert not any(op in {"create_training_job", "create_endpoint"} for op, _ in cloud.calls)
    end = runs.journal.get(run)
    assert end["phase"] == "failed" and end["result"]["cleanup_complete"]
    with runs.store.connection() as db:
        assert runs.journal.operation(db, run, "training/Job") is None


def test_stale_storage_rejects_new_work_before_budget_but_existing_receipts_replay(
    bound, monkeypatch
):
    _, runs, api, cloud, request = bound
    headers = {PIN: runs.profile_sha256()}
    before = api.get(ROOT + "/catalog").json()
    body = request.model_dump(mode="json")

    def stale(**kwargs):
        return {"LocationConstraint": "changed"}

    with monkeypatch.context() as m:
        m.setattr(cloud, "get_bucket_location", stale)
        assert api.post(ROOT, headers=headers, json=body).status_code == 409
    assert before == api.get(ROOT + "/catalog").json()
    assert not runs.list()["items"]
    created = api.post(ROOT, headers=headers, json=body)
    assert created.status_code == 202, created.text
    cloud.calls.clear()
    monkeypatch.setattr(cloud, "get_bucket_location", stale)
    assert api.post(ROOT, headers=headers, json=body).json()["id"] == created.json()["id"]
    assert api.post(ROOT, headers=headers, json={**body, "name": "different"}).status_code == 409
    assert not cloud.calls and len(runs.list()["items"]) == 1


def test_unknown_customer_job_is_recovered_without_duplicate_creation(bound, monkeypatch):
    _, runs, api, cloud, request = bound
    headers = {PIN: runs.profile_sha256()}
    response = api.post(ROOT, headers=headers, json=request.model_dump(mode="json"))
    assert response.status_code == 202
    run = response.json()["id"]
    cloud.accept_then_timeout = cloud.hidden = True
    for _ in range(3):
        runs.controller.tick(run)
    assert sum(op == "create_training_job" for op, _ in cloud.calls) == 1

    def forbidden(**kwargs):
        pytest.fail("Resolve the existing job before authorizing anything new")

    monkeypatch.setattr(cloud, "get_bucket_location", forbidden)
    cloud.hidden = False
    runs.controller.tick(run)
    assert runs.get(run)["phase"] == "training"
    assert sum(op == "create_training_job" for op, _ in cloud.calls) == 1


@pytest.mark.parametrize("retain", [False, True])
@pytest.mark.parametrize("with_pairs", [False, True])
def test_company_profile_rechecks_storage_and_review_before_training(
    bound, monkeypatch, retain, with_pairs
):
    from test_reviewed_uploads import upload

    from faraday_compute.managed_models import ManagedProfile, ManagedRunOptions

    _, runs, api, cloud, _ = bound
    doc = runs.profile.model_dump(mode="json")
    flag = "reviewed_dpo" if with_pairs else "reviewed_sft_only"
    doc[flag] = True
    doc["compute"]["aws"].update(
        synthetic_only=False, customer_sft_only=not with_pairs, customer_preferences=with_pairs
    )
    doc["models"][0]["methods"] = ["sft", "dpo"] if with_pairs else ["sft"]
    runs.profile = ManagedProfile.model_validate(doc)
    catalog = api.get(ROOT + "/catalog").json()
    assert catalog[flag] is True and catalog["customer_uploads"] is True
    headers = {PIN: runs.profile_sha256()}
    body = upload()
    if with_pairs:
        for row in body["rows"]:
            row["rejected"] = "wrong"
    route = "/v1/data/reviewed-uploads"
    if retain:
        body["approve_retained_copy"] = True
        route = "/v1/data/eval-suites"
    assert api.post(route, json=body).status_code == 409
    assert not cloud.calls
    with monkeypatch.context() as changed:
        changed.setattr(cloud, "get_bucket_location", lambda **kw: {"LocationConstraint": "other"})
        assert api.post(route, headers=headers, json=body).status_code == 409
    assert not any(
        d.get("reviewed_upload") for d in api.get("/v1/data/workspace").json()["artifacts"]
    )
    if not with_pairs:
        paired = {**body, "rows": [dict(r, rejected="wrong") for r in body["rows"]]}
        assert api.post(route, headers=headers, json=paired).status_code == 409
    cloud.calls.clear()
    saved = api.post(route, headers=headers, json=body)
    assert saved.status_code == 201, saved.text
    assert [op for op, _ in cloud.calls] == READS
    dataset = saved.json()["dataset"]["id"]
    plan = ManagedRunOptions(name="company", dataset=dataset, method="auto")
    quote = runs.prepare(plan)
    assert not quote["reserved"]
    assert quote["request"]["recipe"]["method"] == ("dpo" if with_pairs else "sft")
    source = dict(kind="datasets", id=dataset, evidence_kind="customer")
    with pytest.raises(Conflict):
        runs.require_source_policy(source, "reward" if with_pairs else "dpo")
    with pytest.raises(Conflict):
        runs.require_source_policy({**source, "trace_source": True}, "sft")
    store = runs.drafts.artifacts
    metadata = store.metadata
    with monkeypatch.context() as changed:
        changed.setattr(
            store, "metadata", lambda *a, **kw: {**metadata(*a, **kw), "reviewed_upload": False}
        )
        with pytest.raises(Conflict):
            runs.prepare(plan)
    assert not runs.list()["items"]


def test_mcp_aws_reviewed_pairs_bind_upload_and_quote_to_one_profile(bound, monkeypatch):
    from test_mcp_guide import follow
    from test_workspace_mcp import REVIEW

    from faraday_compute.managed_models import ManagedProfile

    app, runs, _, cloud, _ = bound
    doc = runs.profile.model_dump(mode="json")
    doc["reviewed_dpo"] = True
    doc["compute"]["aws"].update(synthetic_only=False, customer_preferences=True)
    doc["models"][0]["methods"] = ["sft", "dpo"]
    runs.profile = ManagedProfile.model_validate(doc)

    async def exercise(remote):
        async with stdio(remote, runs.settings) as client:
            target = (await tool(client, "list_compute_targets"))["targets"][0]
            assert target["reviewed_dpo"] is True and target["customer_preferences"]
            catalog = await tool(client, "training_catalog")
            assert catalog["reviewed_dpo"] and not catalog["customer_sft_only"]
            pin = catalog["compute"]["profile_sha256"]
            pairs = "group,prompt,answer,rejected\n" + "".join(
                f"{i},Check item {i},I can check shipping today.,It will arrive today.\n"
                for i in range(8)
            )
            paste = dict(evidence_kind="customer", content=pairs, clean=True)
            review = REVIEW | {"project": catalog["project"], "approve_retained_copy": False}

            async def preview(**kw):
                result = await tool(client, "preview_paste", **paste, **kw)
                assert result["pairs"] and result["recommendation"]["method"] == "dpo"
                return dict(
                    **review,
                    preview_id=result["preview_id"],
                    expected_preview_sha256=result["preview_sha256"],
                )

            await refused(client, "save_data", **await preview())
            approved = await preview(profile_sha256=pin)
            with monkeypatch.context() as changed:
                changed.setattr(runs.profile, "approval_ref", "new policy")
                await refused(client, "save_data", **approved)
            assert not cloud.calls
            approved = await preview(profile_sha256=pin)
            saved = await tool(client, "save_data", **approved)
            assert [op for op, _ in cloud.calls] == READS
            dataset = saved["dataset"]["id"]
            plan = await tool(
                client,
                "next_step",
                goal="train",
                dataset_id=dataset,
                expected_profile_sha256=pin,
            )
            quote = (await follow(client, plan))["quote_training"]
            assert quote["request"]["recipe"]["method"] == "dpo"
            assert quote["compute"]["profile_sha256"] == pin
            assert quote["data_origin"] == "customer" and quote["reserved"] is False
            assert quote["inspect_only"] and "approval_digest" not in quote
            assert (await tool(client, "training_catalog")) == catalog

    with operator(runs.settings, active_app=app) as remote:
        asyncio.run(exercise(remote))
    assert [op for op, _ in cloud.calls] == READS and not runs.list()["items"]
