"""One small, versioned ledger for the private workspace. No model data or secrets."""

import json
import os
from contextlib import closing

from botocore.exceptions import ClientError

from .access import aws

KEY = "execution/ledger.json"
MAX_BYTES = 1024 * 1024
MAX_JOBS = 256


class Conflict(Exception):
    pass


def location():
    return dict(Bucket=os.environ["RECOVERY"], Key=KEY)


def load():
    # Only the deployment identity initializes the ledger. A missing object, denied
    # read or malformed ledger must never be interpreted as an empty budget.
    obj = aws("s3").get_object(**location())
    with closing(obj["Body"]) as body:
        if not obj.get("VersionId") or obj["VersionId"] == "null":
            raise ValueError("Versioning required")
        raw = body.read(MAX_BYTES + 1)
    if len(raw) > MAX_BYTES:
        raise ValueError("Ledger too large")
    data = json.loads(raw)
    if data["version"] != 1 or not isinstance(data["jobs"], dict):
        raise ValueError("Unknown ledger")
    return data["jobs"], obj["ETag"]


def committed(jobs):
    if any(type(j["hold_cents"]) is not int or j["hold_cents"] <= 0 for j in jobs.values()):
        raise ValueError("Invalid reservation")
    return sum(j["hold_cents"] for j in jobs.values())


def save(jobs, etag):
    raw = json.dumps(dict(version=1, jobs=jobs), sort_keys=True).encode()
    if len(raw) > MAX_BYTES or len(jobs) > MAX_JOBS:
        raise ValueError("Archive required")
    try:
        result = aws("s3").put_object(
            **location(),
            IfMatch=etag,
            ServerSideEncryption="AES256",
            ContentType="application/json",
            Body=raw,
        )
    except ClientError as exc:
        if exc.response["ResponseMetadata"]["HTTPStatusCode"] in (409, 412):
            raise Conflict from None
        raise
    if not result.get("VersionId") or result["VersionId"] == "null":
        raise ValueError("Versioning required")


def transition(job_id, before, **changes):
    """On a racing status update, never overwrite a newer state with an older one."""
    for _ in range(3):
        jobs, etag = load()
        if jobs[job_id] != before:
            return jobs[job_id]
        jobs[job_id] = dict(before, **changes)
        try:
            save(jobs, etag)
            return jobs[job_id]
        except Conflict:
            continue
    raise Conflict
