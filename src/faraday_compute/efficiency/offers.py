"""One-shot operator-prepared SageMaker sweeps. The HTTP process needs no AWS identity."""

import hashlib
import json
import math
import re
import time
from uuid import UUID

from pydantic import Field, StrictBool

from ..learning_models import Digest, Name
from ..models import StrictModel
from .study import digest, labels, load_study


class Approval(StrictModel):
    job: Name
    plan: Digest
    approved: StrictBool


class Launch(StrictModel):
    study: Digest
    model: Name
    settings: Digest
    hourly_usd: float = Field(gt=0, le=100, allow_inf_nan=False)
    reserved_cents: int = Field(strict=True, gt=0)
    expires: int = Field(strict=True, gt=0)
    region: str = Field(pattern=r"^[a-z]{2}-[a-z]+-\d$")
    request: dict


def review(folder, tenant, job):
    if not re.fullmatch(r"[a-z][a-z0-9-]{0,62}", job):
        raise ValueError("Unexpected job name")
    study, stamp = load_study(folder, tenant)
    if study.numeric and study.numeric.single_token:
        raise ValueError("Single-token scoring requires a paired local study")
    target = folder / "sagemaker" / job
    raw = (target / "launch.json").read_bytes()
    launch = Launch.model_validate_json(raw)
    check = study.checkpoint(launch.model)
    config = target / "settings.json"
    settings = json.loads(config.read_bytes())
    hashes = settings["digests"]
    q = launch.request
    resource = q["ResourceConfig"]
    stop = q["StoppingCondition"]
    algorithm = q["AlgorithmSpecification"]
    if (
        launch.study != stamp
        or launch.settings != digest(config)
        or type(settings.get("mixed_decode", False)) is not bool
        or settings["base_sha256"] != check.base_sha256
        or settings["max_tokens"] != study.max_tokens
        or hashes["prompts.jsonl"] != study.prompts_sha256
        or hashes["adapter_config.json"] != check.config_sha256
        or hashes["adapter_model.safetensors"] != check.weights_sha256
        or q["TrainingJobName"] != job
        or q["EnableNetworkIsolation"] is not True
        or q.get("EnableManagedSpotTraining")
        or "RetryStrategy" in q
        or "WarmPoolConfig" in q
        or "InstanceGroups" in resource
        or not re.fullmatch(r"arn:aws:iam::[0-9]{12}:role/[A-Za-z0-9+=,.@_/-]+", q["RoleArn"])
        or set(resource) != {"InstanceType", "InstanceCount", "VolumeSizeInGB"}
        or resource["InstanceCount"] != 1
        or not re.fullmatch(r"ml.g(?:5|6|6e)\.(?:2|4)?xlarge", resource["InstanceType"])
        or not 1 <= resource["VolumeSizeInGB"] <= 100
        or set(stop) != {"MaxRuntimeInSeconds", "MaxPendingTimeInSeconds"}
        or not 1 <= stop["MaxRuntimeInSeconds"] <= 900
        or stop["MaxPendingTimeInSeconds"] != 1800
        or launch.reserved_cents < math.ceil(launch.hourly_usd * stop["MaxRuntimeInSeconds"] / 36)
        or not re.search(r"@sha256:[a-f0-9]{64}$", algorithm["TrainingImage"])
        or algorithm["ContainerEntrypoint"] != ["python", "/opt/ml/input/data/code/train.py"]
        or {c["ChannelName"] for c in q["InputDataConfig"]} != {"model", "data", "code"}
    ):
        raise ValueError("Unapproved job shape or study mismatch")
    return target, launch, hashlib.sha256(raw).hexdigest()


def offers(folder, tenant):
    if not folder:
        return []
    plans = []
    for path in sorted((folder / "sagemaker").glob("*/launch.json")):
        job = path.parent.name
        try:
            target, launch, key = review(folder, tenant, job)
        except (OSError, ValueError, KeyError, TypeError):
            # An expired or incomplete staging directory must not break the local study.
            continue
        claimed = (target / "approval").exists()
        if not claimed and launch.expires <= time.time():
            continue
        status = {"state": "queued" if claimed else "ready"}
        if claimed and (target / "state.json").exists():
            status = json.loads((target / "state.json").read_bytes())
        plans.append(
            {
                "job": job,
                "plan": key,
                "model": launch.model,
                "instance": launch.request["ResourceConfig"]["InstanceType"],
                "seconds": launch.request["StoppingCondition"]["MaxRuntimeInSeconds"],
                "reserved_cents": launch.reserved_cents,
                "state": status["state"],
            }
        )
        if status["state"] == "completed" and status.get("result_id"):
            plans[-1]["result_id"] = str(UUID(status["result_id"]))
    return plans


def approve(folder, tenant, consent):
    target, launch, key = review(folder, tenant, consent.job)
    if not consent.approved or key != consent.plan or launch.expires <= time.time():
        raise ValueError("Expired or changed plan")
    labels(folder, load_study(folder, tenant)[0])
    # Exclusive creation is the handoff. A second click cannot queue a second run.
    with (target / "approval").open("x") as f:
        f.write(key)
