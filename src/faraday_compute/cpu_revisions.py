"""Append explicitly reviewed, independent training examples to an immutable dataset."""

import re
from typing import Literal

from pydantic import Field, StrictBool, model_validator

from . import cpu_trial
from .connectors import strict_json
from .learning_models import Actor, Contract, Digest
from .reviewed_uploads import CONTACT, CONTROL, MARKER
from .source_data import encode, jsonl, normalize, sha
from .store import Conflict
from .trace_redaction import redact
from .training_variants import REFERENCE


class Addition(Contract):
    prompt: str = Field(min_length=1, max_length=4000)
    answer: str = Field(min_length=1, max_length=1000)
    group: Digest | None = None

    @model_validator(mode="after")
    def valid_fields(self):
        for value in (self.prompt, self.answer):
            if (
                not value.strip()
                or CONTROL.search(value)
                or CONTACT.search(value)
                or MARKER in value
                or redact(value)[1]
            ):
                raise ValueError("Use only permitted examples without private details")
        return self


class Revision(Contract):
    mode: cpu_trial.Mode
    expected_dev_sha256: Digest
    evidence_kind: Literal["customer", "synthetic"]
    rows: list[Addition] = Field(min_length=1, max_length=64)
    approved_by: Actor
    approved_for_training: StrictBool
    include_examples: StrictBool = False

    @model_validator(mode="after")
    def reviewed(self):
        if (
            not self.approved_for_training
            or not self.approved_by.strip()
            or CONTROL.search(self.approved_by)
            or redact(self.approved_by)[1]
        ):
            raise ValueError("Review and approve the training examples")
        for row in self.rows:
            if not row.group and self.evidence_kind == "customer":
                raise ValueError("Provide a hashed group for each company example")
        return self


class PreviewRevision(Revision):
    # Temporary labeled cases are allowed only on preview, never on storage.
    checks: list[Addition] = Field(default_factory=list, max_length=64)
    approved_for_evaluation: StrictBool = False

    @model_validator(mode="after")
    def independent(self):
        if self.checks and not self.approved_for_evaluation:
            raise ValueError("Approve these cases for temporary evaluation")
        if self.evidence_kind == "customer" and any(not r.group for r in self.checks):
            raise ValueError("Provide a hashed group for each company example")
        return self


class SaveRevision(Revision):
    preview_id: Digest
    approve_storage: StrictBool

    @model_validator(mode="after")
    def approved(self):
        if not self.approve_storage:
            raise ValueError("Confirm storage of this reviewed version")
        return self


def _identity(prompt):
    # Do not let punctuation, whitespace, JSON key order or another stock input
    # layout turn an evaluation input into a new training example.
    prompt = prompt.strip()
    fields = cpu_trial._numbers(prompt)
    if fields and all(k.strip() for k in fields):
        return normalize(encode(fields).decode())
    if prompt.startswith(("{", "[")):
        try:
            return normalize(encode(strict_json(prompt)).decode())
        except (ValueError, RecursionError):
            pass
    return " ".join(re.findall(r"\w+", prompt.casefold())) or normalize(prompt)


def _references(prompt):
    return {m[1].lstrip("0") or "0" for m in REFERENCE.finditer(prompt)}


def _rows(data):
    return [strict_json(line) for line in data.decode().splitlines()]


def _checked_files(store, parent):
    folder = store._folder("datasets", parent["id"])
    files = {}
    for filename, expected in parent["files"].items():
        content = (folder / filename).read_bytes()
        if sha(content) != expected:
            raise Conflict("The dataset changed. Reopen it before adding examples.")
        files[filename] = content
    return files


