"""Freeze AWS create requests and independent cleanup before paid dispatch."""

import json
from datetime import UTC, datetime
from decimal import Decimal

from .managed_files import read_file
from .managed_sagemaker_models import L4_TYPES
from .source_data import encode, sha
from .store import Conflict

RUN_TAG = "faraday.compute/managed-run"
CONTRACT_TAG = "faraday.compute/contract-sha256"


def instance_order(aws, run, stage):
    # Existing runs retain their original priority, including after a controller restart.
    allowed = aws.instance_types
    if stage == "serving" and run.get("serving_from", {}).get("l4_only"):
        allowed = [name for name in allowed if name in L4_TYPES]
        if not allowed:
            raise Conflict("This workspace has no approved L4 instance")
    if selected := run.get("request", {}).get("instance_type"):
        if selected not in allowed:
            raise Conflict("The requested GPU instance is not approved for this run")
        return [selected]
    if "gpu_rates" not in run:
        return allowed
    rates = run["gpu_rates"][stage]
    return sorted(allowed, key=lambda name: Decimal(rates[name]))


def job_name(backend, run, role):
    suffix = "t" if role == "training" else "s"
    return f"{backend.aws.prefix}-{run['id']}-{suffix}"


def envelope(backend, run, role, kind, request, deadline):
    body = {
        "kind": kind,
        "run_id": run["id"],
        "role": role,
        "name": job_name(backend, run, role),
        "deadline": deadline,
        "request": request,
    }
    digest = sha(encode(body))
    if kind != "Schedule":
        request["Tags"] = [
            {"Key": RUN_TAG, "Value": run["id"]},
            {"Key": "faraday.compute/tenant", "Value": run["tenant"]},
            {"Key": CONTRACT_TAG, "Value": digest},
        ]
    return body


def schedule(backend, run, role, deadline):
    name = job_name(backend, run, role)
    action, argument = (
        ("stopTrainingJob", "TrainingJobName")
        if role == "training"
        else ("deleteEndpoint", "EndpointName")
    )
    request = {
        "Name": name,
        "ClientToken": sha(encode({"name": name, "deadline": deadline})),
        "ScheduleExpression": "at("
        + datetime.fromtimestamp(deadline, UTC).strftime("%Y-%m-%dT%H:%M:%S")
        + ")",
        "ScheduleExpressionTimezone": "UTC",
        "FlexibleTimeWindow": {"Mode": "OFF"},
        "State": "ENABLED",
        "ActionAfterCompletion": "NONE",
        "Target": {
            "Arn": "arn:aws:scheduler:::aws-sdk:sagemaker:" + action,
            "RoleArn": backend.aws.cleanup_role_arn,
            "Input": json.dumps({argument: name}),
            "RetryPolicy": {
                "MaximumRetryAttempts": 185,
                "MaximumEventAgeInSeconds": backend.aws.cleanup_seconds,
            },
        },
    }
    return envelope(backend, run, role, "Schedule", request, deadline)


def training_contracts(backend, run, deadline):
    aws = backend.aws
    name = job_name(backend, run, "training")
    prefix = backend.storage.prefix(run)
    request = {
        "TrainingJobName": name,
        "RoleArn": aws.execution_role_arn,
        "AlgorithmSpecification": {
            "TrainingImage": backend.runs.profile.compute.worker_image,
            "TrainingInputMode": "File",
            "ContainerEntrypoint": ["python", "-m", "faraday_compute.sagemaker_training"],
        },
        "InputDataConfig": [
            {
                "ChannelName": channel,
                "DataSource": {
                    "S3DataSource": {
                        "S3DataType": "S3Prefix",
                        "S3Uri": backend.storage.uri(key),
                        "S3DataDistributionType": "FullyReplicated",
                    }
                },
                "InputMode": "File",
            }
            for channel, key in backend.storage.channels(run).items()
        ],
        "OutputDataConfig": {"S3OutputPath": backend.storage.uri(prefix + "/outputs/")},
        "ResourceConfig": {
            "InstancePreferences": [
                {"InstanceType": x} for x in instance_order(aws, run, "training")
            ],
            "InstanceCount": 1,
            "VolumeSizeInGB": aws.volume_gib,
        },
        "StoppingCondition": {
            "MaxRuntimeInSeconds": run["request"]["training_timeout_seconds"],
            "MaxPendingTimeInSeconds": aws.pending_seconds,
        },
        "EnableNetworkIsolation": True,
        "EnableManagedSpotTraining": False,
        # Omitting RetryStrategy disables opt-in job replay. AWS rejects zero.
        "Environment": {
            "FARADAY_TRAINING_CONFIG_SHA256": run["result"]["training_input"]["config_sha256"],
            "HF_HUB_OFFLINE": "1",
            "HF_DATASETS_OFFLINE": "1",
            "HF_HUB_DISABLE_TELEMETRY": "1",
            "DO_NOT_TRACK": "1",
            "WANDB_MODE": "disabled",
            "TOKENIZERS_PARALLELISM": "false",
            "OMP_NUM_THREADS": "4",
        },
    }
    return [
        backend.storage.inputs(run),
        schedule(backend, run, "training", deadline),
        envelope(backend, run, "training", "Job", request, deadline),
    ]


