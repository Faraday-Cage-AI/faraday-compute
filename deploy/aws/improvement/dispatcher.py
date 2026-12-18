"""Private Lambda handler. Only the deployment package defines a job."""

import hashlib
import json
import os
import tarfile
from pathlib import Path

import botocore.session
from botocore.config import Config
from botocore.exceptions import ClientError

MAX_RESULT = 128 * 1024


def result_from(stream):
    # Never extract a model or deserialize weights in the control plane.
    with tarfile.open(fileobj=stream, mode="r|gz") as archive:
        for entry in archive:
            if entry.offset > 256 * 1024**2:
                break
            if entry.name in ("result.json", "./result.json") and entry.isfile():
                if entry.size > MAX_RESULT:
                    break
                return json.loads(archive.extractfile(entry).read())
    raise ValueError("No valid result")


def status(sm, storage, spec):
    expected = spec["request"]
    name = expected["TrainingJobName"]
    try:
        record = sm.describe_training_job(TrainingJobName=name)
    except ClientError as exc:
        if exc.response["Error"]["Code"] in ("ResourceNotFound", "ValidationException"):
            return {"state": "unconfirmed"}
        raise
    if (
        record["TrainingJobName"] != name
        or not record["EnableNetworkIsolation"]
        or record["RoleArn"] != expected["RoleArn"]
        or record["AlgorithmSpecification"]["TrainingImage"]
        != expected["AlgorithmSpecification"]["TrainingImage"]
        or any(record["ResourceConfig"][k] != v for k, v in expected["ResourceConfig"].items())
        or record["StoppingCondition"]["MaxRuntimeInSeconds"]
        != expected["StoppingCondition"]["MaxRuntimeInSeconds"]
    ):
        raise ValueError("Unexpected SageMaker job")
    state = record["TrainingJobStatus"]
    if state in ("Failed", "Stopped"):
        return {
            "state": "timed_out"
            if record.get("SecondaryStatus") == "MaxRuntimeExceeded"
            else "failed",
            "billable_seconds": record.get("BillableTimeInSeconds"),
        }
    if state in ("InProgress", "Stopping"):
        # Keep the original coarse state for operators using the previous protocol.
        # Never forward free-form status messages from the container.
        phase = (
            "stopping"
            if state == "Stopping"
            else {
                "Starting": "starting",
                "LaunchingMLInstances": "starting",
                "PreparingTrainingStack": "starting",
                "Pending": "pending",
                "Downloading": "downloading",
                "DownloadingTrainingImage": "downloading",
                "Training": "training",
                "Uploading": "uploading",
                "Stopping": "stopping",
                "Restarting": "restarting",
            }.get(record.get("SecondaryStatus"), "queued")
        )
        return {"state": "training" if phase == "training" else "queued", "phase": phase}
    if state != "Completed":
        raise ValueError("Unknown state")
    obj = record["ModelArtifacts"]["S3ModelArtifacts"]
    if obj != spec["artifact"]:
        raise ValueError("Unexpected artifact location")
    bucket, key = obj[5:].split("/", 1)
    reply = storage.get_object(Bucket=bucket, Key=key)
    with reply["Body"] as stream:
        if not 0 < reply["ContentLength"] <= 256 * 1024**2:
            raise ValueError("Oversized artifact")
        result = result_from(stream)
    if result["plan"] != spec["plan"]:
        raise ValueError("Mismatched result")
    result["billable_seconds"] = record["BillableTimeInSeconds"]
    return {"state": "completed", "result": result}


def dispatch(event, spec, sm, storage):
    plan = spec["plan"]
    job = plan["aws"]
    base = {"run_id": plan["run_id"]}
    if event == dict(base, action="preview"):
        reply = {"state": "ready"}
    elif event == dict(base, action="status"):
        reply = status(sm, storage, spec)
    elif (
        event == dict(base, action="start", approved_hold_cents=job["hold_cents"])
        and type(event.get("approved_hold_cents")) is int
    ):
        # SageMaker job names are unique. Do not generate a replacement name or retry.
        for key, expected in spec["hashes"].items():
            obj = storage.get_object(Bucket=spec["bucket"], Key=key)
            with obj["Body"] as stream:
                if (
                    obj["ContentLength"] > 16 * 1024**2
                    or hashlib.sha256(stream.read()).hexdigest() != expected
                ):
                    raise ValueError("Input changed")
        created = sm.create_training_job(**spec["request"])
        if not created["TrainingJobArn"].endswith("/" + job["job_name"]):
            raise ValueError("Unexpected job")
        reply = {"state": "submitted"}
    else:
        raise ValueError("Invalid request")
    return dict(base, job=job, **reply)


def handler(event, context):
    try:
        if context.function_version != "1":
            raise ValueError("Use the pinned version")
        spec = json.loads(Path(__file__).with_name("spec.json").read_bytes())
        if spec["arn"] != context.invoked_function_arn:
            raise ValueError("Wrong deployment")
        session = botocore.session.get_session()

        def client(service):
            return session.create_client(
                service,
                region_name=os.environ["AWS_REGION"],
                config=Config(retries={"total_max_attempts": 1}, connect_timeout=3, read_timeout=9),
            )

        return dispatch(event, spec, client("sagemaker"), client("s3"))
    except Exception:
        return {"error": "AWS job could not be verified"}
