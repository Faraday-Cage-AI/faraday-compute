"""Bind a local learned reward model to the preference data used to train it."""

import hashlib
import json
import re
from pathlib import Path

MANIFEST = "reward-manifest.json"


def file_digest(path: Path) -> str:
    with path.open("rb") as handle:
        return hashlib.file_digest(handle, "sha256").hexdigest()


def write_manifest(directory: Path, dataset_digest: str, origin: str, reference: str) -> str:
    files = {p.name: file_digest(p) for p in sorted(directory.iterdir()) if p.is_file()}
    body = {
        "schema_version": 1,
        "method": "reward",
        "dataset_sha256": dataset_digest,
        "feedback_origin": origin,
        "feedback_ref": reference,
        "files": files,
    }
    (directory / MANIFEST).write_text(json.dumps(body, sort_keys=True, indent=2))
    return file_digest(directory / MANIFEST)


def verify_reward_manifest(directory: Path, expected: str) -> dict:
    """Check the bounded reward receipt and inventory without hashing the weights."""
    path = directory / MANIFEST
    if path.is_symlink() or not path.is_file():
        raise ValueError("Use a regular reward manifest")
    with path.open("rb") as stream:
        raw = stream.read(1024 * 1024 + 1)
    if len(raw) > 1024 * 1024:
        raise ValueError("Reward manifest exceeds limit")
    if (
        not re.fullmatch(r"[a-f0-9]{64}", expected or "")
        or hashlib.sha256(raw).hexdigest() != expected
    ):
        raise ValueError("Reward manifest SHA-256 mismatch")
    body = json.loads(raw)
    if not isinstance(body, dict) or not isinstance(body.get("dataset_sha256"), str):
        raise ValueError("Invalid reward provenance")
    if (
        body.get("schema_version") != 1
        or body.get("method") != "reward"
        or body.get("feedback_origin") not in ("human", "synthetic")
        or not isinstance(body.get("feedback_ref"), str)
        or not body["feedback_ref"].strip()
        or not re.fullmatch(r"[a-f0-9]{64}", body.get("dataset_sha256", ""))
    ):
        raise ValueError("Invalid reward provenance")
    files = body.get("files")
    if not isinstance(files, dict) or not files or len(files) > 1000:
        raise ValueError("Invalid reward file manifest")
    if {p.name for p in directory.iterdir()} != {*files, MANIFEST}:
        raise ValueError("Reward directory contains unverified files")
    for name, digest in files.items():
        if not re.fullmatch(r"[a-zA-Z0-9_-][a-zA-Z0-9._-]*", name):
            raise ValueError("Invalid reward artifact filename")
        item = directory / name
        if (
            item.is_symlink()
            or not item.is_file()
            or not isinstance(digest, str)
            or not re.fullmatch(r"[a-f0-9]{64}", digest)
        ):
            raise ValueError("Reward model file integrity check failed")
    return body


def verify_reward(directory: Path, expected: str) -> dict:
    body = verify_reward_manifest(directory, expected)
    for name, digest in body["files"].items():
        if file_digest(directory / name) != digest:
            raise ValueError("Reward model file integrity check failed")
    return body
