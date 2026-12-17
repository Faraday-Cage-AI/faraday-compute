"""Fit a CPU tree on a separate set of unlabeled, synthetic teacher inputs.

The GPU worker sees neither held-out labels nor scores. Only local JSON data
is persisted. A prediction requires an explicit, completed study and digest.
"""

import hashlib
import json
import math
from pathlib import Path
from time import perf_counter
from typing import Annotated, Literal
from uuid import UUID

from pydantic import Field, StrictInt, StrictStr

from ..learning_models import Digest
from ..models import StrictModel
from ..table_tree import features, fit, predict, transform
from . import numeric
from .study import decision, load_study, questions, read_rows

FieldName = Annotated[str, Field(pattern=r"^[A-Za-z][A-Za-z0-9_]{0,47}$")]
Value = (
    Annotated[StrictInt, Field(ge=-9999999999, le=9999999999)]
    | Annotated[StrictStr, Field(min_length=1, max_length=64)]
)


Row = Annotated[dict[FieldName, Value], Field(min_length=1, max_length=8)]


class Student(StrictModel):
    run_id: UUID
    bits: Literal[4, 8, 16]
    sha256: Digest
    evidence_kind: Literal["synthetic"]


class Trial(Student):
    rows: list[Row] = Field(min_length=1, max_length=32)


class Prediction(StrictModel):
    run_id: UUID
    bits: Literal[4, 8, 16]
    sha256: Digest
    execution: Literal["operator_cpu"]
    evidence_kind: Literal["synthetic"]
    provider_requests: Literal[0]
    predictions: list[Annotated[str, Field(pattern=r"^[a-z]{1,32}$")]] = Field(
        min_length=1, max_length=32
    )


def columns(study):
    return study.numeric.fields + study.transfer.categories


def dataset(folder, study, training):
    if study.transfer is None:
        raise ValueError("No transfer set installed")
    rows = read_rows(folder / "transfer.jsonl", study.transfer.sha256)
    if not 16 <= len(rows) <= 512 or any(
        set(r) != {"id", "input"} or type(r["input"]) is not str or len(r["input"]) > 8192
        for r in rows
    ):
        raise ValueError("Expected unlabeled transfer rows")
    held = questions(folder, study)
    if study.numeric.category:
        numeric.categories(training, rows, study.numeric.category)
    reserved = {r["id"] for r in training + held}
    seen = set()
    transfer_tags = [set() for _ in study.transfer.categories]
    held_tags = [set() for _ in study.transfer.categories]
    for i, r in enumerate([*training, *rows, *held]):
        values = numeric._fields(r["input"])
        if set(values) != set(columns(study)):
            raise ValueError("Declare every field before distillation")
        quantities = numeric.features(r["input"], study.numeric.fields)
        tags = [values[k] for k in study.transfer.categories]
        if any(type(v) is not str or not 1 <= len(v) <= 64 for v in tags):
            raise ValueError("Expected short text categories")
        if i >= len(training):
            vocabulary = transfer_tags if i < len(training) + len(rows) else held_tags
            for choices, tag in zip(vocabulary, tags, strict=True):
                choices.add(tag)
        key = tuple(quantities + tags)
        if key in seen:
            raise ValueError("Overlapping distillation records")
        seen.add(key)
    if len(study.numeric.fields) + sum(map(len, transfer_tags)) > 16:
        raise ValueError("Use at most sixteen encoded columns")
    if any(not test <= known for test, known in zip(held_tags, transfer_tags, strict=True)):
        raise ValueError("Transfer examples must cover all test categories")
    if any(r["id"] in reserved for r in rows):
        raise ValueError("Overlapping transfer IDs")
    return [r["input"] for r in rows]


def vector(model, row):
    if row.keys() != set(model["fields"]) | model["categories"].keys():
        raise ValueError("Check the synthetic fields")
    encoded = []
    for name in model["fields"]:
        value = row[name]
        if type(value) is not int or abs(value) > 9999999999:
            raise ValueError("Expected integer quantities")
        encoded.append(value)
    for name, options in model["categories"].items():
        if row[name] not in options:
            raise ValueError("Unknown category")
        encoded.extend(int(row[name] == opt) for opt in options)
    return encoded


def record(prompt, fields):
    row = numeric._fields(prompt)
    row.update(zip(fields, numeric.features(prompt, fields), strict=True))
    return row


def _size(node):
    if "prediction" in node:
        n, ones = node["n"], node["positive"]
        return min(n - ones, ones), 1, 0
    a, b, c = _size(node["le"])
    x, y, z = _size(node["gt"])
    return a + x, b + y, 1 + max(c, z)


