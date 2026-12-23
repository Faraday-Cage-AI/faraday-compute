"""Cloud-only drivers for reviewed, single-GPU, synthetic batch jobs."""

import http.client
import json
import os
import re
import ssl
from contextlib import closing
from datetime import UTC, datetime
from decimal import Decimal

from . import capacity, lora, targets
from .access import aws
from .routing import number

SHADE = "api.shadeform.ai"
MODAL = r"[a-z0-9][a-z0-9-]{0,35}--faraday-batch-control" + targets.MODAL_SUFFIX
IMAGE = r"[a-z0-9][a-z0-9./_-]{1,205}@sha256:[0-9a-f]{64}"
HANDLE = r"[a-zA-Z0-9_-]{1,100}"


def post(host, path, headers, payload):
    # No redirects or transport retries, especially after an ambiguous POST.
    with closing(
        http.client.HTTPSConnection(host, timeout=5, context=ssl.create_default_context())
    ) as conn:
        conn.request(
            "POST",
            path,
            json.dumps(payload).encode(),
            {**headers, "Content-Type": "application/json"},
        )
        reply = conn.getresponse()
        if reply.status not in (200, 201, 202, 204):
            raise RuntimeError("Provider rejected request")
        raw = reply.read(16385)
        if len(raw) > 16384:
            raise ValueError("Unexpected response size")
        return json.loads(raw) if raw else {}


def shade_headers():
    return {"X-API-KEY": targets.credential(targets.parameter("shadeform")["key"])}


def modal_headers(host):
    cfg = targets.parameter("modal")
    if not re.fullmatch(MODAL, host) or cfg["host"] != host:
        raise ValueError("Unapproved host")
    return {
        "Modal-Key": targets.credential(cfg["key"]),
        "Modal-Secret": targets.credential(cfg["secret"]),
    }


def shade_quote(item, cloud, catalog):
    rates = []
    for row in catalog["instance_types"]:
        if (
            row["cloud"] != cloud
            or row["shade_instance_type"] != item["sku"]
            or row.get("deployment_type") != "container"
            or targets.single_nvidia_gpu(row) != item["sku"]
        ):
            continue
        for offer in row["availability"] or []:
            if (
                offer.get("region") == item["region"]
                and offer.get("available") is True
                and offer["rental_type"] == "on_demand"
            ):
                cents = row["hourly_price"]
                # Do not use spot pricing or an ambiguous regional rate.
                if not targets.verified_price(cents, offer):
                    raise ValueError("Verify regional rate")
                rates.append(Decimal(cents) / 100)
    if len(rates) != 1 or rates[0] != number(item["hourly_usd"]):
        raise ValueError("No matching price and capacity")


def preflight(item, binding, cache):
    """Bind a reviewed profile to an immutable runtime. No provider writes."""
    kind = item["provider"]
    image = binding["image"]
    if not re.fullmatch(IMAGE, image) or ".." in image or "//" in image:
        raise ValueError("Pin worker image by digest")
    if kind == "aws":
        if os.environ.get("LORA_IMAGE"):
            return lora.binding(item, binding)
        prefix = os.environ["ECR_PREFIX"]
        if (
            not os.environ.get("JOB_ROLE")
            or not image.startswith(prefix)
            or item["region"] != os.environ["AWS_REGION"]
            or not re.fullmatch(r"ml\.g[56][e]?\.(?:[1248])?xlarge", item["sku"])
        ):
            raise ValueError("Unapproved SageMaker profile")
        return {}
    if kind == "shadeform":
        if kind not in cache:
            cache[kind] = targets.read(SHADE, "/v1/instances/types?available=true", shade_headers())
        status, catalog = cache[kind]
        if status != 200:
            raise ValueError("No catalog")
        shade_quote(item, binding["cloud"], catalog)
        return {"cloud": binding["cloud"]}
    if kind != "modal":
        raise ValueError("Unknown provider")
    host = binding["host"]
    if host not in cache:
        headers = modal_headers(host)
        if targets.post_probe(host, {}) != 401:
            raise ValueError("Missing proxy protection")
        cache[host] = post(host, "/", headers, dict(action="health"))
    plan = cache[host]
    if (
        plan.get("service") != "faraday-batch"
        or plan["image"] != image
        or plan["region"] != item["region"]
        or plan["sku"] != item["sku"]
        or plan["timeout"] != binding["runtime_s"]
        or plan["profile"] != item["id"]
        or plan["expires"] != binding["expires"]
        or plan["job_id"] != binding["job_id"]
        or plan["operation"] != binding["operation"]
    ):
        raise ValueError("Wrong batch worker")
    return {"host": host}


def name(job):
    return "fc-batch-" + job["job_id"]


