"""Persist a projected set of reviewed examples, never the original spreadsheet."""

import re
import tempfile
from pathlib import Path
from typing import Annotated, Literal

from pydantic import Field, StrictBool, model_validator

from .connectors import strict_json
from .customer_compute import verify_data_target
from .learning_models import Actor, Contract, Digest, Name
from .source_data import SourceStore, encode, jsonl, normalize
from .source_models import DatasetSpec, SourcePolicy, SourceSpec
from .store import Conflict
from .trace_redaction import MARKER, redact

MAX_UPLOAD = 2 * 1024 * 1024
CONTACT = re.compile(r"@[^\s@]{1,128}\.[a-zA-Z]{2,}|\+\d[\d ().-]{8,}\d")
CONTROL = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f\x85\u2028\u2029]")


class Example(Contract):
    row: Annotated[int, Field(strict=True, ge=1, le=10000)]
    group: Digest
    # Reviewer declaration only. This stays in the source, outside the model inputs.
    model_assisted: StrictBool = Field(default=False, exclude_if=lambda value: not value)
    prompt: Annotated[str, Field(min_length=1, max_length=4000)]
    answer: Annotated[str, Field(min_length=1, max_length=1000)]
    rejected: Annotated[str, Field(min_length=1, max_length=1000)] | None = None


class ReviewedUpload(Contract):
    name: Name
    project: Name
    evidence_kind: Literal["customer", "synthetic"]
    approved_by: Actor
    rights_ref: Annotated[str, Field(min_length=1, max_length=300)]
    principals: list[Actor] = Field(min_length=1, max_length=100)
    approved_for_training_and_evaluation: StrictBool
    rows: list[Example] = Field(min_length=3, max_length=1000)
    test_only_group: Digest | None = Field(
        default=None,
        exclude_if=lambda value: value is None,
        description="Require this synthetic group to be present in the final test.",
    )

    @model_validator(mode="after")
    def require_review(self):
        if not self.approved_for_training_and_evaluation:
            raise ValueError("Explicit review is required")
        if len({item.rejected is not None for item in self.rows}) != 1:
            raise ValueError("Provide one rejected answer for every preference")
        if self.test_only_group is not None and (
            self.evidence_kind != "synthetic"
            or not any(row.group == self.test_only_group for row in self.rows)
            or SourceStore._split(self.test_only_group, partition(self)) != "test"
        ):
            raise ValueError("The reserved synthetic group must stay in the final test")
        return self


def check_examples(body):
    if any(redact(v)[1] for v in (body.approved_by, body.rights_ref, *body.principals)):
        raise ValueError("Remove credentials from the approval fields")
    prompts, numbers = set(), set()
    for item in body.rows:
        if item.row in numbers or normalize(item.prompt) in prompts:
            raise ValueError("Resolve duplicate rows or conflicting answers before saving")
        numbers.add(item.row)
        prompts.add(normalize(item.prompt))
        if item.rejected is not None and same_answer(item.answer, item.rejected):
            raise ValueError(f"Review row {item.row} for identical answers")
        for text in (item.prompt, item.answer, item.rejected or ""):
            if CONTROL.search(text) or CONTACT.search(text) or MARKER in text or redact(text)[1]:
                raise ValueError(f"Review row {item.row} for private or unsupported content")


def same_answer(answer, rejected):
    return normalize(answer) == normalize(rejected) or (
        structured(answer)
        and structured(rejected)
        and encode(strict_json(answer)) == encode(strict_json(rejected))
    )


def structured(text):
    if not text.startswith(("{", "[")):
        return False
    try:
        return isinstance(strict_json(text), (dict, list))
    except (ValueError, RecursionError):
        return False


def partition(body):
    return partition_rows(body.name, body.rows)


