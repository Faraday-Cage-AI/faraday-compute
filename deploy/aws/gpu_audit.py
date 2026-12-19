"""Read the pilot inventory from AWS. Only the pinned Lambda version gets provider access."""

import hashlib
import http.client
import json
import os
import re
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from tempfile import TemporaryDirectory

from botocore.config import Config

CONFIG = Config(connect_timeout=4, read_timeout=8, retries={"total_max_attempts": 5})


def _session(region=None):
    import boto3

    return boto3.Session(region_name=region)


def _region(region):
    session = _session(region)
    ec2 = session.client("ec2", config=CONFIG)
    sm = session.client("sagemaker", config=CONFIG)
    pages = ec2.get_paginator("describe_instances").paginate(
        Filters=[
            {"Name": "instance-state-name", "Values": ["pending", "running", "stopping"]},
            {"Name": "instance-type", "Values": ["p*", "g*"]},
        ]
    )
    total = sum(len(r["Instances"]) for p in pages for r in p["Reservations"])
    total += sum(len(p["Endpoints"]) for p in sm.get_paginator("list_endpoints").paginate())
    for job, key in (
        ("training", "TrainingJobSummaries"),
        ("processing", "ProcessingJobSummaries"),
        ("transform", "TransformJobSummaries"),
    ):
        paginator = sm.get_paginator(f"list_{job}_jobs")
        for state in ("InProgress", "Stopping"):
            total += sum(len(page[key]) for page in paginator.paginate(StatusEquals=state))
    return total


def aws_inventory():
    ec2 = _session().client("ec2", config=CONFIG)
    regions = [r["RegionName"] for r in ec2.describe_regions()["Regions"]]
    if not regions or os.environ["AWS_REGION"] not in regions:
        raise ValueError("Region discovery failed")
    with ThreadPoolExecutor(max_workers=5) as pool:
        return len(regions), sum(pool.map(_region, regions))


def _secret(name):
    item = (
        _session()
        .client("ssm", config=CONFIG)
        .get_parameter(Name="/faraday/studio/" + name, WithDecryption=True)["Parameter"]
    )
    if item["Type"] != "SecureString":
        raise ValueError("Expected encrypted provider configuration")
    return json.loads(item["Value"])


def _count(items):
    if not isinstance(items, list) or not all(isinstance(item, dict) for item in items):
        raise ValueError("Incomplete inventory")
    return len(items)


def shadeform_inventory():
    with closing(http.client.HTTPSConnection("api.shadeform.ai", timeout=15)) as conn:
        conn.request("GET", "/v1/instances", headers={"X-API-KEY": _secret("shadeform")["key"]})
        response = conn.getresponse()
        if response.status != 200:
            raise ValueError("Provider unavailable")
        result = json.loads(response.read(8 * 1024 * 1024))
    if result.get("has_more") or result.get("next") or result.get("next_page_token"):
        raise ValueError("Incomplete inventory")
    return _count(result["instances"])


def modal_inventory():
    workspace = os.environ["WORKSPACE"]
    creds = _secret(f"modal-{workspace}-deploy")
    with TemporaryDirectory() as home:
        # No AWS credentials, shared CLI profiles or caller-controlled arguments in the child.
        env = {
            "HOME": home,
            "PATH": os.environ["PATH"],
            # Lambda adds layers to the parent interpreter, outside PYTHONPATH.
            "PYTHONPATH": ":".join(
                p for p in sys.path if p.startswith(("/opt/python", "/var/runtime", "/var/lang/"))
            ),
            "MODAL_TOKEN_ID": creds["token_id"],
            "MODAL_TOKEN_SECRET": creds["token_secret"],
            "NO_COLOR": "1",
            "TERM": "dumb",
            "COLUMNS": "240",
        }

        def call(*args):
            return subprocess.run(
                [sys.executable, "-m", "modal", *args],
                env=env,
                cwd=home,
                capture_output=True,
                check=True,
                timeout=22,
                text=True,
            ).stdout

        info = re.sub(r"\x1b\[[0-9;]*[A-Za-z]", "", call("token", "info"))
        if not re.search(rf"(?m)^Workspace:\s+{re.escape(workspace)}\s+\(", info):
            raise ValueError("Unexpected workspace")
        return _count(json.loads(call("container", "list", "--json")))


def remaining_cents(ledger):
    holds = ledger["holds"]
    if not isinstance(holds, dict):
        raise ValueError("Invalid holds")
    cap = ledger["limit"]
    if any(type(n) is not int or n < 0 for n in (cap, ledger["prior"], *holds.values())):
        raise ValueError("Invalid ledger entry")
    if cap != int(os.environ["PILOT_LIMIT_CENTS"]):
        raise ValueError("Unexpected spending limit")
    return cap - ledger["prior"] - sum(holds.values())


def model_inventory():
    # The immutable release manifest binds names, lengths and entity tags after a full
    # SHA-256 check at publication. Catch deleted or replaced artifacts before a rental.
    page = (
        _session()
        .client("s3", config=CONFIG)
        .list_objects_v2(
            Bucket=os.environ["BUDGET_BUCKET"],
            Prefix=os.environ["MODEL_PREFIX"],
            ExpectedBucketOwner=os.environ["OWNER"],
        )
    )
    rows = sorted([r["Key"], r["Size"], r["ETag"]] for r in page["Contents"])
    digest = hashlib.sha256(json.dumps(rows, sort_keys=True).encode()).hexdigest()
    if page["IsTruncated"] or not rows or digest != os.environ["MODEL_MANIFEST"]:
        raise ValueError("Missing or changed model")


def pilot_balance():
    obj = (
        _session()
        .client("s3", config=CONFIG)
        .get_object(
            Bucket=os.environ["BUDGET_BUCKET"],
            Key=os.environ["BUDGET_KEY"],
            ExpectedBucketOwner=os.environ["OWNER"],
        )
    )
    with obj["Body"] as body:
        return remaining_cents(json.load(body))


def handler(event, context):
    if event != {"action": "inventory"}:
        return {"status": "unverified", "stage": "request"}
    try:
        stage = "aws"
        regions, aws = aws_inventory()
        stage = "modal"
        modal = modal_inventory()
        stage = "shadeform"
        shadeform = shadeform_inventory()
        stage = "model"
        model_inventory()
        stage = "budget"
        cents = pilot_balance()
        return {
            "status": "busy" if aws or modal or shadeform else "idle",
            "regions": regions,
            "aws": aws,
            "modal": modal,
            "shadeform": shadeform,
            "remaining_cents": cents,
        }
    except Exception:
        # CLI errors, endpoint names, account details and tokens must stay out of the response.
        return {"status": "unverified", "stage": stage}
