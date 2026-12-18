"""Supervised label trials. Only training text and unlabelled dev inputs enter MLX."""

import math
from dataclasses import dataclass, replace
from typing import Annotated, Literal
from uuid import UUID

from pydantic import Field

from ..learning_models import Contract, Digest
from ..source_data import encode, normalize
from ..store import Conflict
from . import orders
from .recipe import LIMIT_SECONDS, MAX_STEPS, RECIPE, digest, metrics

MAX_TRAIN = MAX_STEPS // RECIPE["epochs"] * RECIPE["batch"]
MAX_DEV = 96
MAX_PROMPT = 384
MAX_LABEL = 32


ShortName = Annotated[str, Field(min_length=1, max_length=MAX_LABEL)]
StoredNames = Annotated[list[ShortName], Field(min_length=2, max_length=32)]


class LabelName(Contract):
    label: ShortName
    name: ShortName


LabelNames = Annotated[list[LabelName], Field(min_length=2, max_length=32)]


def names_digest(names):
    ordered = sorted(names, key=lambda pair: pair.label)
    return digest(encode([pair.model_dump() for pair in ordered]))


MAX_EXTRA = 64


class TrainingExample(Contract):
    prompt: str = Field(min_length=1, max_length=MAX_PROMPT)
    label: ShortName


TrainingExamples = Annotated[list[TrainingExample], Field(min_length=1, max_length=MAX_EXTRA)]


class AddedRows(Contract):
    """Enough to verify a saved adapter and reject training inputs without saving their text."""

    training_sha256: Digest
    examples_sha256: Digest
    extra_grade_keys: list[Digest] | None = Field(default=None, min_length=1, max_length=26)
    identities: list[Digest] = Field(min_length=1, max_length=MAX_EXTRA)
    labels: list[Annotated[int, Field(strict=True, ge=0, le=31)]] = Field(
        min_length=1, max_length=MAX_EXTRA
    )


class ExtraInfo(Contract):
    count: int = Field(strict=True, ge=1, le=MAX_EXTRA)
    examples_sha256: Digest
    index_sha256: Digest


class Batch(Contract):
    order_balance: Literal["v1"] | None = None
    added: int | None = Field(default=None, strict=True, ge=1, le=MAX_EXTRA)
    label_names_sha256: Digest | None = None
    dataset_id: Digest
    dev_sha256: Digest
    evidence_kind: Literal["customer", "synthetic"]
    test_reserved: int = Field(strict=True, ge=1, le=1000)
    training: list[tuple[str, str]] = Field(min_length=4, max_length=MAX_TRAIN)
    prompts: list[str] = Field(min_length=1, max_length=MAX_DEV)

    @property
    def labels(self):
        return tuple(sorted({answer for _, answer in self.training}))

    @property
    def additions(self) -> AddedRows | None:
        if not self.added:
            return None
        tail = self.training[-self.added :]
        labels = self.labels
        return AddedRows(
            training_sha256=digest(encode(self.training)),
            examples_sha256=digest(encode(tail)),
            identities=[orders.identity(prompt) for prompt, _ in tail],
            extra_grade_keys=sorted({orders.grade_key(self.dataset_id, q) for q, _ in tail})
            if self.order_balance
            else None,
            labels=[labels.index(label) for _, label in tail],
        )

    def for_model(self):
        # Keep original prompts in recipes, reviews and error reports. Only the
        # in-memory worker batch receives the explicitly approved representation.
        if not self.order_balance:
            return self
        return self.model_copy(
            update={
                "training": [(orders.format_order(q), label) for q, label in self.training],
                "prompts": [orders.format_order(q) for q in self.prompts],
            }
        )

    def recipe(self, saved: AddedRows | None = None):
        # On replay only the original training rows are available. Bind these and
        # every non-text field to the original worker's recipe.
        extra = saved or self.additions
        info = None
        if extra is not None:
            base = self.training if saved else self.training[: -self.added]
            info = ExtraInfo(
                count=len(extra.identities),
                examples_sha256=extra.examples_sha256,
                index_sha256=digest(
                    encode([digest(encode(base)), extra.model_dump(exclude_none=True)])
                ),
            )
        return Description(
            order_balance=self.order_balance,
            added_examples=info,
            label_names_sha256=self.label_names_sha256,
            dataset_id=self.dataset_id,
            dev_sha256=self.dev_sha256,
            evidence_kind=self.evidence_kind,
            test_reserved=self.test_reserved,
            training_sha256=extra.training_sha256 if extra else digest(encode(self.training)),
            inputs_sha256=digest(encode(self.prompts)),
            label_count=len(self.labels),
            train=len(self.training) + (len(saved.identities) if saved else 0),
            cases=len(self.prompts),
        ).recipe()


