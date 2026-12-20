"""File/lineage integrity tests; real optimizer/export checks live in training CPU CI."""

import json
import shutil
from uuid import uuid4

import pytest

from faraday_compute.source_data import encode, sha
from faraday_compute.training_artifact import MANIFEST, binding_for, finalize, verify


@pytest.fixture
def output(tmp_path):
    root = tmp_path / "output"
    model, adapter = root / "merged", root / "adapter"
    model.mkdir(parents=True)
    adapter.mkdir()
    for name, content in {
        "config.json": "{}",
        "tokenizer_config.json": "{}",
        "tokenizer.json": "{}",
        "model.safetensors": "synthetic file-integrity fixture; not usable model weights",
    }.items():
        (model / name).write_text(content)
    (adapter / "adapter_config.json").write_text("{}")
    (adapter / "adapter_model.safetensors").write_text("synthetic adapter bytes")
    spec = {
        "tenant": "demo",
        "method": "sft",
        "dataset_sha256": "a" * 64,
        "base_model_sha256": "b" * 64,
        "max_steps": 2,
    }
    binding = binding_for(uuid4().hex, spec)
    report = {
        **{key: spec[key] for key in ("method", "dataset_sha256", "base_model_sha256")},
        "rows": 3,
        "steps": 2,
        "training_loss": 0.75,
        "status": "completed_pending_evaluation",
        "exported": True,
        "model_path": str(model),
        "adapter_path": str(adapter),
    }
    return root, binding, report


def test_artifact_is_portable_bound_to_actual_files_and_never_overwritten(output, tmp_path):
    root, binding, report = output
    artifact = finalize(root, binding, report)
    assert artifact["kind"] == "causal-lm" and artifact["state"] == "requires_evaluation"
    assert str(root) not in json.dumps(artifact)
    destination = tmp_path / "downloaded"
    shutil.copytree(root, destination)
    assert verify(destination, binding, artifact["sha256"]) == artifact
    with pytest.raises(FileExistsError):
        finalize(root, binding, report)


@pytest.mark.parametrize("part", ["merged/model.safetensors", "adapter/adapter_model.safetensors"])
def test_changed_exported_weights_cannot_reach_downstream_stages(output, part):
    root, binding, report = output
    artifact = finalize(root, binding, report)
    (root / part).write_text("different model")
    with pytest.raises(ValueError, match="files changed"):
        verify(root, binding, artifact["sha256"])


def test_wrong_run_or_receipt_is_rejected(output):
    root, binding, report = output
    artifact = finalize(root, binding, report)
    with pytest.raises(ValueError, match="identity mismatch"):
        verify(root, binding, "c" * 64)
    with pytest.raises(ValueError, match="authorized run"):
        verify(root, binding.model_copy(update={"run_id": uuid4().hex}), artifact["sha256"])


@pytest.mark.parametrize(
    "change",
    [
        {"dataset_sha256": "c" * 64},
        {"base_model_sha256": "c" * 64},
        {"steps": 3},
        {"steps": 0},
        {"training_loss": float("nan")},
        {"exported": False},
        {"status": "no_reward_signal"},
    ],
)
def test_incomplete_or_mismatched_training_cannot_create_a_receipt(output, change):
    root, binding, report = output
    with pytest.raises(ValueError):
        finalize(root, binding, {**report, **change})
    assert not (root / MANIFEST).exists()


def test_receipt_cannot_claim_evaluation_passed(output):
    root, binding, report = output
    artifact = finalize(root, binding, report)
    artifact["state"] = "passed"
    artifact["sha256"] = sha(encode({k: v for k, v in artifact.items() if k != "sha256"}))
    (root / MANIFEST).write_bytes(encode(artifact))
    with pytest.raises(ValueError, match="authorized run"):
        verify(root, binding, artifact["sha256"])


def test_export_links_and_unexpected_adapter_files_are_rejected(output, tmp_path):
    root, binding, report = output
    target = root / "adapter" / "adapter_model.safetensors"
    target.unlink()
    external = tmp_path / "external"
    external.write_text("must not become an exported artifact")
    target.symlink_to(external)
    with pytest.raises(OSError):
        finalize(root, binding, report)
    target.unlink()
    target.write_text("adapter")
    (root / "adapter" / "private.key").write_text("synthetic test data")
    with pytest.raises(ValueError, match="complete LoRA adapter"):
        finalize(root, binding, report)


def test_rule_or_synthetic_reward_cannot_be_labeled_human_rlhf(output):
    root, binding, report = output
    report.update(
        method="grpo",
        feedback_origin="synthetic",
        feedback_ref="synthetic fixture",
        reward_model_sha256="d" * 64,
        learning_kind="rlhf",
    )
    with pytest.raises(ValueError, match="verified reward provenance"):
        finalize(root, binding.model_copy(update={"method": "grpo"}), report)


def test_training_contract_is_checked_before_loading_weights(output):
    from faraday_compute.compute_policy import CLOUD_REQUIRED, cloud_only
    from faraday_compute.training import train, verify_training_inputs

    _, binding, _ = output
    spec = {
        "tenant": binding.tenant,
        "method": binding.method,
        "dataset_sha256": binding.dataset_sha256,
        "base_model_sha256": binding.base_model_sha256,
        "max_steps": binding.max_steps,
    }
    config = {**spec, "artifact_binding": binding.model_dump(), "output_path": "unused"}
    config["max_steps"] += 1
    with pytest.raises(ValueError, match="authorized artifact binding"):
        verify_training_inputs(config)
    with pytest.raises(
        ValueError, match=CLOUD_REQUIRED if cloud_only() else "authorized artifact binding"
    ):
        train(config)


def test_aws_adapter_export_verifies_receipt_without_copying_merged_weights(
    output, tmp_path, monkeypatch
):
    from pathlib import Path

    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[1]))
    from deploy.aws.improvement.train import export_adapter
    from faraday_compute.training_artifact import verify_adapter

    root, binding, report = output
    artifact = finalize(root, binding, report)
    destination = tmp_path / "sagemaker"
    destination.mkdir()
    export_adapter(root, destination, binding, artifact["sha256"])
    assert not (destination / "merged").exists()
    assert verify_adapter(destination, binding, artifact["sha256"]) == artifact
    (root / "adapter/adapter_model.safetensors").write_text("changed")
    with pytest.raises(ValueError, match="files changed"):
        export_adapter(root, tmp_path / "rejected", binding, artifact["sha256"])


def test_order_recipe_is_bound_to_training_evidence(output):
    root, binding, report = output
    assert "order_balance" not in binding.model_dump()
    configured = binding.model_copy(update={"order_balance": "v1"})
    with pytest.raises(ValueError, match="authorized"):
        finalize(root, configured, report)
    manifest = finalize(root, configured, {**report, "order_balance": "v1"})
    assert manifest["binding"]["order_balance"] == manifest["training"]["order_balance"] == "v1"
    with pytest.raises(ValueError):
        verify(root, binding, manifest["sha256"])


@pytest.mark.parametrize("grades", ["", "a", "BA", "AA", "A-D", "AB?"])
def test_reject_ambiguous_order_coverage(output, grades):
    root, binding, report = output
    with pytest.raises(ValueError):
        finalize(
            root,
            binding.model_copy(update={"order_balance": "v1"}),
            {**report, "order_balance": "v1", "order_grades": grades},
        )
