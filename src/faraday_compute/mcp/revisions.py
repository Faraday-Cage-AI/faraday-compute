"""A private, target-bound preview for training examples. Return only scores and IDs."""

from typing import Literal
from uuid import UUID

from pydantic import Field, StrictBool

from .. import cpu_revisions, cpu_trial
from ..learning_models import Contract, Digest, Name
from .operator import Problem


class Preview(cpu_revisions.PreviewRevision):
    dataset_id: Digest
    include_examples: Literal[False] = False


class Approval(Contract):
    review_id: UUID
    preview_id: Digest
    approve_storage: StrictBool


class Validation(Contract):
    count: int = Field(strict=True, ge=1, le=64)
    before: int = Field(strict=True, ge=0)
    after: int = Field(strict=True, ge=0)
    fixed: int = Field(strict=True, ge=0)
    regressed: int = Field(strict=True, ge=0)

    def valid(self, n):
        return (
            self.count == n
            and self.regressed <= self.before
            and self.before + self.fixed <= n
            and self.before + self.fixed - self.regressed == self.after
        )


class Summary(Contract):
    validation: Validation | None = None
    preview_id: Digest
    source_dataset: Digest
    name: Name
    version: int = Field(strict=True, ge=2, le=1000)
    added: int = Field(strict=True, ge=1, le=64)
    practice_before: int = Field(strict=True, ge=0)
    practice_after: int = Field(strict=True, ge=0)
    saved: StrictBool
    comparison: cpu_trial.Result


async def _call(op, args, approved_id=None):
    route = f"data/datasets/{args.dataset_id}/cpu-revisions"
    skip = {"dataset_id", "include_examples"}
    if approved_id:
        skip.update({"checks", "approved_for_evaluation"})
    payload = args.model_dump(exclude=skip)
    if approved_id:
        payload.update(preview_id=approved_id, approve_storage=True)
    else:
        route += "/preview"
    result = await op.request(route, payload)
    dataset = result.pop("dataset", None)
    summary = Summary.model_validate(result)
    scores = summary.comparison
    if (
        (summary.validation is not None and not summary.validation.valid(len(args.checks)))
        or (summary.validation is None and args.checks)
        or summary.source_dataset != args.dataset_id
        or scores.previous_dataset != args.dataset_id
        or scores.dataset_id != summary.preview_id
        or scores.dev_sha256 != args.expected_dev_sha256
        or scores.evidence_kind != args.evidence_kind
        or scores.mode != args.mode
        or summary.added != len(args.rows)
        or max(summary.practice_before, summary.practice_after) > summary.added
        or summary.saved != bool(approved_id)
        or (
            approved_id
            and (
                summary.preview_id != approved_id
                or not isinstance(dataset, dict)
                or dataset.get("id") != approved_id
            )
        )
    ):
        raise Problem("Check the version and development split in Studio.")
    return summary.model_dump(mode="json")


async def preview_cpu_revision(op, args):
    """After review, compare independent training examples on the same development cases.
    Use check_dataset, the same evidence_kind and a SHA-256 group alias per company row.
    Optional checks need approved_for_evaluation. These are transient and scored separately.
    No model provider or final test. Show the preview ID before saving.
    """
    result = await _call(op, args)
    train_only = args.model_copy(update={"checks": [], "approved_for_evaluation": False})
    result["review_id"] = op.remember("cpu_revision", (train_only, result["preview_id"]))
    return result


async def save_cpu_revision(op, args):
    """Only after separate storage approval, save the exact preview to a new dataset.
    Keep the original dataset and both evaluation splits. No deployment or GPU reservation.
    """
    preview, digest = op.review("cpu_revision", args.review_id)
    if not args.approve_storage or digest != args.preview_id:
        raise Problem("Approve this exact version before saving.")
    op.pending.pop(args.review_id)
    return await _call(op, preview, digest)