class Description(Contract):
    """Only this bounded data varies in a local recipe. No free text from an operator."""

    order_balance: Literal["v1"] | None = None
    added_examples: ExtraInfo | None = None

    label_names_sha256: Digest | None = None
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
        if self.added_examples and self.train - self.added_examples.count < 2 * self.label_count:
            raise ValueError("Additional examples cannot replace original training rows.")
        batches = math.ceil(self.train / RECIPE["batch"])
        epochs = min(6, max(2, round(RECIPE["steps"] / batches)))
        return {
            **RECIPE,
            **({"order_balance": self.order_balance} if self.order_balance else {}),
            **({"added_examples": self.added_examples.model_dump()} if self.added_examples else {}),
            **({"label_names_sha256": self.label_names_sha256} if self.label_names_sha256 else {}),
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

    label_names: list[LabelName] | None = None
    replay: AddedRows | None = None
    can_calculate_balance: bool = False

    def review_qa(self, prompts):
        """One-based rows whose QA grade the adapter never saw during training."""
        if not self.batch.order_balance:
            return []
        dataset = self.batch.dataset_id
        known = {orders.grade_key(dataset, q) for q, _ in self.batch.training}
        if self.replay and self.replay.extra_grade_keys:
            known.update(self.replay.extra_grade_keys)
        return [i for i, q in enumerate(prompts, 1) if orders.grade_key(dataset, q) not in known]

    def with_balance(self, enabled):
        if not enabled:
            return self
        if not self.can_calculate_balance:
            raise Conflict("Use distinct orders with only Stock, Reserved, Order and QA.")
        return replace(self, batch=self.batch.model_copy(update={"order_balance": "v1"}))

    def recipe(self):
        return self.batch.recipe(self.replay)

    def with_examples(self, examples: TrainingExamples | None):
        from ..reviewed_uploads import CONTACT, CONTROL, MARKER, redact

        if not examples:
            return self
        if self.label_names or self.replay or self.batch.added:
            raise ValueError("Add examples only to the original training split.")
        if len(examples) + len(self.batch.training) > MAX_TRAIN:
            raise Conflict(f"Use at most {MAX_TRAIN} training rows including additional examples.")
        seen = set(self.known_inputs)
        rows = list(self.batch.training)
        codes = set(self.batch.labels)
        for i, example in enumerate(examples, 1):
            prompt = example.prompt
            if (
                not valid_prompt(prompt)
                or CONTACT.search(prompt)
                or CONTROL.search(prompt)
                or MARKER in prompt
                or redact(prompt)[1]
            ):
                raise Conflict(
                    f"Check training example {i} for length, private data or special tokens."
                )
            if example.label not in codes:
                raise Conflict(f"Use an original training label for example {i}.")
            if self.batch.order_balance:
                orders.format_order(prompt)
            identity = orders.identity(prompt)
            if identity in seen or digest(normalize(prompt).encode()) in seen:
                raise Conflict(f"Training example {i} repeats another example or a saved input.")
            seen.add(identity)
            rows.append((prompt, example.label))
        return replace(
            self,
            known_inputs=seen,
            batch=self.batch.model_copy(update={"training": rows, "added": len(examples)}),
        )

    @property
    def codes(self):
        # MLX indexes its own sorted vocabulary. Map back before grading or returning a label.
        if not self.label_names:
            return self.batch.labels
        by_name = {p.name: p.label for p in self.label_names}
        return tuple(by_name[name] for name in self.batch.labels)

    @property
    def stored_names(self):
        return [p.name for p in self.label_names] if self.label_names else None

    def restore(
        self, values: list[str] | None, extra: AddedRows | None = None, order_balance=False
    ):
        plan = self.with_balance(order_balance)
        if values is not None:
            plan = plan.with_names(
                [
                    LabelName(label=code, name=name)
                    for code, name in zip(self.batch.labels, values, strict=True)
                ]
            )
        if extra is not None:
            if (
                len(extra.labels) != len(extra.identities)
                or len(set(extra.identities)) != len(extra.identities)
                or set(extra.identities) & plan.known_inputs
                or max(extra.labels) >= len(plan.codes)
            ):
                raise ValueError("Invalid extra training examples")
            plan = replace(
                plan, replay=extra, known_inputs=plan.known_inputs.union(extra.identities)
            )
        return plan

    def with_names(self, names: list[LabelName] | None):
        from ..reviewed_uploads import CONTACT, CONTROL, MARKER, redact

        if names is None:
            return self
        ordered = sorted(names, key=lambda pair: pair.label)
        if tuple(p.label for p in ordered) != self.batch.labels:
            raise Conflict("Name each training label exactly once.")
        mapping = {p.label: p.name for p in ordered}
        if len({normalize(name) for name in mapping.values()}) != len(mapping):
            raise Conflict("Use a different name for each training label.")
        if any(
            len(name.encode()) > MAX_LABEL
            or not name.isprintable()
            or "<|" in name
            or CONTACT.search(name)
            or CONTROL.search(name)
            or MARKER in name
            or redact(name)[1]
            for name in mapping.values()
        ):
            raise Conflict(
                "Use plain names up to 32 UTF-8 bytes without contact details or secrets."
            )
        batch = self.batch.model_copy(
            update={
                "training": [(prompt, mapping[code]) for prompt, code in self.batch.training],
                "label_names_sha256": names_digest(ordered),
            }
        )
        return replace(self, batch=batch, label_names=ordered)

    def coverage(self):
        from collections import Counter

        mapping = {pair.name: pair.label for pair in self.label_names or []}
        train = Counter(mapping.get(label, label) for _, label in self.batch.training)
        if self.replay:
            codes = self.codes
            train.update(codes[i] for i in self.replay.labels)
        dev = Counter(self.expected)
        return [
            {"label": label, "train": train[label], "dev": dev[label]}
            for label in sorted(train.keys() | dev.keys())
        ]

    def compare(self, report: ReviewedReport):
        labels = self.codes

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
            "labels": tuple(sorted(labels)),
            "unseen": sum(answer not in labels for answer in self.expected),
            "base": metrics(rows, "base"),
            "tuned": metrics(rows, "tuned"),
            "train_seconds": report.train_seconds,
            "adapter_sha256": report.adapter_sha256,
        }