def serving_contracts(backend, run, deadline):
    aws = backend.aws
    name = job_name(backend, run, "candidate")
    base = run.get("serving_from", {}).get("evaluation_only") == "base"
    archive = backend.storage.base_inputs(run) if base else backend.storage.serving_archive(run)
    limits = json.loads(read_file(backend.runs.files.folder(run["id"]) / "control/limits.json"))
    limits["generation_timeout_seconds"] = min(limits["generation_timeout_seconds"], 25)
    if aws.enable_thinking is not None:
        limits["enable_thinking"] = aws.enable_thinking
    if aws.serving_precision != "native":
        limits["serving_precision"] = aws.serving_precision
    if aws.serving_attention != "eager":
        limits["serving_attention"] = aws.serving_attention
    if (width := aws.evaluation_width(run)) > 1:
        limits["evaluation_batch_size"] = width
        if aws.reuse_batch_prefix:
            limits["reuse_batch_prefix"] = True
            if aws.reuse_mixed_prefixes:
                limits["reuse_mixed_prefixes"] = aws.reuse_mixed_prefixes
    if (width := aws.inference_width(run)) > 1:
        limits["inference_batch_size"] = width
        if aws.continuous_batching:
            limits["continuous_batching"] = True
    # Freeze the operator selection at admission, including for a resumed run.
    image = aws.serving_image
    if "serving_digest" in run:
        image = image.split("@", 1)[0] + "@" + run["serving_digest"]
    uri = backend.storage.uri(backend.storage.model_prefix(run) if base else archive["key"])
    source = (
        {
            "ModelDataSource": {
                "S3DataSource": {
                    "S3Uri": uri,
                    "S3DataType": "S3Prefix",
                    "CompressionType": "None",
                }
            }
        }
        if base
        else {"ModelDataUrl": uri}
    )
    if "output_etag" in archive:
        source = {
            "ModelDataSource": {
                "S3DataSource": {
                    "S3Uri": uri,
                    "S3DataType": "S3Object",
                    "CompressionType": "Gzip",
                    "ETag": archive["output_etag"],
                }
            }
        }
    model = {
        "ModelName": name,
        "ExecutionRoleArn": aws.execution_role_arn,
        "EnableNetworkIsolation": True,
        "PrimaryContainer": {
            "Image": image,
            **source,
            "Environment": {
                "FARADAY_ARTIFACT_SHA256": run["result"]["artifact"]["sha256"],
                **({"FARADAY_EVALUATION_BASE_SHA256": run["model"]["sha256"]} if base else {}),
                "FARADAY_SERVING_LIMITS": json.dumps(limits, separators=(",", ":")),
                "HF_HUB_OFFLINE": "1",
                "HF_DATASETS_OFFLINE": "1",
                "HF_HUB_DISABLE_TELEMETRY": "1",
                "DO_NOT_TRACK": "1",
                "HF_HOME": "/tmp/huggingface",
                "TOKENIZERS_PARALLELISM": "false",
                "OMP_NUM_THREADS": "4",
            },
        },
    }
    config = {
        "EndpointConfigName": name,
        "ProductionVariants": [
            {
                "VariantName": "managed",
                "ModelName": name,
                "InitialInstanceCount": 1,
                "InitialVariantWeight": 1.0,
                "InstancePools": [
                    {"InstanceType": value, "Priority": index + 1}
                    for index, value in enumerate(instance_order(aws, run, "serving"))
                ],
                "InferenceAmiVersion": aws.inference_ami,
                "VariantInstanceProvisionTimeoutInSeconds": aws.provision_seconds,
                "ModelDataDownloadTimeoutInSeconds": aws.download_seconds,
                "ContainerStartupHealthCheckTimeoutInSeconds": aws.startup_seconds,
            }
        ],
    }
    return [
        archive,
        schedule(backend, run, "candidate", deadline),
        envelope(backend, run, "candidate", "Model", model, deadline),
        envelope(backend, run, "candidate", "EndpointConfig", config, deadline),
        envelope(
            backend,
            run,
            "candidate",
            "Job",
            {"EndpointName": name, "EndpointConfigName": name},
            deadline,
        ),
    ]
