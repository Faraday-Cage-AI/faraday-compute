import io
import json
import shutil
import zipfile
from contextlib import nullcontext
from dataclasses import replace
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from typer.testing import CliRunner

from faraday_compute.api import create_app
from faraday_compute.cli import app
from faraday_compute.compute_policy import CLOUD_REQUIRED, cloud_only
from faraday_compute.environment_data import EnvironmentStore
from faraday_compute.environment_demo import example
from faraday_compute.model_snapshot import inspect_model
from faraday_compute.reward_artifact import write_manifest
from faraday_compute.service import Service
from faraday_compute.source_demo import run_data_demo
from faraday_compute.store import Conflict
from faraday_compute.training import train, verify_training_inputs
from faraday_compute.training_draft_models import (
    BOUND_FIELDS,
    TrainingDraftCreate,
    TrainingDraftPlan,
)
from faraday_compute.training_drafts import TRAINING_FILES, TrainingDrafts
from faraday_compute.training_inputs import TrainingInputs, stage_inputs


@pytest.fixture
def local_model(tmp_path):
    # Synthetic byte fixtures exercise copying and identity, not model compatibility.
    root = tmp_path / "approved-model"
    root.mkdir()
    for name, data in {
        "config.json": b"{}",
        "tokenizer.json": b"{}",
        "tokenizer_config.json": b"{}",
        "model.safetensors": b"synthetic",
    }.items():
        (root / name).write_bytes(data)
    return root


@pytest.fixture
def make_inputs(settings, service, training, local_model):
    store = EnvironmentStore(settings.data_dir / settings.tenant / "sources")
    spec, content = example(settings.tenant)
    environment = store.build_environment(spec, content)
    dataset = run_data_demo(settings.data_dir / "example-input", store, settings.tenant)["dataset"]
    drafts = TrainingDrafts(settings, service)

    def make(method="sft_env", pinned=True):
        source = environment if method in ("sft_env", "grpo_env") else dataset
        draft = drafts.create(
            TrainingDraftCreate(
                spec={
                    "name": "staged-learning",
                    "method": method,
                    "source": {"kind": source["kind"], "id": source["id"]},
                    "model_choice": "Synthetic local model; no publisher identity claim",
                }
            )
        )
        setup = {k: v for k, v in training.model_dump().items() if k not in BOUND_FIELDS}
        setup.update(
            compute_budget={
                "gpu_hourly_usd": 1,
                "max_compute_usd": 2,
                "price_ref": "Synthetic fixture",
            },
            base_model_sha256=inspect_model(local_model)["sha256"] if pinned else None,
        )
        if method == "reward":
            setup.update(feedback_origin="synthetic", feedback_ref="Reviewed synthetic fixture")
        elif method == "grpo":
            reward = settings.data_dir / "approved-reward"
            reward.mkdir(exist_ok=True)
            (reward / "model.safetensors").write_bytes(b"synthetic reward")
            setup.update(
                reward_model_pvc="reward",
                reward_model_path="/rewards/model",
                reward_model_sha256=write_manifest(reward, "a" * 64, "synthetic", "fixture"),
            )
        plan = drafts.plan(
            draft["id"], TrainingDraftPlan(expected_digest=draft["digest"], setup=setup)
        )
        package = settings.data_dir / (plan["id"] + ".zip")
        package.write_bytes(TrainingInputs(service).package(plan["id"]))
        return plan, package, source

    return make


def volumes(tmp_path):
    roots = [tmp_path / name for name in ("mounted-model", "mounted-data", "mounted-reward")]
    for root in roots:
        root.mkdir(exist_ok=True)
    return roots


@pytest.mark.parametrize("method", TRAINING_FILES)
def test_bound_inputs_stage_reuse_verify_and_exclude_holdouts(
    make_inputs, local_model, tmp_path, service, driver, method
):
    plan, package, source = make_inputs(method)
    model, data, reward = volumes(tmp_path)
    extra = (
        {"reward_volume": reward, "reward_source": tmp_path / "approved-reward"}
        if method == "grpo"
        else {}
    )
    with zipfile.ZipFile(package) as archive:
        assert set(archive.namelist()) == {"training-inputs.json", "training.jsonl"}
    report = stage_inputs(package, plan["digest"], model, data, model_source=local_model, **extra)
    assert report["copies"] == {
        "model": "copied",
        "data": "copied",
        **({"reward": "copied"} if extra else {}),
    }
    assert report["training_rows"] == source["counts"]["train"]
    assert report["model_digest_bound_to_plan"]
    assert not report["cluster_verified"] and not report["workload_started"]
    assert (
        Path(report["paths"]["data"]).relative_to(data).as_posix()
        == f"{source['id']}/{TRAINING_FILES[method]}"
    )
    assert not list(data.rglob("*test*")) and not list(data.rglob("*dev*"))
    assert Path(report["paths"]["data"]).stat().st_mode & 0o777 == 0o640
    retry = stage_inputs(package, plan["digest"], model, data, model_source=local_model, **extra)
    assert set(retry["copies"].values()) == {"reused"}
    extra.pop("reward_source", None)
    verified = stage_inputs(package, plan["digest"], model, data, verify_only=True, **extra)
    assert verified["status"] == "local_inputs_verified" and not verified["copies"]
    assert service.get(plan["id"])["status"] == "draft" and driver.applies == 0
    assert service.store.events(plan["id"])[-1]["action"] == "training_inputs_exported"


