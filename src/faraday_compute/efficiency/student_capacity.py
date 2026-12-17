"""Pinned, read-only measurements of synthetic CPU classifiers from local studies."""

import hashlib
import json
from collections import Counter
from pathlib import Path
from typing import Literal
from uuid import UUID

from pydantic import Field, StrictBool, model_validator

from ..learning_models import Digest, Name
from ..models import StrictModel
from . import capacity
from .study import Study


class Query(capacity.Scenario):
    classifiers: StrictBool = False


class Pin(StrictModel):
    run_id: UUID
    summary: Digest
    bits: Literal[4, 8, 16]
    sha256: Digest


class Report(StrictModel):
    kind: Literal["local-linux-arm64-students-v1"]
    tenant: Name
    # Teacher name -> task name -> the exact student used in every trial.
    teachers: dict[Name, dict[Name, Pin]] = Field(min_length=1, max_length=8)
    windows: list[capacity.Window] = Field(min_length=1, max_length=64)

    @model_validator(mode="after")
    def matches(self):
        receipts = set()
        comparisons = {}
        if set(self.teachers) != {w.traffic for w in self.windows}:
            raise ValueError("Each teacher needs a traffic window")
        tasks = set(next(iter(self.teachers.values())))
        if any(set(group) != tasks for group in self.teachers.values()):
            raise ValueError("Compare the same tasks for each teacher")
        profiles = {name: Counter() for name in self.teachers}
        for window in self.windows:
            load = window.pressure
            profile = (
                window.target_rps,
                window.vcpu,
                window.wait_ms,
                window.implementation,
                (load.max_in_flight, load.max_pending, load.training_vcpu) if load else None,
            )
            profiles[window.traffic][profile] += 1
        if len({frozenset(group.items()) for group in profiles.values()}) != 1:
            raise ValueError("Match target rates, CPU sizes and batching settings across teachers")
        for window in self.windows:
            pins = self.teachers[window.traffic]
            if set(window.models) != tasks or any(
                pins[key].sha256 != score.archive for key, score in window.models.items()
            ):
                raise ValueError("Unrecognized student")
            spec = (window.schedule, {k: v.requests for k, v in window.models.items()})
            if (
                window.receipt in receipts
                or comparisons.setdefault(window.target_rps, spec) != spec
            ):
                raise ValueError("Use distinct receipts on matched schedules")
            receipts.add(window.receipt)
        return self


def _read(path: Path, limit: int):
    if path.is_symlink() or not path.is_file():
        raise ValueError("Invalid evidence file")
    with path.open("rb") as stream:
        data = stream.read(limit + 1)
    if len(data) > limit:
        raise ValueError("Oversized evidence")
    return data


def _sha(data: bytes):
    return hashlib.sha256(data).hexdigest()


def _check(root: Path, tenant, teacher, pin: Pin):
    folder = root / str(pin.run_id)
    if folder.is_symlink():
        raise ValueError("Invalid directory")
    summary = _read(folder / "summary.json", 512 * 1024)
    config = _read(folder / "study.json", 256 * 1024)
    student = _read(folder / f"student-{pin.bits}.json", 128 * 1024)
    if _sha(summary) != pin.summary or _sha(student) != pin.sha256:
        raise ValueError("Study evidence changed")
    study = Study.model_validate_json(config)
    study.checkpoint(teacher)
    info = json.loads(summary)
    if (
        study.tenant != tenant
        or study.transfer is None
        or info["study"] != _sha(config)
        or info["id"] != str(pin.run_id)
        or info["model"] != teacher
        or info["state"] != "completed"
        or info["distill"] is not True
        or info["source"] != "local"
    ):
        raise ValueError("Expected a completed local study")
    [match] = [s for s in info["students"] if s["bits"] == pin.bits and s["sha256"] == pin.sha256]
    n, correct = match["count"], match["correct"]
    if (
        type(n) is not int
        or type(correct) is not int
        or not 1 <= n <= 1024
        or not 0 <= correct <= n
    ):
        raise ValueError("Invalid held-out totals")
    return info["study"], {"bits": pin.bits, "count": n, "correct": correct}


def estimate(path: Path | None, digest: str, tenant: str, scenario: capacity.Scenario):
    if path is None:
        return {"available": False}
    raw = _read(path, 512 * 1024)
    if _sha(raw) != digest:
        raise ValueError("Classifier report changed")
    report = Report.model_validate_json(raw)
    if report.tenant != tenant:
        return {"available": False}
    studies = {}
    held = {}
    for teacher, pins in report.teachers.items():
        held[teacher] = {}
        for task, pin in pins.items():
            stamp, score = _check(path.parent, tenant, teacher, pin)
            if studies.setdefault(task, stamp) != stamp:
                raise ValueError("Different studies for the same task")
            held[teacher][task] = score
    windows = []
    for window in report.windows:
        row = capacity.price(window, scenario)
        row["held_out"] = held[window.traffic]
        row["passes"] &= all(s["correct"] == s["count"] for s in row["held_out"].values())
        windows.append(row)
    return {
        "available": True,
        "scope": report.kind,
        "pricing": "us-east-1-arm-projection",
        "scenario": scenario.model_dump(),
        "windows": windows,
    }
