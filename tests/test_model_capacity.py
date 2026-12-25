import json
from typing import get_args

import pytest
from pydantic import ValidationError
from test_managed_sagemaker import aws_managed as aws_managed
from typer.testing import CliRunner

from faraday_compute.managed_cli import managed
from faraday_compute.managed_sagemaker_models import SageMakerCompute, SageMakerInstance
from faraday_compute.model_capacity import GIB, snapshot_capacity
from faraday_compute.serving_devices import SHARDED_HOSTS


def capacity(size):
    return snapshot_capacity(
        {"bytes": size, "sha256": "a" * 64, "files": {"model.safetensors": {"bytes": size}}}
    )


def test_automatic_storage_and_gpu_estimates():
    small = capacity(GIB)
    assert (
        set(small["candidate_instances"]) == set(get_args(SageMakerInstance)) - SHARDED_HOSTS.keys()
    )
    assert small["storage"] == dict(
        volume_gib=30, max_artifact_bytes=4 * GIB, use_training_archive=False
    )
    large = capacity(16_077_844_234)
    assert large["storage"] == dict(
        volume_gib=63, max_artifact_bytes=20 * GIB, use_training_archive=True
    )
    assert "ml.g6e.2xlarge" in large["candidate_instances"]
    assert "ml.g6.xlarge" not in capacity(28 * GIB)["candidate_instances"]
    bigger = capacity(60 * GIB)
    assert bigger["storage"]["max_artifact_bytes"] > 64 * GIB
    assert "ml.g7e.4xlarge" in bigger["candidate_instances"]
    assert "ml.p5.4xlarge" in bigger["candidate_instances"]
    assert "ml.g6e.4xlarge" not in bigger["candidate_instances"]
    assert not capacity(128 * GIB)["candidate_instances"]
    with pytest.raises(ValueError, match="larger storage"):
        capacity(150 * GIB)


def test_archive_bound_tracks_disk_and_direct_mode(aws_managed):
    runs, *_ = aws_managed
    aws = runs.profile.compute.aws.model_dump()
    original = dict(aws)
    settings = {**aws, **capacity(60 * GIB)["storage"], "instance_types": ["ml.g7e.4xlarge"]}
    assert SageMakerCompute.model_validate(settings).max_artifact_bytes == 76 * GIB
    for override in (dict(use_training_archive=False), dict(volume_gib=30)):
        with pytest.raises(ValidationError, match="direct reuse"):
            SageMakerCompute.model_validate({**settings, **override})
    assert original == runs.profile.compute.aws.model_dump()


def test_size_command_is_a_read_only_snapshot_check(tmp_path):
    source = tmp_path / "source"
    source.mkdir()
    for name in ("config.json", "tokenizer_config.json", "tokenizer.json", "model.safetensors"):
        (source / name).write_bytes(b"synthetic")
    result = CliRunner().invoke(managed, ["size-model", str(source)])
    assert result.exit_code == 0, result.output
    assert json.loads(result.stdout)["weights_bytes"] == 9
    assert len(list(source.iterdir())) == 4
    assert str(tmp_path) not in result.stdout


def test_multi_gpu_hosting_estimate_is_opt_in():
    size = 162_681_825_999
    snapshot = {"bytes": size, "sha256": "a" * 64, "files": {"model.safetensors": {"bytes": size}}}
    plan = snapshot_capacity(snapshot, hosting=True)
    assert plan["gpus_per_instance"] == {"ml.g7e.12xlarge": 2}
    assert plan["storage"] == {"volume_gib": 160, "format": "S3Prefix"}
    with pytest.raises(ValueError, match="larger storage"):
        snapshot_capacity(snapshot)


def test_sharded_profiles_are_explicit(aws_managed):
    runs, *_ = aws_managed
    compute = runs.profile.compute
    spec = compute.model_dump()
    aws = spec["aws"]
    for name, count in SHARDED_HOSTS.items():
        cfg = {**aws, "instance_types": [name]}
        assert (
            type(compute)
            .model_validate({**spec, "aws": cfg, "gpu_count": count})
            .aws.serving_gpu_count
            == count
        )
        with pytest.raises(ValidationError, match="matching GPU"):
            type(compute).model_validate({**spec, "aws": cfg})
        with pytest.raises(ValidationError, match="same GPU count"):
            SageMakerCompute.model_validate({**aws, "instance_types": [name, "ml.g6.xlarge"]})
        with pytest.raises(ValidationError, match="ordinary batches"):
            SageMakerCompute.model_validate({**cfg, "reuse_batch_prefix": True})
