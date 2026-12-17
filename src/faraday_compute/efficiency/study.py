"""Private, operator-installed inference studies. Aggregate results only in the API."""

import hashlib
import json
import math
import statistics
from dataclasses import dataclass
from pathlib import Path
from typing import Annotated, Literal
from uuid import UUID

from pydantic import Field, StrictBool, model_validator

from ..learning_models import Digest, Name
from ..models import StrictModel
from . import records


def digest(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


class Checkpoint(StrictModel):
    name: Name
    base: Path
    base_sha256: Digest
    adapter: Path
    weights_sha256: Digest
    config_sha256: Digest


class NumericSpec(StrictModel):
    learn_cutoffs: StrictBool = False
    single_token: StrictBool = False
    category: str | None = Field(None, pattern=r"^[A-Za-z][A-Za-z0-9_]{0,47}$")
    sha256: Digest
    fields: list[Annotated[str, Field(pattern=r"^[A-Za-z][A-Za-z0-9_]{0,47}$")]] = Field(
        min_length=1, max_length=5
    )
    labels: list[Annotated[str, Field(pattern=r"^[a-z]{1,32}$")]] = Field(
        min_length=2, max_length=2
    )

    @model_validator(mode="after")
    def distinct(self):
        if self.category in self.fields:
            raise ValueError("Category must be distinct from integer fields")
        if len(set(self.fields)) != len(self.fields) or len(set(self.labels)) != 2:
            raise ValueError("Need distinct fields and labels")
        return self


class Transfer(StrictModel):
    sha256: Digest
    categories: list[Annotated[str, Field(pattern=r"^[A-Za-z][A-Za-z0-9_]{0,47}$")]] = Field(
        default_factory=list, max_length=4
    )


class Study(StrictModel):
    operations_sha256: Digest | None = None
    glossary_sha256: Digest | None = None
    transfer: Transfer | None = None
    numeric: NumericSpec | None = None
    tasks: dict[Name, NumericSpec] | None = Field(None, min_length=2, max_length=8)
    tenant: Name
    evidence_kind: Literal["synthetic"]
    backend: Literal["metal", "cuda"]
    hourly_usd: float | None = Field(None, gt=0, le=10000, allow_inf_nan=False)
    checkpoints: list[Checkpoint] = Field(min_length=1, max_length=8)
    prompts_sha256: Digest
    answers_sha256: Digest
    max_tokens: int = Field(default=8, ge=1, le=128, strict=True)

    @property
    def specs(self):
        return list(self.tasks.values()) if self.tasks else ([self.numeric] if self.numeric else [])

    @property
    def single_token(self):
        return bool(self.tasks or (self.numeric and self.numeric.single_token))

    @model_validator(mode="after")
    def unique(self):
        if len(set(c.name for c in self.checkpoints)) != len(self.checkpoints):
            raise ValueError("Duplicate model")
        if self.glossary_sha256 and not self.operations_sha256:
            raise ValueError("A glossary requires document operations")
        if self.operations_sha256 and (self.specs or self.transfer):
            raise ValueError("Use document operations in a separate study")
        if self.tasks and (
            self.numeric or self.transfer or not all(spec.single_token for spec in self.specs)
        ):
            raise ValueError("Mixed tasks require independent single-token calibration")
        if self.single_token and self.max_tokens != 1:
            raise ValueError("Single-token classification requires max_tokens=1")
        if self.transfer:
            if self.numeric is None or len(self.numeric.fields) > 4:
                raise ValueError("CPU distillation requires one to four numeric fields")
            if self.numeric.category and self.numeric.category not in self.transfer.categories:
                raise ValueError("Include calibration category in transfer columns")
            columns = self.numeric.fields + self.transfer.categories
            if len(columns) != len(set(columns)):
                raise ValueError("Expected distinct columns")
        return self

    def checkpoint(self, name):
        for c in self.checkpoints:
            if c.name == name:
                return c
        raise ValueError("Unknown checkpoint")


class Variant(StrictModel):
    bits: Literal[4, 8, 16]
    mode: Literal["off", "decode", "sorted", "prefix", "compact", "adaptive", "grouped", "operands"]
    width: Literal[1, 4, 8, 16, 32, 64, 128]

    @model_validator(mode="after")
    def supported(self):
        if self.mode == "operands" and self.width > 16:
            raise ValueError("Document extraction supports up to 16 rows per batch")
        return self


ClassifierLayers = Literal["all"] | Annotated[int, Field(strict=True, ge=1, le=128)]


class Request(StrictModel):
    id: UUID
    study: Digest
    model: Name
    variants: list[Variant] = Field(min_length=1, max_length=12)
    repeats: int = Field(strict=True, ge=1, le=5)
    approved: StrictBool
    calibrate: StrictBool = False
    distill: StrictBool = False
    classifier_layers: ClassifierLayers | None = None
    document_layers: Literal[1, 3, 6, 10, 15] | None = None
    field_kernel: records.FieldKernel | None = None

    @model_validator(mode="after")
    def distinct(self):
        if not records.supported_depth(self.field_kernel, self.document_layers):
            raise ValueError(
                "Choose ten layers for field roles, one or ten for a glossary, "
                "or one layer for other field kernels"
            )
        if self.document_layers is not None and any(v.mode != "operands" for v in self.variants):
            raise ValueError("A shortened document model can only extract fields")
        if self.calibrate and any(v.mode == "operands" for v in self.variants):
            raise ValueError("Document extraction has its own fit")
        if self.classifier_layers is not None and (not self.calibrate or self.distill):
            raise ValueError("Use paired calibration without transfer for a classifier")
        if self.distill and not self.calibrate:
            raise ValueError("Distillation needs a calibrated teacher")
        if len({(v.bits, v.mode, v.width) for v in self.variants}) != len(self.variants):
            raise ValueError("Duplicate variant")
        return self


def load_study(folder, tenant):
    data = (folder / "study.json").read_bytes()
    study = Study.model_validate_json(data)
    if study.tenant != tenant:
        raise ValueError("Wrong workspace")
    return study, hashlib.sha256(data).hexdigest()


def read_rows(path, expected):
    if path.stat().st_size > 4 * 1024**2 or digest(path) != expected:
        raise ValueError("Data has changed")
    rows = [json.loads(line) for line in path.read_text().splitlines()]
    if (
        not 1 <= len(rows) <= 1024
        or len(set(r["id"] for r in rows)) != len(rows)
        or any(type(r["id"]) is not str or not r["id"] for r in rows)
    ):
        raise ValueError("Expected distinct synthetic cases")
    return rows


def questions(folder, study):
    rows = read_rows(folder / "prompts.jsonl", study.prompts_sha256)
    keys = {"id", "input", "task"} if study.tasks else {"id", "input"}
    if any(
        set(r) != keys
        or (study.tasks and type(r["task"]) is not str)
        or type(r["input"]) is not str
        or not r["input"].strip()
        or len(r["input"]) > 8192
        for r in rows
    ):
        raise ValueError("Use unlabeled synthetic prompts")
    if study.tasks and {r["task"] for r in rows} != set(study.tasks):
        raise ValueError("Expected exactly the installed tasks")
    return rows


def labels(folder, study):
    rows = read_rows(folder / "answers.jsonl", study.answers_sha256)
    if study.operations_sha256:
        prompts = questions(folder, study)
        return records.references(rows, prompts, records.training(folder, study, prompts))
    if any(
        set(r) != {"id", "expected"}
        or not isinstance(r["expected"], str)
        or not r["expected"].strip()
        for r in rows
    ):
        raise ValueError("Expected reference labels")
    lookup = {r["id"]: r["expected"].strip().casefold() for r in rows}
    prompts = questions(folder, study)
    if set(lookup) != {r["id"] for r in prompts}:
        raise ValueError("Prompt/answer mismatch")
    if study.tasks and any(lookup[r["id"]] not in study.tasks[r["task"]].labels for r in prompts):
        raise ValueError("Answer does not match task labels")
    return [lookup[r["id"]] for r in prompts]


def calibration_data(folder, study):
    """Validate the separate fit split before starting a worker, and again in that worker."""
    if not study.specs:
        raise ValueError("No numeric calibration installed")
    held = questions(folder, study)
    ids, records = set(), set()
    if not study.tasks:
        rows = read_rows(folder / "calibration.jsonl", study.numeric.sha256)
        _check_split(study.numeric, rows, held, ids, records)
        return rows
    result = []
    for task, spec in study.tasks.items():
        rows = read_rows(folder / f"calibration-{task}.jsonl", spec.sha256)
        if len(rows) + len(result) > 512:
            raise ValueError("Expected at most 512 total fit rows")
        subset = [r for r in held if r["task"] == task]
        _check_split(spec, rows, subset, ids, records)
        result.extend(dict(task=task, **r) for r in rows)
    return result


def _check_split(spec, rows, held, reserved_ids, reserved_records):
    from .numeric import categories, features, record_key

    if not 16 <= len(rows) <= 512 or any(
        set(r) != {"id", "input", "expected"}
        or type(r["input"]) is not str
        or len(r["input"]) > 8192
        or not r["input"].strip()
        or r["expected"] not in spec.labels
        for r in rows
    ):
        raise ValueError("Expected labeled calibration rows")
    if {r["expected"] for r in rows} != set(spec.labels):
        raise ValueError("Both labels must be present")
    if spec.category:
        categories(rows, held, spec.category)
    for r in [*held, *rows]:
        features(r["input"], spec.fields)
        key = record_key(r["input"])
        if r["id"] in reserved_ids or key in reserved_records:
            raise ValueError("Duplicate or overlapping fit and evaluation data")
        reserved_records.add(key)
        reserved_ids.add(r["id"])


@dataclass(frozen=True)
class TaskLabels:
    tasks: tuple[str, ...]
    specs: dict[str, NumericSpec]

    def weakest(self, pairs):
        totals = {key: [] for key in self.specs}
        for key, (predicted, expected) in zip(self.tasks, pairs, strict=True):
            totals[key].append(predicted == expected)
        return min(sum(hits) / len(hits) for hits in totals.values())


def decision(answer, token_labels=None):
    """Score a complete generation, or exactly one token under a separate contract."""
    if token_labels is None:
        return answer["output"].strip().casefold() if answer["stop"] is True else None
    if type(answer["tokens"]) is not int or answer["tokens"] != 1:
        raise ValueError("Expected exactly one generated token")
    if answer["stop"] is not False or answer["output"] not in token_labels:
        return None
    return answer["output"]


def summarize(result, expected, hourly_usd, *, token_labels=None):
    """Each batch incurs wall time once. Percentiles weight the experience of each row."""
    answers = result["answers"]
    batches = result["batches"]
    durations = [b["seconds"] for b in batches]
    if (
        not expected
        or len(answers) != len(expected)
        or not durations
        or result["seconds"] < sum(durations) - 1e-6
        or min(durations) <= 0
        or not all(math.isfinite(x) for x in [*durations, result["seconds"]])
    ):
        raise ValueError("Incomplete or invalid measurements")
    latency = []
    decisions = []
    counts = [0] * len(batches)
    longest = [0] * len(batches)
    mixed = isinstance(token_labels, TaskLabels)
    documents = isinstance(expected[0], records.Reference)
    extract = result["mode"] == "operands"
    if extract and not documents:
        raise ValueError("Missing document references")
    for index, a in enumerate(answers):
        i = a["batch"]
        tokens = a["tokens"]
        if (
            type(i) is not int
            or not 0 <= i < len(batches)
            or type(tokens) is not int
            or (tokens != 0 if extract else not 1 <= tokens <= 128)
            or type(a["stop"]) is not bool
            or (extract and not a["stop"])
        ):
            raise ValueError("Invalid request receipt")
        counts[i] += 1
        longest[i] = max(longest[i], a["tokens"])
        latency.append(durations[i] * 1000)
        allowed = token_labels.specs[token_labels.tasks[index]].labels if mixed else token_labels
        if documents:
            decisions.append(records.parse_answer(a["output"]) if a["stop"] else None)
        else:
            decisions.append(decision(a, allowed))
    if counts != [x["rows"] for x in batches] or min(counts) < 1 or max(counts) > result["width"]:
        raise ValueError("Batch coverage mismatch")
    word_counts = {}
    if "encoded_words" in result or "reused_words" in result:
        for name in ("encoded_words", "reused_words"):
            count = result.get(name)
            if not extract or type(count) is not int or not 0 <= count <= 750 * len(answers):
                raise ValueError("Invalid word counts")
            word_counts[name] = count
    targets = [ref.answer for ref in expected] if documents else expected
    pairs = list(zip(decisions, targets, strict=True))
    correct = sum(x == y for x, y in pairs)
    n = len(answers)
    rate = hourly_usd / 3600 if hourly_usd else None
    spend = rate * result["seconds"] if rate else None
    generated = sum(x["tokens"] for x in answers)
    # The first token comes from prefill. Count subsequent decoder row steps,
    # including the last step that generates EOS. This is work, not wall time.
    possible = sum(nrows * (tokens - 1) for nrows, tokens in zip(counts, longest, strict=True))
    actual = generated - n if result["mode"] in ("compact", "adaptive", "grouped") else possible
    if extract:
        actual = 0
    return {
        "mode": result["mode"],
        "decode_steps": actual,
        "finished_steps": 0 if extract else actual - (generated - n),
        "width": result["width"],
        "count": n,
        "correct": correct,
        **(records.breakdown(decisions, expected) if documents else {}),
        **({"worst_task_accuracy": token_labels.weakest(pairs)} if mixed else {}),
        "false_ship": sum(x == "ship" and y == "hold" for x, y in pairs),
        "truncated": decisions.count(None),
        "seconds": result["seconds"],
        "p50_ms": statistics.median(latency),
        "p95_ms": sorted(latency)[math.ceil(0.95 * n) - 1],
        **word_counts,
        "processed_tokens": result["prompt_tokens"],
        "generated_tokens": generated,
        "reused_tokens": sum(x["kv_reuse"] for x in batches),
        "padding_tokens": sum(x["padding"] for x in batches),
        "warm_usd": spend,
        "usd_per_1000": 1000 * spend / n if spend else None,
        "usd_per_1000_correct": 1000 * spend / correct if spend and correct else None,
        "usd_per_million_tokens": 1e6 * spend / (generated + result["prompt_tokens"])
        if spend and not extract
        else None,
    }