class PreviousTrial(Contract):
    """One generation of verified decisions, indexed by the original training labels."""

    run_id: UUID
    adapter_sha256: Digest
    recipe_sha256: Digest
    dataset_id: Digest
    dev_sha256: Digest
    named: bool
    choices: list[Choice] = Field(min_length=1, max_length=MAX_DEV)

    @classmethod
    def capture(cls, identifier, plan, result):
        indices = {label: index for index, label in enumerate(result["labels"])}
        return cls(
            run_id=identifier,
            adapter_sha256=result["adapter_sha256"],
            recipe_sha256=digest(encode(plan.recipe())),
            dataset_id=plan.batch.dataset_id,
            dev_sha256=plan.batch.dev_sha256,
            named=bool(plan.label_names),
            choices=[
                Choice(
                    index=indices[r["tuned"]] if r["tuned"] is not None else None, ms=r["tuned_ms"]
                )
                for r in result["rows"]
            ],
        )

    def attach(self, plan, result):
        if self.dataset_id != plan.batch.dataset_id or self.dev_sha256 != plan.batch.dev_sha256:
            raise ValueError("Previous trial checked a different split")
        rows, labels = result["rows"], result["labels"]
        fixed = regressions = 0
        for row, choice in zip(rows, self.choices, strict=True):
            if choice.index is not None and choice.index >= len(labels):
                raise ValueError("Previous label outside the training vocabulary")
            row["previous"] = labels[choice.index] if choice.index is not None else None
            row["previous_ms"] = choice.ms
            before = row["previous"] == row["expected"]
            after = row["tuned"] == row["expected"]
            fixed += after and not before
            regressions += before and not after
        result["previous"] = {
            "run_id": str(self.run_id),
            "adapter_sha256": self.adapter_sha256,
            "recipe_sha256": self.recipe_sha256,
            "named": self.named,
            "tuned": metrics(rows, "previous"),
            "fixed": fixed,
            "regressions": regressions,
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
    inputs = [t["input"] for t in train + dev + tasks("test")]
    identities = {orders.identity(q) for q in inputs}
    compatible = len(identities) == len(inputs) and all(
        orders.parse(t["input"]) is not None for t in train + dev
    )
    known_inputs = identities | {digest(normalize(q).encode()) for q in inputs}
    return Plan(batch, [t["expected"] for t in dev], known_inputs, can_calculate_balance=compatible)