def prepare(store, parent, spec: Revision):
    """Build a new version in memory without changing the split, policies or original files."""
    count = len(spec.rows)
    if (
        parent["evidence_kind"] != spec.evidence_kind
        or sum(parent["counts"].values()) + count > 1000
    ):
        raise Conflict("Use the same data source and keep the dataset within 1,000 rows.")
    files = _checked_files(store, parent)
    lineage = _rows(files["lineage.jsonl"])
    train = _rows(files["train.sft.jsonl"])
    labels = {item["completion"] for item in train}
    groups = {row["group"] for row in lineage}
    prompts = [item["prompt"] for item in train]
    # Inspect held-out inputs solely to reject overlap. No evaluation answers
    # are used as examples, labels, selection criteria or reviewer suggestions.
    for split in ("dev", "test"):
        prompts.extend(r["input"] for r in _rows(files[f"{split}.eval.jsonl"]))
    seen = {_identity(prompt) for prompt in prompts}
    refs = {ref for prompt in prompts for ref in _references(prompt)}
    additions = []

    def check(row):
        key = _identity(row.prompt)
        references = _references(row.prompt)
        group = row.group or sha(encode(["synthetic-review", key]))
        if key in seen or references & refs or group in groups:
            raise Conflict("Use new independent examples. An input, group or reference overlaps.")
        if spec.mode == "labels" and row.answer not in labels:
            raise Conflict("Choose a label from the existing training examples.")
        if spec.mode == "records" and not cpu_trial.training_record(row.prompt, row.answer):
            raise Conflict("Check the record fields and the expected calculation.")
        seen.add(key)
        refs.update(references)
        groups.add(group)
        return group

    for row in spec.rows:
        group = check(row)
        digest = sha(encode([row.prompt, row.answer, group]))
        train.append({"prompt": row.prompt, "completion": row.answer})
        additions.append(
            {
                "id": "case-" + sha(encode([parent["id"], digest]))[:40],
                "snapshot_id": parent["sources"][0]["id"],
                "external_id": "review-" + digest[:24],
                "split": "train",
                "group": group,
                "source_sha256": digest,
                "review_parent": parent["id"],
                "reviewer": spec.approved_by,
            }
        )
    if isinstance(spec, PreviewRevision):
        for row in spec.checks:
            check(row)
    files["train.sft.jsonl"] = jsonl(train)
    files["train.rl.jsonl"] = jsonl([{"prompt": item["prompt"]} for item in train])
    files["lineage.jsonl"] = jsonl(
        [r for r in lineage if r["split"] == "train"]
        + additions
        + [r for r in lineage if r["split"] != "train"]
    )
    prior = parent.get("training_review", {})
    number = prior.get("version", 1) + 1
    original_name = prior.get("original_name", parent["spec"]["name"])
    suffix = f"-v{number}"
    name = original_name[: 63 - len(suffix)].rstrip("-") + suffix
    metadata = {k: v for k, v in parent.items() if k not in {"id", "files"}}
    for k in ("counts", "group_counts"):
        metadata[k] = {**parent[k], "train": parent[k]["train"] + count}
    metadata["spec"] = {**parent["spec"], "name": name}
    metadata["split_method"] = "Original group split plus independent training-only reviews"
    metadata["training_review"] = {
        "source_dataset": parent["id"],
        "added": count,
        "version": number,
        "approved_by": spec.approved_by,
        "original_name": original_name,
    }
    return metadata, files


def evaluate(source, scratch, package, parent, spec: Revision, can_train):
    from .dataset_environment import from_dataset

    if spec.expected_dev_sha256 != package["files"]["dev.tasks.jsonl"]:
        raise Conflict("The development cases changed. Check the dataset again.")
    metadata, files = prepare(source.artifacts, parent, spec)
    revised = scratch.artifacts._write("datasets", metadata, files)
    saving = isinstance(spec, SaveRevision)
    if saving and revised["id"] != spec.preview_id:
        raise Conflict("These examples or approvals changed. Preview again before saving.")
    proposed = from_dataset(scratch, revised["id"])
    trial = cpu_trial.TrialRequest(
        expected_dev_sha256=spec.expected_dev_sha256,
        mode=spec.mode,
        approved=True,
        include_examples=spec.include_examples,
    )
    result = cpu_trial.run(
        scratch,
        proposed,
        trial,
        previous=package,
        additions=spec.rows,
        checks=spec.checks if isinstance(spec, PreviewRevision) else (),
    )
    validation = result.pop("validation", None)
    learned = result.pop("practice")
    current = source.artifacts.load("datasets", parent["id"])
    source.eligibility.require(current)
    if not can_train(current):
        raise Conflict("The training permissions changed. Check this dataset again.")
    if saving:
        saved = source.artifacts._write("datasets", metadata, files)
        if saved["id"] != revised["id"]:
            raise Conflict("The saved dataset differs from the preview")
    return {
        "preview_id": revised["id"],
        "source_dataset": parent["id"],
        "name": metadata["spec"]["name"],
        "version": metadata["training_review"]["version"],
        "added": len(spec.rows),
        "saved": saving,
        "practice_before": learned[0],
        "practice_after": learned[1],
        **({"validation": validation} if validation else {}),
        "comparison": result,
    }
