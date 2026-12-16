"""Run an approved, pre-staged study with the worker's standard AWS credential chain."""

import argparse
import io
import json
import tarfile
import time
from pathlib import Path
from urllib.parse import urlsplit

from .archive import archive
from .offers import review
from .runs import save


def receive(target, launch, status, s3):
    url = urlsplit(status["ModelArtifacts"]["S3ModelArtifacts"])
    q = launch.request
    root = urlsplit(q["OutputDataConfig"]["S3OutputPath"])
    expected = root.path.rstrip("/") + "/" + q["TrainingJobName"] + "/output/model.tar.gz"
    if url.scheme != "s3" or not root.netloc or url.netloc != root.netloc or url.path != expected:
        raise ValueError("Unexpected result location")
    response = s3.get_object(Bucket=root.netloc, Key=url.path[1:])
    with response["Body"] as stream:
        payload = stream.read(16_000_001)
    if len(payload) > 16_000_000:
        raise ValueError("Result too large")
    with tarfile.open(fileobj=io.BytesIO(payload), mode="r|gz") as files:
        for member in files:
            if member.isdir() and member.name in (".", "./"):
                continue
            if (
                member.name not in ("replay.json", "./replay.json")
                or not member.isfile()
                or not 1 <= member.size <= 16_000_000
            ):
                raise ValueError("Unexpected archive member")
            output = target / "replay.json"
            output.write_bytes(files.extractfile(member).read())
            return output
    raise ValueError("No replay result")


def check(launch, value):
    q = launch.request
    if (
        value["TrainingJobName"] != q["TrainingJobName"]
        or value["RoleArn"] != q["RoleArn"]
        or value["AlgorithmSpecification"].get("ContainerEntrypoint")
        != q["AlgorithmSpecification"]["ContainerEntrypoint"]
        or {
            c["ChannelName"]: c["DataSource"]["S3DataSource"]["S3Uri"]
            for c in value["InputDataConfig"]
        }
        != {
            c["ChannelName"]: c["DataSource"]["S3DataSource"]["S3Uri"] for c in q["InputDataConfig"]
        }
        or value["EnableNetworkIsolation"] is not True
        or value["ResourceConfig"]["InstanceType"] != q["ResourceConfig"]["InstanceType"]
        or value["ResourceConfig"]["InstanceCount"] != 1
        or value["StoppingCondition"]["MaxRuntimeInSeconds"]
        != q["StoppingCondition"]["MaxRuntimeInSeconds"]
        or value["AlgorithmSpecification"]["TrainingImage"]
        != q["AlgorithmSpecification"]["TrainingImage"]
        or value["OutputDataConfig"]["S3OutputPath"] != q["OutputDataConfig"]["S3OutputPath"]
    ):
        raise ValueError("Unexpected job configuration")


def dispatch(folder, tenant, job, session, resume=False):
    from botocore.config import Config

    target, launch, stamp = review(folder, tenant, job)
    if (target / "approval").read_text() != stamp:
        raise ValueError("Missing or stale authorization")
    region = launch.region

    def client(service, attempts=3):
        return session.create_client(
            service,
            region_name=region,
            config=Config(retries={"total_max_attempts": attempts}),
        )

    account = client("sts").get_caller_identity()["Account"]
    if launch.request["RoleArn"].split(":")[4] != account:
        raise ValueError("Use the approved account")
    claim = target / "claimed"

    def publish(state):
        save(target / "state.json", {"state": state})

    if not resume:
        if launch.expires <= time.time():
            raise ValueError("This plan has expired")
        # Consume once, including ambiguous timeouts. Recovery only describes that exact job.
        with claim.open("x") as f:
            f.write(stamp)
    elif claim.read_text() != stamp:
        raise ValueError("No matching prior claim")
    elif (target / "state.json").is_file() and json.loads((target / "state.json").read_bytes())[
        "state"
    ] == "completed":
        return
    try:
        if not resume:
            publish("starting")
            client("sagemaker", 1).create_training_job(**launch.request)
        sm = client("sagemaker")
        deadline = time.monotonic() + 3600
        while True:
            status = sm.describe_training_job(TrainingJobName=job)
            check(launch, status)
            current = status["TrainingJobStatus"]
            if current == "Completed":
                break
            if current in ("Failed", "Stopped"):
                publish(current.lower())
                return
            if time.monotonic() > deadline:
                raise TimeoutError("Check status and resume collection")
            phase = status.get("SecondaryStatus")
            publish(
                "stopping"
                if current == "Stopping"
                else "pending"
                if phase in ("Pending", "Starting")
                else "running"
            )
            time.sleep(15)
        publish("collecting")
        data = receive(target, launch, status, client("s3"))
        run_id = archive(
            folder,
            tenant,
            launch.model,
            target / "settings.json",
            data,
            launch.hourly_usd,
            status["BillableTimeInSeconds"],
        )
        save(target / "state.json", {"state": "completed", "result_id": str(run_id)})
    except Exception:
        publish("check required")
        raise


def main():
    import botocore.session

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("folder", type=Path)
    parser.add_argument("tenant")
    parser.add_argument("job")
    parser.add_argument("--resume", action="store_true")
    parser.add_argument("--wait", action="store_true")
    args = parser.parse_args()
    if args.wait:
        target, launch, _ = review(args.folder, args.tenant, args.job)
        while not (target / "approval").exists():
            if launch.expires <= time.time():
                raise ValueError("Plan expired before approval")
            time.sleep(2)
    dispatch(args.folder, args.tenant, args.job, botocore.session.get_session(), args.resume)


if __name__ == "__main__":
    main()