def test_staging_refuses_wrong_model_existing_data_and_missing_volumes(
    make_inputs, local_model, tmp_path
):
    plan, package, source = make_inputs()
    model, data, _ = volumes(tmp_path)
    (local_model / "model.safetensors").write_bytes(b"changed")
    with pytest.raises(ValueError, match="SHA-256 mismatch"):
        stage_inputs(package, plan["digest"], model, data, model_source=local_model)
    assert not list(model.iterdir()) and not list(data.iterdir())
    (local_model / "model.safetensors").write_bytes(b"synthetic")
    target = data / source["id"] / "train.grpo.jsonl"
    target.parent.mkdir()
    target.write_text("different")
    with pytest.raises(Conflict, match="Existing training data differs"):
        stage_inputs(package, plan["digest"], model, data, model_source=local_model)
    assert not list(model.iterdir()) and target.read_text() == "different"
    with pytest.raises(ValueError, match="already be mounted"):
        stage_inputs(package, plan["digest"], tmp_path / "absent", data, model_source=local_model)


@pytest.mark.parametrize("mutation", ["digest", "data", "path", "plan_id", "extra", "duplicate"])
def test_package_tampering_never_writes_volumes(make_inputs, local_model, tmp_path, mutation):
    plan, package, _ = make_inputs()
    model, data, _ = volumes(tmp_path)
    with zipfile.ZipFile(package) as archive:
        manifest, content = (
            json.loads(archive.read("training-inputs.json")),
            archive.read("training.jsonl"),
        )
    if mutation == "path":
        manifest["plan"]["spec"]["base_model_path"] = "/models/../../escape"
    if mutation == "plan_id":
        manifest["plan"]["id"] = "c" * 32
    if mutation == "data":
        content += b"changed"
    with zipfile.ZipFile(package, "w") as archive:
        archive.writestr("training-inputs.json", json.dumps(manifest))
        archive.writestr("training.jsonl", content)
        if mutation in ("extra", "duplicate"):
            with pytest.warns(UserWarning) if mutation == "duplicate" else nullcontext():
                archive.writestr(
                    "training.jsonl" if mutation == "duplicate" else "../escape", b"attack"
                )
    with pytest.raises(ValueError):
        stage_inputs(
            package,
            "0" * 64 if mutation == "digest" else plan["digest"],
            model,
            data,
            model_source=local_model,
        )
    assert not list(model.iterdir()) and not list(data.iterdir())


def test_legacy_unpinned_model_requires_explicit_local_digest(make_inputs, local_model, tmp_path):
    plan, package, _ = make_inputs(pinned=False)
    model, data, _ = volumes(tmp_path)
    with pytest.raises(ValueError, match="Pin base_model_sha256"):
        stage_inputs(package, plan["digest"], model, data, model_source=local_model)
    report = stage_inputs(
        package,
        plan["digest"],
        model,
        data,
        model_source=local_model,
        model_digest=inspect_model(local_model)["sha256"],
    )
    assert not report["model_digest_bound_to_plan"]
    assert any("new plan" in item for item in report["remaining"])


def test_symlinks_overlap_and_drift_are_rejected(make_inputs, local_model, tmp_path):
    plan, package, _ = make_inputs()
    model, data, _ = volumes(tmp_path)
    link = model / plan["spec"]["base_model_path"].removeprefix("/models/")
    link.symlink_to(local_model, target_is_directory=True)
    with pytest.raises(ValueError, match="symbolic links"):
        stage_inputs(package, plan["digest"], model, data, model_source=local_model)
    link.unlink()
    with pytest.raises(ValueError, match="non-overlapping"):
        stage_inputs(package, plan["digest"], model, model, model_source=local_model)
    report = stage_inputs(package, plan["digest"], model, data, model_source=local_model)
    (Path(report["paths"]["model"]) / "extra.json").write_text("unreviewed")
    with pytest.raises(ValueError, match="SHA-256 mismatch"):
        stage_inputs(package, plan["digest"], model, data, verify_only=True)


def test_model_integrity_is_checked_before_training_imports(local_model, monkeypatch):
    digest = inspect_model(local_model)["sha256"]
    (local_model / "model.safetensors").write_bytes(b"corrupt")
    config = {"method": "sft", "base_model_path": str(local_model), "base_model_sha256": digest}
    with pytest.raises(ValueError, match="SHA-256 mismatch"):
        verify_training_inputs(config)
    with pytest.raises(ValueError, match=CLOUD_REQUIRED if cloud_only() else "SHA-256 mismatch"):
        train(config)
    (local_model / "unsafe").symlink_to(local_model / "config.json")
    with pytest.raises(ValueError, match="symbolic links"):
        inspect_model(local_model)