def partition_rows(name: str, rows: list[Example]):
    """Choose the first nonempty group split using only group IDs, never labels or scores."""
    spec = DatasetSpec(
        name=name,
        snapshot_ids=["0" * 64],
        input_field="prompt",
        target_field="answer",
        rejected_field="rejected" if rows[0].rejected is not None else None,
        metric="json_match" if all(structured(r.answer) for r in rows) else "exact_match",
        group_field="group",
    )
    return SourceStore.choose_split(spec, {item.group for item in rows})


def require_company_text(store, identifier, method, *, answers_only=False):
    """Check the reviewed upload boundary even for direct runs and saved models."""
    data = store.metadata("datasets", identifier)
    if method == "sft" and (variant := data.get("training_variants")):
        # Approved training-only variants inherit their original upload's consent.
        parent = store.metadata("datasets", variant["source_dataset"])
        if parent["sources"] != data["sources"]:
            raise Conflict("The reviewed source changed")
        data = parent
    if (
        data.get("reviewed_upload") is not True
        or data["evidence_kind"] != "customer"
        or data.get("trace_source")
        or len(data["sources"]) != 1
        or (answers_only and "train.dpo.jsonl" in data["files"])
        or (method != "sft" and "train.dpo.jsonl" not in data["files"])
    ):
        raise Conflict("Use a reviewed company text upload with the required examples")


def save_reviewed(body: ReviewedUpload, settings, profile, store):
    if not profile or body.project != profile.project or settings.tenant != profile.tenant:
        raise Conflict("Connect the matching compute project before saving this upload")
    aws = profile.compute.aws
    if body.evidence_kind == "customer" and not profile.compute.customer_uploads_enabled(settings):
        if profile.compute.backend == "kubernetes":
            raise Conflict("Company uploads are disabled on this Kubernetes target")
        raise Conflict("Company uploads are disabled for this synthetic workspace")
    paired = body.rows[0].rejected is not None
    if (
        paired
        and body.evidence_kind == "customer"
        and (profile.reviewed_sft_only or (aws and aws.customer_sft_only))
    ):
        raise Conflict("This workspace accepts company examples for supervised training only")
    methods = {"dpo", "reward"} if paired else {"sft"}
    if not any(methods.intersection(m.methods) and m.kind == "causal-lm" for m in profile.models):
        raise Conflict("No compatible training method is configured for these examples")
    if body.evidence_kind == "customer":
        verify_data_target(settings, profile)
    return build_reviewed(body, settings, store)


def build_reviewed(body: ReviewedUpload, settings, store):
    """Build in an authorized workspace or temporary practice directory."""
    check_examples(body)
    spec = partition(body)
    assisted = any(item.model_assisted for item in body.rows)
    paired = body.rows[0].rejected is not None
    policy = SourcePolicy(
        tenant=settings.tenant,
        project=body.project,
        principals=body.principals,
        approved_by=body.approved_by,
        rights_ref=body.rights_ref,
        allowed_uses=["training", "evaluation"],
    )
    with tempfile.TemporaryDirectory(prefix="faraday-reviewed-") as folder:
        path = Path(folder) / "projected.jsonl"
        path.write_bytes(
            jsonl(
                [
                    {
                        "id": f"row-{r.row:05d}",
                        "group": r.group,
                        "prompt": r.prompt,
                        "answer": r.answer,
                        **({"rejected": r.rejected} if paired else {}),
                        **({"model_assisted": r.model_assisted} if assisted else {}),
                    }
                    for r in body.rows
                ]
            )
        )
        snapshot = store.snapshot(
            SourceSpec(
                name=body.name,
                kind="erp_jsonl",
                path=str(path),
                policy=policy,
                evidence_kind=body.evidence_kind,
                include_fields=["group", "prompt", "answer"]
                + (["rejected"] if paired else [])
                + (["model_assisted"] if assisted else []),
                max_file_bytes=MAX_UPLOAD,
            )
        )
    spec.snapshot_ids = [snapshot["id"]]
    return snapshot, store.build(spec, reviewed_upload=True)
