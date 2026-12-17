"""Compare complete configurations within a single frozen study."""

import math
from collections import defaultdict
from typing import Literal
from uuid import UUID

from pydantic import Field

from ..learning_models import Digest, Name
from ..models import StrictModel
from .records import FieldKernel
from .study import ClassifierLayers, Variant


class Criteria(StrictModel):
    rank_by: Literal["accuracy", "cost", "latency"] = "accuracy"
    minimum_accuracy_pct: float = Field(default=0, ge=0, le=100, allow_inf_nan=False)
    maximum_p95_ms: float | None = Field(default=None, gt=0, allow_inf_nan=False)


class Result(Variant):
    run_id: UUID
    model: Name
    source: Literal["local", "aws"]
    path: Literal["Generation", "Field extraction", "Classifier", "Calibrated"]
    device: str = Field(min_length=1, max_length=128)
    calibrated: bool = False
    classifier_layers: ClassifierLayers | None = None
    document_layers: int | None = Field(default=None, ge=1, le=128)
    field_kernel: FieldKernel | None = None
    total_layers: int | None = Field(default=None, ge=1, le=512)
    repeats: int = Field(gt=0)
    correct: int = Field(ge=0)
    attempts: int = Field(gt=0)
    accuracy_pct: float = Field(ge=0, le=100, allow_inf_nan=False)
    p95_ms: float = Field(ge=0, allow_inf_nan=False)
    warm_usd_per_1000_correct: float | None = Field(gt=0, allow_inf_nan=False)


class Report(StrictModel):
    study: Digest
    cases: int
    configurations: int
    unpriced: int
    matching: int
    choices: list[Result]


def summarize(run, rows, count):
    first = rows[0]
    if len({r["repeat"] for r in rows}) != len(rows) or any(
        r["model"] != run["model"]
        or type(r["count"]) is not int
        or r["count"] != count
        or type(r["correct"]) is not int
        or not 0 <= r["correct"] <= count
        or not math.isfinite(r["p95_ms"])
        or r["p95_ms"] < 0
        for r in rows
    ):
        raise ValueError("Inconsistent benchmark passes")
    correct = sum(r["correct"] for r in rows)
    attempts = count * len(rows)
    if first["mode"] == "operands":
        path = "Field extraction"
    elif first.get("classifier_layers"):
        path = "Classifier"
    elif first.get("calibrated"):
        path = "Calibrated"
    else:
        path = "Generation"
    # Missing prices and zero correct answers never become free predictions.
    cost = None
    if correct and all(
        r.get("hourly_usd") and r.get("warm_usd") is not None and r["warm_usd"] > 0 for r in rows
    ):
        cost = math.fsum(r["warm_usd"] for r in rows) * 1000 / correct
    return Result(
        run_id=run["id"],
        model=run["model"],
        source=run["source"],
        device=first["device"],
        path=path,
        bits=first["bits"],
        mode=first["mode"],
        width=first["width"],
        calibrated=first.get("calibrated", False),
        classifier_layers=first.get("classifier_layers"),
        document_layers=first.get("document_layers"),
        field_kernel=first.get("field_kernel"),
        total_layers=first.get("total_layers"),
        repeats=len(rows),
        attempts=attempts,
        correct=correct,
        accuracy_pct=100 * correct / attempts,
        p95_ms=max(r["p95_ms"] for r in rows),
        warm_usd_per_1000_correct=cost,
    )


def results(study):
    for run in study["runs"]:
        if run["state"] != "completed" or run["study"] != study["study"]:
            continue
        if not run["rows"] or run.get("expected", len(run["rows"])) != len(run["rows"]):
            continue
        groups = defaultdict(list)
        for row in run["rows"]:
            key = tuple(
                row.get(k)
                for k in (
                    "device",
                    "compute",
                    "bits",
                    "mode",
                    "width",
                    "hourly_usd",
                    "calibrated",
                    "document_layers",
                    "field_kernel",
                    "classifier_layers",
                    "total_layers",
                    "label_count",
                )
            )
            groups[key].append(row)
        for rows in groups.values():
            yield summarize(run, rows, study["count"])


def compare(study, criteria):
    """Pick a configuration per model and execution path, never across unlike paths."""

    def key(r):
        cost = r.warm_usd_per_1000_correct or math.inf
        if criteria.rank_by == "cost":
            return cost, -r.accuracy_pct, r.p95_ms
        if criteria.rank_by == "latency":
            return r.p95_ms, -r.accuracy_pct, cost
        return -r.accuracy_pct, r.p95_ms, cost

    records = list(results(study))
    matches = [
        r
        for r in records
        if r.accuracy_pct >= criteria.minimum_accuracy_pct
        and (criteria.maximum_p95_ms is None or r.p95_ms <= criteria.maximum_p95_ms)
        and (criteria.rank_by != "cost" or r.warm_usd_per_1000_correct is not None)
    ]
    best = {}
    # Studio and MCP must pick the same run even after a study is restored in a
    # different file order. Only break ties after comparing all three metrics.
    for result in sorted(matches, key=lambda r: (key(r), r.run_id)):
        best.setdefault((result.model, result.path), result)
    return Report(
        study=study["study"],
        cases=study["count"],
        configurations=len(records),
        unpriced=sum(r.warm_usd_per_1000_correct is None for r in records),
        matching=len(matches),
        choices=list(best.values()),
    )
