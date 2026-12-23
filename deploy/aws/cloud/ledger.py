"""One small, versioned ledger for the private workspace. No model data or secrets."""

import hashlib
import json
import os
import re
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


def receipt_hash(job):
    original = {k: v for k, v in job.items() if k != "reconciliation"}
    return hashlib.sha256(
        json.dumps(original, sort_keys=True, allow_nan=False).encode()
    ).hexdigest()


def _review_fields(job, row):
    """After automatic failover, require a separate admin evidence digest per attempt."""
    fields = {"original_sha256", "evidence_sha256", "metered_cents", "buffer_cents"}
    attempts = job.get("attempts", [])
    if all(a.get("state") == "completed" for a in attempts):
        return fields
    evidence = row.get("attempt_evidence")
    routes = job.get("routes", [])
    if (
        job.get("qualify_all") is not False
        or not isinstance(evidence, list)
        or not 2 <= len(attempts) == len(evidence) <= len(routes) <= 3
        or job.get("selected_provider") != attempts[-1].get("provider")
        or job.get("selected_sku") != attempts[-1].get("sku")
        or job.get("cancel")
    ):
        raise ValueError("Unverified failover receipt")
    seen = set()
    for i, (attempt, record) in enumerate(zip(attempts, evidence, strict=True)):
        route = routes[i]
        provider = route["provider"]
        last = i == len(attempts) - 1
        if (
            provider in seen
            or provider not in ("aws", "modal", "shadeform")
            or (provider, route["sku"]) != (attempt.get("provider"), attempt.get("sku"))
            or attempt.get("state") != ("completed" if last else "unavailable")
            or (not last and attempt.get("allocated") is not False)
            or not isinstance(record, dict)
            or set(record) != {"provider", "evidence_sha256", "metered_cents"}
            or record["provider"] != provider
            or not isinstance(record["evidence_sha256"], str)
            or not re.fullmatch("[0-9a-f]{64}", record["evidence_sha256"])
            or type(record["metered_cents"]) is not int
            or record["metered_cents"] != (row["metered_cents"] if last else 0)
            or record["metered_cents"] > route["hold_cents"]
        ):
            raise ValueError("Invalid attempt reconciliation")
        seen.add(provider)
    if len({r["evidence_sha256"] for r in evidence}) != len(evidence):
        raise ValueError("Duplicate attempt evidence")
    return fields | {"attempt_evidence"}


def charge(key, job):
    hold = job["hold_cents"]
    if type(hold) is not int or hold <= 0:
        raise ValueError("Invalid reservation")
    if "reconciliation" not in job:
        return hold
    row = job["reconciliation"]
    if (
        not isinstance(row, dict)
        or job.get("job_id") != key
        or job.get("state") != "completed"
        or set(row) != _review_fields(job, row)
        or row["original_sha256"] != receipt_hash(job)
        or not isinstance(row["evidence_sha256"], str)
        or not re.fullmatch("[a-f0-9]{64}", row["evidence_sha256"])
        or type(row["metered_cents"]) is not int
        or type(row["buffer_cents"]) is not int
        or row["metered_cents"] <= 0
        or row["buffer_cents"] < 0
        or row["metered_cents"] + row["buffer_cents"] > hold
    ):
        raise ValueError("Invalid reconciliation")
    return row["metered_cents"] + row["buffer_cents"]


def committed(jobs):
    return sum(charge(key, job) for key, job in jobs.items())


def reconcile(jobs, updates):
    """Admin-only offline preparation. Persist only after reviewing evidence, with the same ETag."""
    amended = jobs.copy()
    for key, adjustment in updates.items():
        job = jobs[key]
        if "reconciliation" in job and job["reconciliation"] != adjustment:
            raise Conflict
        amended[key] = dict(job, reconciliation=adjustment)
    committed(amended)
    return amended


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