def _fit_student(data, targets, categories):
    """Try a category first when it can simplify the same teacher decisions.

    A greedy numeric split can latch onto incidental magnitudes before it
    considers a categorical interaction. Keep the original tree unless a
    smaller one has at most as many training errors. Only transfer rows enter.
    """
    tree = fit(data, targets)
    errors, leaves, depth = _size(tree)
    for field in categories:
        if leaves <= 2:
            break
        groups = [[i for i, row in enumerate(data) if row[field] == v] for v in (0, 1)]
        if min(map(len, groups)) < 3:
            continue
        left, right = [
            fit([data[i] for i in ids], [targets[i] for i in ids], depth=1) for ids in groups
        ]
        trial = {"feature": field, "cut": 0.5, "le": left, "gt": right}
        loss, count, height = _size(trial)
        if loss <= errors and (count, height) < (leaves, depth):
            tree, errors, leaves, depth = trial, loss, count, height
    return tree


def distill(study, prompts, responses):
    """Accept a whole teacher pass or none. Never remove errors or use the evaluation answers."""
    if not 16 <= len(prompts) <= 512 or len(responses) != len(prompts):
        raise ValueError("Incomplete transfer pass")
    targets = []
    for result in responses:
        label = decision(result, study.numeric.labels if study.numeric.single_token else None)
        if label not in study.numeric.labels:
            raise ValueError("Unusable teacher response")
        targets.append(study.numeric.labels.index(label))
    if min(targets.count(i) for i in (0, 1)) < 3:
        raise ValueError("Need at least three teacher decisions per class")
    fields = study.numeric.fields
    inputs = [record(p, fields) for p in prompts]
    options = {k: sorted({r[k] for r in inputs}) for k in study.transfer.categories}
    width = len(fields) + sum(map(len, options.values()))
    if width > 16:
        raise ValueError("Use at most sixteen encoded columns")
    model = {"fields": fields, "categories": options, "labels": study.numeric.labels}
    rows = [vector(model, x) for x in inputs]
    terms = features(list(range(width)), list(range(len(fields))))
    model["terms"] = terms
    model["tree"] = _fit_student(
        [transform(row, terms) for row in rows], targets, range(len(fields), width)
    )
    return model


def infer(model, rows):
    return [
        model["labels"][predict(vector(model, row), model["terms"], model["tree"])] for row in rows
    ]


def save(job: Path, bits, study, prompts, output, evaluation):
    t = perf_counter()
    model = distill(study, prompts, output["answers"])
    fit_s = perf_counter() - t
    records = [record(p, study.numeric.fields) for p in evaluation]
    t = perf_counter()
    decisions = infer(model, records)
    seconds = perf_counter() - t
    data = json.dumps(model, ensure_ascii=True, separators=(",", ":"), allow_nan=False).encode()
    path = job / f"student-{bits}.json"
    path.write_bytes(data)
    return dict(
        bits=bits,
        sha256=hashlib.sha256(data).hexdigest(),
        bytes=len(data),
        fields=study.numeric.fields,
        categories=study.transfer.categories,
        teacher_s=output["seconds"],
        teacher_examples=len(prompts),
        fit_s=fit_s,
        cpu_s=seconds,
        decisions=decisions,
    )


def report(row, expected, price):
    decisions = row["decisions"]
    if len(decisions) != len(expected) or any(
        not math.isfinite(row[k]) or row[k] <= 0 for k in ("teacher_s", "fit_s", "cpu_s")
    ):
        raise ValueError("Invalid CPU receipt")
    pairs = list(zip(decisions, expected, strict=True))
    return {
        **{
            k: row[k]
            for k in (
                "bits",
                "sha256",
                "bytes",
                "fields",
                "categories",
                "teacher_s",
                "teacher_examples",
                "fit_s",
                "cpu_s",
            )
        },
        "teacher_usd": price * row["teacher_s"] / 3600 if price else None,
        "count": len(pairs),
        "correct": sum(a == b for a, b in pairs),
        "false_ship": sum(a == "ship" and b == "hold" for a, b in pairs),
    }


def serve(folder, tenant, trial):
    if not folder:
        raise ValueError("Missing study")
    study, stamp = load_study(folder, tenant)
    job = folder / "runs" / str(trial.run_id)
    if job.is_symlink() or job.parent.is_symlink() or (job / "summary.json").is_symlink():
        raise ValueError("Invalid run path")
    info = json.loads((job / "summary.json").read_bytes())
    if (
        study.transfer is None
        or info["study"] != stamp
        or info["id"] != str(trial.run_id)
        or info.get("distill") is not True
        or info["state"] != "completed"
        or info["source"] != "local"
        or not any(
            x["bits"] == trial.bits and x["sha256"] == trial.sha256 for x in info["students"]
        )
    ):
        raise ValueError("Choose a completed local run")
    path = job / f"student-{trial.bits}.json"
    if path.is_symlink() or not path.is_file() or path.stat().st_size > 128 * 1024:
        raise ValueError("Invalid student file")
    data = path.read_bytes()
    if hashlib.sha256(data).hexdigest() != trial.sha256:
        raise ValueError("Changed student file")
    answers = infer(json.loads(data), trial.rows)
    return Prediction(
        run_id=trial.run_id,
        bits=trial.bits,
        sha256=trial.sha256,
        execution="operator_cpu",
        evidence_kind="synthetic",
        provider_requests=0,
        predictions=answers,
    )