def test_private_api_download_and_corruption_errors(settings, service, make_inputs, monkeypatch):
    plan, _, source = make_inputs()
    client = TestClient(create_app(settings, service))
    route = f"/v1/plans/{plan['id']}/training-inputs"
    assert client.get(route).status_code == 401
    client.headers["Authorization"] = f"Bearer {settings.token}"
    result = client.get(route)
    assert result.status_code == 200 and result.json()["source"]["id"] == source["id"]
    assert result.headers["Cache-Control"] == "no-store"
    download = client.get(route + "/download")
    assert download.status_code == 200 and download.headers["Cache-Control"] == "no-store"
    with zipfile.ZipFile(io.BytesIO(download.content)) as archive:
        assert len(archive.namelist()) == 2
    assert service.store.events(plan["id"])[-1]["detail"]["actor"] == "operator-token"
    with pytest.raises(KeyError):
        TrainingInputs(Service(replace(settings, tenant="other"))).describe(plan["id"])

    def unavailable(*args):
        raise OSError("private-storage-canary")

    monkeypatch.setattr(TrainingInputs, "prepare", unavailable)
    response = client.get(route)
    assert response.status_code == 503 and "private-storage-canary" not in response.text


def test_cli_exports_stages_and_verifies_with_no_operator_connection(
    settings, make_inputs, local_model, tmp_path, monkeypatch
):
    plan, _, _ = make_inputs("sft")
    for key, value in {
        "FARADAY_DATA_DIR": str(settings.data_dir),
        "FARADAY_TENANT": settings.tenant,
        "FARADAY_KUBE_CONTEXT": settings.context,
    }.items():
        monkeypatch.setenv(key, value)
    runner = CliRunner()
    inspected = runner.invoke(app, ["train", "inspect-model", str(local_model)])
    assert inspected.exit_code == 0, inspected.output
    assert json.loads(inspected.output)["base_model_sha256"] == plan["spec"]["base_model_sha256"]
    package = tmp_path / "cli-inputs.zip"
    exported = runner.invoke(app, ["train", "inputs", plan["id"], str(package)])
    assert exported.exit_code == 0, exported.output
    assert package.stat().st_mode & 0o777 == 0o600
    assert runner.invoke(app, ["train", "inputs", plan["id"], str(package)]).exit_code == 1
    model, data, _ = volumes(tmp_path)
    args = [
        str(package),
        "--expected-plan-digest",
        plan["digest"],
        "--model-volume",
        str(model),
        "--data-volume",
        str(data),
    ]
    monkeypatch.delenv("FARADAY_KUBE_CONTEXT")
    monkeypatch.setenv("FARADAY_DATA_DIR", str(tmp_path / "no-operator-store"))
    staged = runner.invoke(app, ["train", "stage", *args, "--model-source", str(local_model)])
    assert staged.exit_code == 0, staged.output
    verified = runner.invoke(app, ["train", "verify-inputs", *args])
    assert verified.exit_code == 0, verified.output
    assert json.loads(verified.output)["status"] == "local_inputs_verified"
    assert not (tmp_path / "no-operator-store").exists()


def test_interrupted_copy_is_not_published_and_retry_completes(
    make_inputs, local_model, tmp_path, monkeypatch
):
    plan, package, _ = make_inputs()
    model, data, _ = volumes(tmp_path)
    original = shutil.copyfileobj

    def interrupted(source, destination, length):
        destination.write(b"partial")
        raise OSError("Synthetic interrupted copy")

    monkeypatch.setattr(shutil, "copyfileobj", interrupted)
    with pytest.raises(OSError, match="interrupted copy"):
        stage_inputs(package, plan["digest"], model, data, model_source=local_model)
    assert not list(model.iterdir()) and not list(data.iterdir())
    monkeypatch.setattr(shutil, "copyfileobj", original)
    assert (
        stage_inputs(package, plan["digest"], model, data, model_source=local_model)["copies"][
            "model"
        ]
        == "copied"
    )


def test_exports_recheck_source_and_require_audit(settings, service, make_inputs):
    plan, _, source = make_inputs()
    client = TestClient(
        create_app(settings, service), headers={"Authorization": f"Bearer {settings.token}"}
    )
    route = f"/v1/plans/{plan['id']}/training-inputs/download"
    with service.store.connection() as db:
        db.execute("""CREATE TRIGGER fail_input_audit BEFORE INSERT ON events
            WHEN NEW.action='training_inputs_exported'
            BEGIN SELECT RAISE(ABORT,'private-audit-canary'); END""")
    response = client.get(route)
    assert response.status_code == 503 and "private-audit-canary" not in response.text
    with service.store.connection() as db:
        db.execute("DROP TRIGGER fail_input_audit")
    path = (
        settings.data_dir
        / settings.tenant
        / "sources"
        / source["kind"]
        / source["id"]
        / "train.grpo.jsonl"
    )
    path.write_text("changed source")
    assert client.get(route).status_code == 422
    path.unlink()
    assert client.get(route).status_code == 404
