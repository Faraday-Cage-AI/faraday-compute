"""Supervised label trials. Only training text and unlabelled dev inputs enter MLX."""

import math
from dataclasses import dataclass
from typing import Literal

from pydantic import Field

from ..learning_models import Contract, Digest
from ..source_data import encode, normalize
from ..store import Conflict
from .recipe import LIMIT_SECONDS, MAX_STEPS, RECIPE, digest, metrics

MAX_TRAIN = MAX_STEPS // RECIPE["epochs"] * RECIPE["batch"]
MAX_DEV = 96
MAX_PROMPT = 384
MAX_LABEL = 32


class Batch(Contract):
    dataset_id: Digest
    dev_sha256: Digest
    evidence_kind: Literal["customer", "synthetic"]
    test_reserved: int = Field(strict=True, ge=1, le=1000)
    training: list[tuple[str, str]] = Field(min_length=4, max_length=MAX_TRAIN)
    prompts: list[str] = Field(min_length=1, max_length=MAX_DEV)

    @property
    def labels(self):
        return tuple(sorted({answer for _, answer in self.training}))

    def recipe(self):
        return Description(
            dataset_id=self.dataset_id,
            dev_sha256=self.dev_sha256,
            evidence_kind=self.evidence_kind,
            test_reserved=self.test_reserved,
            training_sha256=digest(encode(self.training)),
            inputs_sha256=digest(encode(self.prompts)),
            label_count=len(self.labels),
            train=len(self.training),
            cases=len(self.prompts),
        ).recipe()


class Description(Contract):
    """Only this bounded data varies in a local recipe. No free text from an operator."""

    dataset_id: Digest
    dev_sha256: Digest
    evidence_kind: Literal["customer", "synthetic"]
    test_reserved: int = Field(strict=True, ge=1, le=1000)
    training_sha256: Digest
    inputs_sha256: Digest
    label_count: int = Field(strict=True, ge=2, le=32)
    train: int = Field(strict=True, ge=4, le=MAX_TRAIN)
    cases: int = Field(strict=True, ge=1, le=MAX_DEV)

    def recipe(self):
        # Match the demo's optimizer budget on smaller uploads. Bound repetition
        # and use training size alone, never development labels or performance.
        batches = math.ceil(self.train / RECIPE["batch"])
        epochs = min(6, max(2, round(RECIPE["steps"] / batches)))
        return {
            **RECIPE,
            "epochs": epochs,
            "recipe": "qwen3-reviewed-labels-v1",
            "synthetic_only": self.evidence_kind == "synthetic",
            "evidence_kind": self.evidence_kind,
            "dataset_id": self.dataset_id,
            "training_sha256": self.training_sha256,
            "audit_sha256": self.dev_sha256,
            "inputs_sha256": self.inputs_sha256,
            "split": "dev",
            "test_reserved": self.test_reserved,
            "label_count": self.label_count,
            "train": self.train,
            "cases": self.cases,
            "steps": batches * epochs,
            "decoding": "greedy training labels, one input per request",
            "max_tokens": MAX_LABEL + 1,
        }


class Choice(Contract):
    # The only saved predictions are indices into the training vocabulary.
    index: int | None = Field(strict=True, ge=0, le=31)
    ms: float = Field(strict=True, ge=0, le=LIMIT_SECONDS * 1000, allow_inf_nan=False)


class ReviewedReport(Contract):
    recipe_sha256: Digest
    adapter_sha256: Digest
    train_seconds: float = Field(strict=True, gt=0, le=LIMIT_SECONDS)
    baseline: list[Choice] = Field(min_length=1, max_length=MAX_DEV)
    tuned: list[Choice] = Field(min_length=1, max_length=MAX_DEV)


@dataclass(frozen=True)
class Plan:
    batch: Batch
    expected: list[str]
    known_inputs: set[str]

    def coverage(self):
        from collections import Counter

        train = Counter(label for _, label in self.batch.training)
        dev = Counter(self.expected)
        return [
            {"label": label, "train": train[label], "dev": dev[label]}
            for label in sorted(train.keys() | dev.keys())
        ]

    def compare(self, report: ReviewedReport):
        labels = self.batch.labels

        def decode(prediction):
            if prediction.index is None:
                return None
            if prediction.index >= len(labels):
                raise ValueError("Unexpected decision index")
            return labels[prediction.index]

        rows = [
            {
                "order": prompt,
                "expected": answer,
                "base": decode(before),
                "tuned": decode(after),
                "base_ms": before.ms,
                "tuned_ms": after.ms,
            }
            for prompt, answer, before, after in zip(
                self.batch.prompts, self.expected, report.baseline, report.tuned, strict=True
            )
        ]
        return {
            "rows": rows,
            "labels": labels,
            "unseen": sum(answer not in labels for answer in self.expected),
            "base": metrics(rows, "base"),
            "tuned": metrics(rows, "tuned"),
            "train_seconds": report.train_seconds,
            "adapter_sha256": report.adapter_sha256,
        }


def valid_prompt(text):
    return bool(text.strip()) and len(text.encode()) <= MAX_PROMPT and "<|" not in text


def prepare(service, profile, identifier):
    from .. import cpu_trial
    from ..connectors import strict_json
    from ..dataset_environment import prepare_dataset

    dataset = service.artifacts.load("datasets", identifier)
    # A configured local-qualification profile must always remain synthetic only.
    if not cpu_trial.permitted(
        dataset, service.settings, profile, synthetic_only=profile is not None
    ):
        raise Conflict("Choose a reviewed supervised dataset from this workspace.")
    if dataset["spec"]["metric"] != "exact_match":
        raise Conflict("Use one short text label per input for local LoRA.")
    if dataset["counts"]["train"] > MAX_TRAIN or dataset["counts"]["dev"] > MAX_DEV:
        raise Conflict(
            f"Use at most {MAX_TRAIN} training rows and {MAX_DEV} development rows for a local run."
        )
    _, files = prepare_dataset(service, identifier)

    def tasks(split):
        # Environment task IDs include upload metadata. Sorting by them would
        # change batches and the learned weights when only a filename changed.
        records = [
            strict_json(line) for line in files[split + ".tasks.jsonl"].decode().splitlines()
        ]
        return sorted(records, key=lambda task: digest(task["input"].encode()))

    train, dev = tasks("train"), tasks("dev")
    if cpu_trial.offer(train, "exact_match") != "labels":
        raise Conflict(
            "Use 2–32 training labels and at least twice as many training rows as labels."
        )
    if any(not valid_prompt(t["input"]) for t in train + dev):
        raise Conflict(f"Inputs must fit in {MAX_PROMPT} UTF-8 bytes and exclude special tokens.")
    if any(
        len(t["expected"].encode()) > MAX_LABEL
        or not t["expected"].isprintable()
        or "<|" in t["expected"]
        for t in train
    ):
        raise Conflict(f"Choose plain training labels up to {MAX_LABEL} UTF-8 bytes.")
    batch = Batch(
        dataset_id=identifier,
        dev_sha256=digest(files["dev.tasks.jsonl"]),
        evidence_kind=dataset["evidence_kind"],
        test_reserved=dataset["counts"]["test"],
        training=[(t["input"], t["expected"]) for t in train],
        prompts=[t["input"] for t in dev],
    )
    # Only input hashes stay with the operator for the fresh-input check. No
    # test answer participates in admission, optimization, scoring or inference.
    known_inputs = {digest(normalize(t["input"]).encode()) for t in train + dev + tasks("test")}
    return Plan(batch, [t["expected"] for t in dev], known_inputs)
