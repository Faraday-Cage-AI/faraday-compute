import json

import pytest

from faraday_compute.data import read_dataset
from faraday_compute.models import TrainingSpec
from faraday_compute.reward_artifact import file_digest, verify_reward, write_manifest


def test_reward_manifest_binds_weights_and_feedback(tmp_path):
    (tmp_path / "model.safetensors").write_bytes(b"unit test placeholder")
    digest = write_manifest(tmp_path, "a" * 64, "synthetic", "test-preferences")
    assert verify_reward(tmp_path, digest)["feedback_origin"] == "synthetic"
    (tmp_path / "model.safetensors").write_bytes(b"changed")
    with pytest.raises(ValueError, match="integrity"):
        verify_reward(tmp_path, digest)


@pytest.mark.parametrize("attack", ["extra", "path", "symlink", "origin"])
def test_reward_artifact_rejects_unverified_inputs(tmp_path, attack):
    model = tmp_path / "model.safetensors"
    model.write_bytes(b"unit test placeholder")
    write_manifest(tmp_path, "a" * 64, "synthetic", "test-preferences")
    manifest = tmp_path / "reward-manifest.json"
    body = json.loads(manifest.read_text())
    if attack == "extra":
        (tmp_path / "unverified.bin").write_bytes(b"extra")
    elif attack == "path":
        body["files"]["../escape"] = body["files"].pop("model.safetensors")
    elif attack == "symlink":
        model.rename(tmp_path / "target")
        model.symlink_to(tmp_path / "target")
    else:
        body["feedback_origin"] = "unknown"
    manifest.write_text(json.dumps(body))
    with pytest.raises(ValueError):
        verify_reward(tmp_path, file_digest(manifest))


def test_rlhf_specs_require_reward_and_review_provenance(training):
    body = training.model_dump()
    with pytest.raises(ValueError, match="feedback origin"):
        TrainingSpec.model_validate({**body, "method": "reward"})
    with pytest.raises(ValueError, match="reward-model volume"):
        TrainingSpec.model_validate({**body, "method": "grpo"})
    complete = {
        **body,
        "method": "grpo",
        "reward_model_pvc": "reward",
        "reward_model_path": "/rewards/model",
        "reward_model_sha256": "a" * 64,
    }
    with pytest.raises(ValueError, match="divisible"):
        TrainingSpec.model_validate({**complete, "gradient_accumulation_steps": 1})
    with pytest.raises(ValueError, match="leave room"):
        TrainingSpec.model_validate({**complete, "max_completion_length": body["max_length"]})
    with pytest.raises(ValueError, match="only apply"):
        TrainingSpec.model_validate({**complete, "method": "sft"})


def test_reward_and_grpo_data_contracts_reject_ambiguous_training_data(tmp_path):
    path = tmp_path / "preferences.jsonl"
    path.write_text(json.dumps({"prompt": "question", "chosen": "same", "rejected": "same"}))
    with pytest.raises(ValueError, match="identical"):
        read_dataset(path, "reward")
    path.write_text(json.dumps({"prompt": "question", "completion": "must not leak"}))
    with pytest.raises(ValueError, match="fields"):
        read_dataset(path, "grpo")