def start(job):
    provider = job["provider"]
    if provider == "aws":
        run = name(job)
        if job.get("recipe"):
            result = aws("sagemaker").create_training_job(**lora.spec(job))
            if not result["TrainingJobArn"].endswith("/" + run):
                raise ValueError("Provider name mismatch")
            return run
        result = aws("sagemaker").create_training_job(
            TrainingJobName=run,
            RoleArn=os.environ["JOB_ROLE"],
            AlgorithmSpecification=dict(TrainingImage=job["image"], TrainingInputMode="File"),
            OutputDataConfig=dict(S3OutputPath=os.environ["OUTPUT_PREFIX"]),
            ResourceConfig=dict(InstanceCount=1, InstanceType=job["sku"], VolumeSizeInGB=50),
            StoppingCondition=dict(MaxRuntimeInSeconds=job["runtime_s"]),
            EnableNetworkIsolation=True,
            EnableManagedSpotTraining=False,
            # Omit RetryStrategy. Specifying it opts into at least one paid retry.
            Environment={"FARADAY_OPERATION": job["operation"], "FARADAY_PROFILE": job["profile"]},
        )
        if not result["TrainingJobArn"].endswith("/" + run):
            raise ValueError("Provider name mismatch")
        return run
    if provider == "modal":
        result = post(
            job["host"],
            "/",
            modal_headers(job["host"]),
            dict(
                action="start",
                job_id=job["job_id"],
                profile=job["profile"],
                operation=job["operation"],
                image=job["image"],
                timeout=job["runtime_s"],
                deadline=job["stop_at"],
            ),
        )
    elif provider == "shadeform":
        stop = datetime.fromtimestamp(job["stop_at"], UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
        result = post(
            SHADE,
            "/v1/instances/create",
            shade_headers(),
            dict(
                cloud=job["cloud"],
                shade_cloud=True,
                region=job["region"],
                name=name(job),
                shade_instance_type=job["sku"],
                rental_type="on_demand",
                auto_delete=dict(
                    date_threshold=stop, spend_threshold=f"{Decimal(job['hold_cents']) / 100:.2f}"
                ),
                launch_configuration=dict(
                    type="docker",
                    docker_configuration=dict(
                        image=job["image"],
                        port_mappings=[],
                        envs=[
                            dict(name="FARADAY_OPERATION", value=job["operation"]),
                            dict(name="FARADAY_PROFILE", value=job["profile"]),
                        ],
                    ),
                ),
            ),
        )
    else:
        raise ValueError("Unknown provider")
    if not re.fullmatch(HANDLE, result["id"]):
        raise ValueError("Invalid job handle")
    return result["id"]


def inspect(job, stop=False):
    handle = job["handle"]
    if not re.fullmatch(HANDLE, handle):
        raise ValueError("Invalid handle")
    provider = job["provider"]
    if provider == "aws":
        client = aws("sagemaker")
        row = client.describe_training_job(TrainingJobName=handle)
        if (
            handle != name(job)
            or row["TrainingJobName"] != handle
            or row["AlgorithmSpecification"]["TrainingImage"] != job["image"]
            or row["RoleArn"] != os.environ["JOB_ROLE"]
            or not row["EnableNetworkIsolation"]
            or row["ResourceConfig"]["InstanceType"] != job["sku"]
            or row["ResourceConfig"]["InstanceCount"] != 1
            or row["StoppingCondition"]["MaxRuntimeInSeconds"] != job["runtime_s"]
        ):
            raise ValueError("Unknown job")
        state = {
            "Completed": "completed",
            "Stopped": "stopped",
            "Failed": "failed",
            "InProgress": "running",
            "Stopping": "stopping",
        }[row["TrainingJobStatus"]]
        if state == "running" and stop:
            client.stop_training_job(TrainingJobName=handle)
            return "stopping"
        if not stop and (
            row.get("EnableManagedSpotTraining")
            or row["ResourceConfig"].get("KeepAlivePeriodInSeconds")
            or row["ResourceConfig"].get("TrainingPlanArn")
        ):
            raise ValueError("Unexpected AWS capacity")
        if state not in ("running", "stopping"):
            lora.check_termination(row)
            if not stop and job.get("capacity_failover") and capacity.refused(row):
                if (
                    row.get("Environment")
                    != {"FARADAY_OPERATION": job["operation"], "FARADAY_PROFILE": job["profile"]}
                    or row["OutputDataConfig"]["S3OutputPath"] != os.environ["OUTPUT_PREFIX"]
                ):
                    raise ValueError("Different worker")
                return "unavailable"
        return state
    if provider == "modal":
        headers = modal_headers(job["host"])

        def check(action):
            data = post(
                job["host"],
                "/",
                headers,
                dict(action=action, job_id=job["job_id"], id=handle),
            )
            if data["id"] != handle or data["state"] not in (
                "running",
                "stopping",
                "completed",
                "stopped",
                "failed",
            ):
                raise ValueError("Unexpected Modal status")
            return data["state"]

        # A lost stop acknowledgment is ambiguous. Observe the original call before
        # sending another stop. A stop acknowledgment alone is never a release.
        current = check("status")
        return check("stop") if stop and current == "running" else current
    if provider != "shadeform":
        raise ValueError("Invalid provider")
    path = "/v1/instances/" + handle
    headers = shade_headers()
    status, data = targets.read(SHADE, path + "/info", headers)
    if status != 200 or data["id"] != handle or data["name"] != name(job):
        raise ValueError("Instance mismatch")
    state = data["status"]
    if state == "deleted":
        return "stopped"
    if state == "deleting":
        return "stopping"
    if stop:
        post(SHADE, path + "/delete", headers, {})
        return "stopping"
    if data.get("rental_type") not in (None, "on_demand"):
        raise ValueError("Unexpected rental terms")
    # An active rental does not prove that the model ran successfully.
    return {"pending": "submitted", "active": "running"}.get(state, "unconfirmed")
