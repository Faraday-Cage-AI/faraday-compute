"""An offline, reproducible LoRA exercise. Only these two synthetic files can be used."""

import hashlib
import math
import statistics
from pathlib import Path
from typing import Literal

from pydantic import Field

from ..learning_models import Contract, Digest
from ..source_data import encode

REVISION = "1cfa9a7208912126459214e8b04321603b3df60c"
TRAIN_SHA = "d027da220fd43ff5a771053ff0739a47f6e4ca600639de7299e22c80ffb75ae0"
AUDIT_SHA = "8f9d8237ecd7fa9b8240e7e63ab67d7aadc453851f2f111957c9fbec7b3a0852"
TRAIN = 150
CASES = 48
STEPS = 100
LIMIT_SECONDS = 600
RECIPE = {
    "recipe": "qwen3-orders-v1",
    "model": "Qwen/Qwen3-4B",
    "revision": REVISION,
    "training_sha256": TRAIN_SHA,
    "audit_sha256": AUDIT_SHA,
    "train": TRAIN,
    "cases": CASES,
    "steps": STEPS,
    "epochs": 2,
    "batch": 3,
    "seed": 1179,
    "rank": 8,
    "scale": 16.0,
    "layers": 8,
    "projections": ["self_attn.q_proj", "self_attn.v_proj"],
    "learning_rate": 0.0001,
    "quantization": "4-bit decoder projections, group size 64",
    "decoding": "greedy hold/release, one order per request",
    "device": "Apple GPU",
    "synthetic_only": True,
    "max_seconds": LIMIT_SECONDS,
    "provider_charges_usd": "0.00",
}


def snapshot():
    return Path.home() / ".cache/huggingface/hub/models--Qwen--Qwen3-4B/snapshots" / REVISION


def digest(data):
    return hashlib.sha256(data).hexdigest()


PIN = digest(encode(RECIPE))


def examples(*, audit=False):
    name, expected, size = (
        ("audit.tsv", AUDIT_SHA, CASES) if audit else ("train.tsv", TRAIN_SHA, TRAIN)
    )
    data = Path(__file__).with_name(name).read_bytes()
    if digest(data) != expected or len(data.splitlines()) != size:
        raise ValueError("Synthetic orders have changed")
    return [line.split("\t") for line in data.decode().splitlines()]


MAX_STEPS = 200


class Progress(Contract):
    phase: Literal["loading", "baseline", "training", "checking"]
    completed: int = Field(strict=True, ge=0, le=MAX_STEPS)


class Prediction(Contract):
    label: Literal["hold", "release", "invalid"]
    ms: float = Field(strict=True, ge=0, le=LIMIT_SECONDS * 1000)


class Report(Contract):
    recipe_sha256: Digest
    adapter_sha256: Digest
    train_seconds: float = Field(strict=True, gt=0, le=LIMIT_SECONDS)
    baseline: list[Prediction] = Field(min_length=CASES, max_length=CASES)
    tuned: list[Prediction] = Field(min_length=CASES, max_length=CASES)


def compare(report: Report):
    """Grade on the operator. The worker supplies predictions, never scores or labels."""
    rows = []
    for (prompt, expected), before, after in zip(
        examples(audit=True), report.baseline, report.tuned, strict=True
    ):
        rows.append(
            {
                "order": prompt,
                "expected": expected,
                "base": before.label,
                "tuned": after.label,
                "base_ms": before.ms,
                "tuned_ms": after.ms,
            }
        )

    return {
        "rows": rows,
        "base": metrics(rows, "base"),
        "tuned": metrics(rows, "tuned"),
        "train_seconds": report.train_seconds,
        "adapter_sha256": report.adapter_sha256,
    }


def metrics(rows, key, *, legacy=False):
    releases = {"release"} if legacy else {"release", "ship"}
    times = sorted(row[f"{key}_ms"] for row in rows)
    return {
        "correct": sum(row[key] == row["expected"] for row in rows),
        "false_releases": sum(row[key] in releases and row["expected"] == "hold" for row in rows),
        "p50_ms": round(statistics.median(times), 1),
        "p95_ms": times[math.ceil(len(times) * 0.95) - 1],
    }
