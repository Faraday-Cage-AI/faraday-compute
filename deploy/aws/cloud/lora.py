"""One isolated Qwen3 LoRA recipe. Neither paths nor commands come from clients."""

import hashlib
import os
from contextlib import closing
from decimal import Decimal
from pathlib import Path

from deploy.qualification import gpu, verify

from . import capacity as aws_capacity
from . import routing
from .access import aws

WORKLOAD = "qwen3-4b-lora-balance-v1"
DEVICES = {
    "ml.g6.xlarge": "NVIDIA L4",
    "ml.g6.2xlarge": "NVIDIA L4",
    "ml.g5.xlarge": "NVIDIA A10G",
    "ml.g5.4xlarge": "NVIDIA A10G",
}
STAGES = {
    "Starting": "Starting GPU",
    "Pending": "Waiting for capacity",
    "Downloading": "Loading weights",
    "Training": "Training and evaluating",
    "Uploading": "Saving checkpoint",
    "Stopping": "Stopping",
}


def binding(item, profile):
    """Never run this image with another recipe or a user-selected entrypoint."""
    worker = gpu.sha(Path(gpu.__file__))
    if (
        item["workload_id"] != WORKLOAD
        or item["provider"] != "aws"
        or item["sku"] not in DEVICES
        or item["region"] != os.environ["AWS_REGION"]
        or not os.environ["JOB_ROLE"]
        or profile["operation"] != "train"
        or profile["image"] != os.environ["LORA_IMAGE"]
        or profile["worker_sha"] != worker
        or worker != os.environ["LORA_WORKER"]
        or not 300 <= profile["runtime_s"] <= 1200
    ):
        raise ValueError("Unapproved training recipe")
    return {"recipe": WORKLOAD, "worker_sha": worker}


def capacity(plan, options, eligible, work):
    """Only pool independently admitted, equally capped variants of this exact run."""
    choices = []
    for key, option in options.items():
        runtime = eligible.get(key)
        if (
            not runtime
            or runtime.get("recipe") != WORKLOAD
            or any(plan[k] != v for k, v in runtime.items())
        ):
            continue
        result = routing.select(dict(work, options=[option]), {"aws"})["choice"]
        if result:
            choices.append(
                dict(
                    sku=option["sku"],
                    hourly_usd=option["hourly_usd"],
                    estimate_usd=result["total_usd"],
                )
            )
    if not choices or len({v["sku"] for v in choices}) != len(choices):
        raise ValueError("Missing or ambiguous GPU price")
    return sorted(choices, key=lambda v: (v["sku"] != plan["sku"], v["estimate_usd"]))


def spec(job):
    # A bounded, reviewed entrypoint verifies the script before importing anything from S3.
    worker = job["worker_sha"]
    if (
        job["recipe"] != WORKLOAD
        or job["operation"] != "train"
        or worker != os.environ["LORA_WORKER"]
        or job["image"] != os.environ["LORA_IMAGE"]
    ):
        raise ValueError("Worker changed")
    entry = (
        "import hashlib,pathlib,runpy;p='/opt/ml/input/data/code/gpu.py';"
        f"hashlib.sha256(pathlib.Path(p).read_bytes()).hexdigest()=='{worker}' or exit(1);"
        "runpy.run_path(p,run_name='__main__')"
    )

    def channel(name, key):
        return dict(
            ChannelName=name,
            InputMode="File",
            DataSource=dict(
                S3DataSource=dict(
                    S3DataType="S3Prefix",
                    S3Uri="s3://" + os.environ["POLICY_BUCKET"] + "/" + key,
                    S3DataDistributionType="FullyReplicated",
                )
            ),
        )

    return dict(
        TrainingJobName="fc-batch-" + job["job_id"],
        RoleArn=os.environ["JOB_ROLE"],
        InputDataConfig=[
            channel("model", os.environ["LORA_MODEL"]),
            channel("code", f"studio-cloud/workers/{worker}/"),
        ],
        AlgorithmSpecification=dict(
            TrainingImage=job["image"],
            TrainingInputMode="File",
            ContainerEntrypoint=["python", "-I", "-c", entry],
        ),
        Environment=dict(
            DO_NOT_TRACK="1",
            HF_DATASETS_OFFLINE="1",
            HF_HOME="/tmp/huggingface",
            HF_HUB_DISABLE_TELEMETRY="1",
            HF_HUB_OFFLINE="1",
            OMP_NUM_THREADS="4",
            ORDER_PROTOCOL="balance",
            TOKENIZERS_PARALLELISM="false",
            USE_HUB_KERNELS="0",
            WANDB_MODE="disabled",
        ),
        EnableNetworkIsolation=True,
        EnableManagedSpotTraining=False,
        OutputDataConfig=dict(S3OutputPath=os.environ["OUTPUT_PREFIX"]),
        StoppingCondition=dict(MaxRuntimeInSeconds=job["runtime_s"], MaxPendingTimeInSeconds=1800),
        ResourceConfig=dict(
            InstancePreferences=[dict(InstanceType=c["sku"]) for c in job["capacity"]],
            InstanceCount=1,
            VolumeSizeInGB=80,
        ),
    )


