"""Review retained LoRA steps independently from model downloads and compute admission."""

from datetime import datetime
from typing import Literal

from pydantic import Field

from .managed_workflow import budget_version
from .models import StrictModel
from .recovery_archive import RecoveryArchive, SavedStep
from .source_data import encode, sha
from .store import Conflict, now
from .training_artifact import DIGEST, TrainingBinding


class StepChoice(StrictModel):
    step: int = Field(strict=True, ge=1, lt=10000)
    review_sha256: str = Field(pattern=DIGEST)


class StepRecord(StepChoice):
    saved_at: datetime
    bytes: int = Field(strict=True, gt=0)


class StepStorage(StrictModel):
    """Logical checkpoint bytes recorded at publish time, across the run's entire history."""

    count: int = Field(strict=True, ge=0, lt=10000)
    bytes: int = Field(strict=True, ge=0, lt=2**53)


class StepPage(StrictModel):
    run_id: str = Field(pattern="^[0-9a-f]{32}$")
    max_steps: int = Field(strict=True, ge=1, le=10000)
    items: list[StepRecord] = Field(max_length=25)
    next_before: int | None
    storage: StepStorage | None = None


class CheckedStep(StepRecord):
    run_id: str = Field(pattern="^[0-9a-f]{32}$")
    remaining_steps: int = Field(strict=True, gt=0)
    verified_at: datetime
    compute_reserved: Literal[False] = False


def operator_archive(settings, binding: TrainingBinding) -> RecoveryArchive:
    """Shared convention for the trusted worker and operator. Never use an upload root."""
    if settings.tenant != binding.tenant:
        raise Conflict("This checkpoint belongs to a different workspace")
    workspace = settings.data_dir / settings.tenant
    return RecoveryArchive(workspace / "training-state", workspace / "training-receipts", binding)


def _binding(run):
    if "serving_from" in run or run["request"]["recipe"]["method"] != "sft":
        raise ValueError()
    binding = TrainingBinding.model_validate(run["result"]["training_input"]["binding"])
    if (
        binding.run_id != run["id"]
        or binding.tenant != run["tenant"]
        or binding.dataset_sha256 != run["source"]["sha256"]
        or binding.base_model_sha256 != run["model"]["sha256"]
        or binding.max_steps != run["request"]["recipe"]["max_steps"]
        or binding.method != "sft"
    ):
        raise ValueError()
    return binding


def has_receipts(runs, run, db):
    """A hint for a single run detail. No directory scans or file verification on polls."""
    if not run["result"].get("training_input") or "serving_from" in run:
        return False
    try:
        archive = operator_archive(runs.settings, _binding(run))
        if not (archive.roots[1] / archive.namespace).is_dir():
            return False
        _check_access(runs, run, db)
        return True
    except (KeyError, ValueError, TypeError, OSError):
        return False


def _check_access(runs, run, db):
    runs.profile_matches(run, db)
    runs.artifact_access(run, db=db)
    runs.require_source_policy(run["source"], "sft")
    budget = runs.inference.budgets.summary(db, runs.profile.inference_budget)
    workflow = run["workflow"]
    request = run["request"]
    # Check the recorded rates, never the operator's current prices. Older
    # receipts had rates but no price binding. Accept those for step access
    # only, with the same live budget digest, limits and deadlines.
    terms = (
        budget,
        workflow["limits_usd"],
        request["training_timeout_seconds"],
        request["serving_seconds"],
    )
    expected = {budget_version(*terms)}
    if rates := run.get("gpu_rates"):
        expected.add(budget_version(*terms, gpu_rates=rates))
    if (
        not budget["enabled"]
        or budget["config"]["project"] != runs.profile.project
        or workflow["stages"]["budget"] not in expected
    ):
        raise ValueError()


def _access(runs, identifier):
    with runs.store.connection() as db:
        db.execute("BEGIN")
        run = runs.journal.get(identifier, db)
        binding = _binding(run)
        _check_access(runs, run, db)
    return run, binding, operator_archive(runs.settings, binding)


def _record(run, receipt: SavedStep):
    version = sha(
        encode(
            {
                "profile": run["profile_digest"],
                "request": run["request"],
                "source": run["source"],
                "workflow": run["workflow"]["version_sha256"],
                "save": receipt.model_dump(mode="json"),
            }
        )
    )
    return StepRecord(
        step=receipt.step, review_sha256=version, bytes=receipt.bytes, saved_at=receipt.saved_at
    )


def list_steps(runs, identifier, before=None, *, include_storage=False):
    try:
        run, binding, archive = _access(runs, identifier)
        if include_storage:
            # A single directory listing supplies both the page and the total.
            # Read only trusted receipt metadata, never the training state.
            all_rows = archive.steps()
            rows = [r for r in all_rows if before is None or r.step < before]
        else:
            rows = archive.receipts(before=before, limit=26)
        page = StepPage(
            run_id=identifier,
            max_steps=binding.max_steps,
            items=[_record(run, r) for r in rows[:25]],
            next_before=rows[24].step if len(rows) > 25 else None,
        )
        if include_storage:
            page.storage = StepStorage(count=len(all_rows), bytes=sum(r.bytes for r in all_rows))
        # The scan may outlive source approval. Recheck without holding a
        # database lock across filesystem reads, even for an empty page.
        current, after, _ = _access(runs, identifier)
        if after != binding or any(
            current[k] != run[k] for k in ("profile_digest", "request", "source", "workflow")
        ):
            raise ValueError()
        return page
    except (KeyError, ValueError, TypeError, OSError):
        raise Conflict("Check the run, source permissions and private training receipts") from None


def verified_checkpoint(runs, identifier, choice: StepChoice):
    """Verify the retained bytes without authorizing compute or loading optimizer state."""
    try:
        run, binding, archive = _access(runs, identifier)
        receipt = archive.receipt(choice.step)
        row = _record(run, receipt)
        if row.review_sha256 != choice.review_sha256:
            raise ValueError()
        # No database lock while hashing a potentially large optimizer.
        point = archive.select(choice.step)
        after, _, current = _access(runs, identifier)
        if point.sha256 != receipt.sha256 or row != _record(after, current.receipt(choice.step)):
            raise ValueError()
        return CheckedStep(
            **row.model_dump(),
            run_id=identifier,
            verified_at=now(),
            remaining_steps=binding.max_steps - choice.step,
        ), point
    except (KeyError, ValueError, TypeError, OSError):
        raise Conflict(
            "Cannot verify this training step. Refresh the saved steps and check access."
        ) from None
