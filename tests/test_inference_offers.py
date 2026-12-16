import io
import json
import tarfile
import time
from unittest.mock import Mock

import pytest
from fastapi.testclient import TestClient
from test_inference_study import receipt
from test_inference_study import study as study

from faraday_compute.api import create_app
from faraday_compute.efficiency.dispatch import check, dispatch, receive
from faraday_compute.efficiency.offers import Approval, approve, offers, review
from faraday_compute.efficiency.runs import overview, save
from faraday_compute.efficiency.study import digest, load_study

JOB = "fc-managed-test"
API = "/v1/operator/inference-study"


@pytest.fixture
def plan(study):
    folder, settings = study
    target = folder / "sagemaker" / JOB
    target.mkdir(parents=True)
    config, stamp = load_study(folder, "demo")
    params = dict(
        digests={
            "adapter_config.json": "c" * 64,
            "adapter_model.safetensors": "b" * 64,
            "prompts.jsonl": config.prompts_sha256,
        },
        base_sha256="a" * 64,
        max_tokens=8,
    )
    save(target / "settings.json", params)
    job = dict(
        TrainingJobName=JOB,
        RoleArn="arn:aws:iam::123456789012:role/execution",
        EnableNetworkIsolation=True,
        AlgorithmSpecification=dict(
            TrainingImage="test@sha256:" + "a" * 64,
            ContainerEntrypoint=["python", "/opt/ml/input/data/code/train.py"],
        ),
        StoppingCondition=dict(MaxRuntimeInSeconds=900, MaxPendingTimeInSeconds=1800),
        InputDataConfig=[
            dict(ChannelName=c, DataSource={"S3DataSource": {"S3Uri": "s3://private/" + c}})
            for c in ("model", "data", "code")
        ],
        OutputDataConfig=dict(S3OutputPath="s3://private/out/"),
        ResourceConfig=dict(InstanceType="ml.g5.2xlarge", InstanceCount=1, VolumeSizeInGB=80),
    )
    package = dict(
        study=stamp,
        model="test",
        settings=digest(target / "settings.json"),
        hourly_usd=2,
        reserved_cents=100,
        expires=int(time.time()) + 600,
        region="us-east-1",
        request=job,
    )
    save(target / "launch.json", package)
    return folder, settings, target, package


def test_prepared_only_and_single_use(plan):
    folder, settings, target, p = plan
    with TestClient(create_app(settings)) as client:
        item = API + "/sagemaker"
        assert client.post(item, json={}).status_code == 401
        client.headers["Authorization"] = "Bearer " + settings.token
        reply = client.get(API)
        chosen = reply.json()["offers"][0]
        assert "s3://" not in reply.text and "execution" not in reply.text
        body = dict(job=chosen["job"], plan=chosen["plan"], approved=True)
        assert client.post(item, json=dict(body, approved=False)).status_code == 409
        assert client.post(item, json=dict(body, plan="a" * 64)).status_code == 409
        assert client.post(item, json=dict(body, job="../bad")).status_code == 422
        assert client.post(item, json=dict(body, instance="large")).status_code == 422
        assert client.post(item, json=body).status_code == 202
        assert client.post(item, json=body).status_code == 409
        assert offers(folder, "demo")[0]["state"] == "queued"


def test_expired_or_changed_offer_cannot_start(plan):
    folder, _, target, p = plan
    consent = Approval(job=JOB, plan=digest(target / "launch.json"), approved=True)
    for altered in (
        dict(p, reserved_cents=1),
        dict(p, expires=1),
        dict(p, request=dict(p["request"], EnableNetworkIsolation=False)),
        dict(p, request=dict(p["request"], RetryStrategy={"MaximumRetryAttempts": 3})),
    ):
        save(target / "launch.json", altered)
        assert offers(folder, "demo") == []
        with pytest.raises(ValueError):
            approve(folder, "demo", consent)
    assert not (target / "approval").exists()


def artifact(settings):
    entry = receipt()
    del entry["device"], entry["compute"]
    row = json.dumps(
        dict(
            settings=settings,
            base="a" * 64,
            adapter="b" * 64,
            hardware="test",
            compute="bfloat16",
            passes=[entry],
            errors=[],
        )
    ).encode()
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w:gz") as z:
        info = tarfile.TarInfo("./replay.json")
        info.size = len(row)
        z.addfile(info, io.BytesIO(row))
    buf.seek(0)
    return buf


def test_ambiguous_creation_recovery_never_resubmits(plan):
    folder, _, target, p = plan
    consent = Approval(job=JOB, plan=digest(target / "launch.json"), approved=True)
    approve(folder, "demo", consent)
    sdk = Mock()
    client = sdk.create_client.return_value
    client.get_caller_identity.return_value = {"Account": "000000000000"}
    with pytest.raises(ValueError):
        dispatch(folder, "demo", JOB, sdk)
    assert not (target / "claimed").exists()
    client.get_caller_identity.return_value = {"Account": "123456789012"}
    client.create_training_job.side_effect = TimeoutError
    with pytest.raises(TimeoutError):
        dispatch(folder, "demo", JOB, sdk)
    with pytest.raises(FileExistsError):
        dispatch(folder, "demo", JOB, sdk)
    status = dict(
        p["request"],
        TrainingJobStatus="Completed",
        BillableTimeInSeconds=120,
        ModelArtifacts={"S3ModelArtifacts": f"s3://private/out/{JOB}/output/model.tar.gz"},
    )
    client.describe_training_job.return_value = status
    client.get_object.return_value = {"Body": artifact(p["settings"])}
    dispatch(folder, "demo", JOB, sdk, resume=True)
    dispatch(folder, "demo", JOB, sdk, resume=True)
    client.create_training_job.assert_called_once_with(**p["request"])
    completed = offers(folder, "demo")[0]
    assert completed["state"] == "completed"
    assert completed["result_id"] == overview(folder, "demo")["runs"][0]["id"]
    assert overview(folder, "demo")["runs"][0]["job_usd"] == pytest.approx(120 * 2 / 3600)
    _, launch, _ = review(folder, "demo", JOB)
    with pytest.raises(ValueError):
        check(launch, dict(status, RoleArn="wrong"))
    with pytest.raises(ValueError):
        receive(
            target,
            launch,
            dict(status, ModelArtifacts={"S3ModelArtifacts": "s3://another/a"}),
            client,
        )