def receipt(job, row, device):
    key = f"studio-cloud/results/{job['handle']}/output/model.tar.gz"
    bucket = os.environ["POLICY_BUCKET"]
    location = row["ModelArtifacts"]["S3ModelArtifacts"]
    if location != f"s3://{bucket}/{key}":
        raise ValueError("Wrong artifact")
    response = aws("s3").get_object(Bucket=bucket, Key=key)
    with closing(response["Body"]) as stream:
        raw = stream.read(verify.MAX_BYTES + 1)
    if response.get("ServerSideEncryption") not in ("AES256", "aws:kms"):
        raise ValueError("Unencrypted receipt")
    return verified_result(job, raw, DEVICES[device])


def verified_result(job, raw, expected_gpu):
    result = verify.verify(raw, "balance")
    if result["gpu"] != expected_gpu or result["worker_sha256"] != job["worker_sha"]:
        raise ValueError("Unverified result")
    test = result["lora"]
    return dict(
        model=gpu.MODEL,
        gpu=expected_gpu,
        steps=result["steps"],
        training_seconds=round(result["train_and_validate_s"], 3),
        correct=test["correct"],
        samples=test["count"],
        base_correct=result["base"]["correct"],
        false_ship=test["false_ship"],
        p50_ms=test["p50_ms"],
        p95_ms=test["p95_ms"],
        checkpoint_sha256=result["adapter_sha256"],
        archive_sha256=hashlib.sha256(raw).hexdigest(),
        test_sha256=result["test_sha"],
        protocol="balance",
        synthetic_only=True,
    )


def check_termination(row):
    """Never count a terminal job as released while retention is unresolved."""
    warm = row.get("WarmPoolStatus")
    if warm is None and not row["ResourceConfig"].get("KeepAlivePeriodInSeconds"):
        return
    if not warm or warm.get("Status") != "Terminated":
        raise ValueError("SageMaker worker termination unconfirmed")


def inspect(job, stop):
    """A terminated rental alone cannot attest to an evaluated checkpoint."""
    expected = spec(job)
    name = expected["TrainingJobName"]
    if job["handle"] != name:
        raise ValueError("Unknown job")
    sm = aws("sagemaker")
    row = sm.describe_training_job(TrainingJobName=name)
    config = row["ResourceConfig"]
    slots = {v["sku"]: v for v in job["capacity"]}
    sku = config.get("SelectedInstanceType")
    if (
        any(row.get(k) != expected[k] for k in ("TrainingJobName", "RoleArn", "Environment"))
        or row.get("EnableNetworkIsolation") is not True
        or (
            not stop
            and (
                row.get("EnableManagedSpotTraining")
                or config.get("KeepAlivePeriodInSeconds")
                or config.get("TrainingPlanArn")
            )
        )
        or any(config.get(k) != v for k, v in expected["ResourceConfig"].items())
        or config.get("SelectedInstanceCount", 1) != 1
        or (sku and sku not in slots)
        or any(
            row["AlgorithmSpecification"].get(k) != v
            for k, v in expected["AlgorithmSpecification"].items()
        )
        or any(
            row["StoppingCondition"].get(k) != v for k, v in expected["StoppingCondition"].items()
        )
        or row["OutputDataConfig"]["S3OutputPath"] != expected["OutputDataConfig"]["S3OutputPath"]
        or {
            c["ChannelName"]: c["DataSource"]["S3DataSource"]["S3Uri"]
            for c in row["InputDataConfig"]
        }
        != {
            c["ChannelName"]: c["DataSource"]["S3DataSource"]["S3Uri"]
            for c in expected["InputDataConfig"]
        }
    ):
        raise ValueError("Unexpected SageMaker job")
    status = row["TrainingJobStatus"]
    updates = {"stage": STAGES.get(row.get("SecondaryStatus"), "Waiting for provider")}
    if sku:
        updates["selected_sku"] = sku
    if status == "InProgress" and stop:
        sm.stop_training_job(TrainingJobName=name)
        return "stopping", dict(updates, stage="Stop requested")
    if status in ("InProgress", "Stopping"):
        return ("running" if status == "InProgress" else "stopping"), updates
    check_termination(row)
    if not stop and job.get("fleet_fallback") is True and aws_capacity.refused(row):
        return "unavailable", dict(stage="AWS confirmed no allocation")
    billed = row.get("BillableTimeInSeconds")
    if sku and type(billed) is int and billed >= 0:
        updates.update(
            billable_seconds=billed,
            compute_usd=round(
                float(routing.number(slots[sku]["hourly_usd"]) * Decimal(billed) / 3600), 6
            ),
        )
    if status in ("Failed", "Stopped"):
        return status.lower(), dict(updates, stage="Job " + status.lower())
    if status != "Completed" or not sku or not updates.get("billable_seconds"):
        raise ValueError("Awaiting completion receipt")
    try:
        result = receipt(job, row, sku)
    except (ValueError, KeyError, TypeError, ArithmeticError, IndexError, EOFError):
        return "failed", dict(updates, stage="Checkpoint verification failed")
    return "completed", dict(updates, stage="Checkpoint verified", result=result)
