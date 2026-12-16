"""Attach a read-only SageMaker observer to a claimed comparison arm."""

import argparse
import hashlib
import time

import botocore.session
from botocore.config import Config

from faraday_compute.mcp.comparison import Heartbeat
from faraday_compute.mcp.lambda_transport import deployed

PHASES = {
    "Pending": "capacity",
    "Starting": "provisioning",
    "Downloading": "loading",
    "Training": "training",
    "Uploading": "uploading",
    "Stopping": "stopping",
}


def observe(job, arm, training, allowed):
    """Check the exact run, resource bounds and network isolation before writing progress."""
    config = training["ResourceConfig"]
    selected = config.get("SelectedInstanceType") or config.get("InstanceType")
    choices = config.get("InstancePreferences", [])
    if (
        training["TrainingJobName"] != job.plan.run
        or arm not in job.plan.arms
        or job.plan.arms[arm].provider != "aws"
        or not training.get("EnableNetworkIsolation")
        or config.get("InstanceCount") != 1
        or config.get("SelectedInstanceCount", 1) != 1
        or (not selected and not choices)
        or (selected and selected not in allowed)
        or any(p["InstanceType"] not in allowed or p.get("InstanceCount", 1) != 1 for p in choices)
    ):
        raise ValueError("Training job differs from the reviewed run")
    state = training["TrainingJobStatus"]
    reason = None
    if state == "Completed":
        # Only the scorer can report completed after verifying all output rows.
        phase = "verifying"
    elif state in {"Stopped", "Failed"}:
        phase = "failed"
        reason = "stopped" if state == "Stopped" else "provider_failed"
    elif state == "Stopping":
        phase = "stopping"
    elif state == "InProgress":
        phase = PHASES.get(training.get("SecondaryStatus"), "provisioning")
    else:
        raise ValueError("Unknown training state")
    return Heartbeat(
        arm=arm,
        quote_sha256=job.plan.digest,
        job_sha256=hashlib.sha256(training["TrainingJobArn"].encode()).hexdigest(),
        observed_at=int(time.time()),
        phase=phase,
        reason=reason,
    )


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("arm")
    parser.add_argument("instance_types", nargs="+")
    args = parser.parse_args()
    job = deployed()
    sm = botocore.session.get_session().create_client(
        "sagemaker",
        config=Config(retries={"total_max_attempts": 3}, connect_timeout=5, read_timeout=12),
    )
    while True:
        data = sm.describe_training_job(TrainingJobName=job.plan.run)
        beat = observe(job, args.arm, data, set(args.instance_types))
        if job.heartbeat(beat):
            print(beat.phase, flush=True)
        if beat.phase in {"failed", "verifying"}:
            break
        time.sleep(30)


if __name__ == "__main__":
    main()
