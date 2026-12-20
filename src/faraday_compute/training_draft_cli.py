"""Save learning choices now; connect an explicit compute setup later."""

from pathlib import Path
from typing import Annotated
from uuid import UUID, uuid4

import typer
import yaml

from .cli_support import handled, output
from .config import Settings
from .db import DatabaseError
from .model_snapshot import inspect_model
from .service import Service
from .training_draft_models import TrainingDraftCreate, TrainingDraftPlan, TrainingDraftUpdate
from .training_drafts import TrainingDrafts
from .training_inputs import TrainingInputs, stage_inputs
from .training_records import TrainingRecord, TrainingRecords

train = typer.Typer(help="Save learning drafts, then prepare unapproved training job plans.")


@train.command("import-record")
@handled
def import_record(file: Path):
    """Record completed cloud training; does not deploy, retrain or approve a release."""
    output(TrainingRecords(Settings.from_env()).create(TrainingRecord.model_validate(read(file))))


@train.command("records")
@handled
def records():
    """List recorded cloud runs separately from controller-managed training."""
    output(TrainingRecords(Settings.from_env()).list())


def read(file):
    if file.stat().st_size > 65_536:
        raise ValueError("Use a draft or compute setup of at most 64 KiB")
    return yaml.safe_load(file.read_text())


def call(method, *args):
    try:
        return getattr(TrainingDrafts(Settings.from_env()), method)(*args)
    except DatabaseError:
        raise ValueError(
            "Could not confirm the operation; reopen the saved draft before retrying"
        ) from None


@train.command("draft")
@handled
def create(file: Path, request_id: Annotated[UUID | None, typer.Option("--request-id")] = None):
    """Save YAML/JSON learning choices; no image, volume, budget or cluster needed."""
    output(call("create", TrainingDraftCreate(id=request_id or uuid4(), spec=read(file))))


@train.command("list")
@handled
def listing():
    """List saved drafts and their next steps."""
    output(call("list"))


@train.command("show")
@handled
def show(identifier: UUID):
    """Resume a draft, including its revision and exact source binding."""
    output(call("get", identifier))


@train.command("update")
@handled
def update(identifier: UUID, file: Path, expected_digest: str = typer.Option(...)):
    """Save a new revision without overwriting a newer edit or an existing job plan."""
    output(
        call(
            "update",
            identifier,
            TrainingDraftUpdate(expected_digest=expected_digest, spec=read(file)),
        )
    )


@train.command("plan")
@handled
def plan(identifier: UUID, file: Path, expected_digest: str = typer.Option(...)):
    """Attach budgeted compute settings and save one unapproved job plan per revision."""
    output(
        call(
            "plan", identifier, TrainingDraftPlan(expected_digest=expected_digest, setup=read(file))
        )
    )


@train.command("events")
@handled
def events(identifier: UUID):
    """Read revision history and job-plan handoffs."""
    output(call("events", identifier))


@train.command("inspect-model")
@handled
def model_snapshot(directory: Path):
    """Hash a complete local safetensors model; no download or model execution."""
    snapshot = inspect_model(directory)
    output(
        {
            "base_model_sha256": snapshot["sha256"],
            "files": snapshot["file_count"],
            "bytes": snapshot["bytes"],
            "verification": "Local files only; review publisher, license and model compatibility.",
        }
    )


@train.command("inputs")
@handled
def inputs(plan_id: str, destination: Path):
    """Export the reviewed training partition and job plan as a private ZIP package."""
    service = Service(Settings.from_env())
    package = TrainingInputs(service).package(plan_id)
    with destination.open("xb") as handle:
        destination.chmod(0o600)
        handle.write(package)
    output(
        {
            "path": str(destination),
            "plan_digest": service.get(plan_id)["digest"],
            "cluster_changed": False,
        }
    )


@train.command("stage")
@handled
def stage(
    package: Path,
    expected_plan_digest: Annotated[str, typer.Option()],
    model_volume: Annotated[Path, typer.Option()],
    data_volume: Annotated[Path, typer.Option()],
    model_source: Annotated[Path, typer.Option()],
    model_digest: str | None = None,
    reward_volume: Path | None = None,
    reward_source: Path | None = None,
):
    """Copy and verify inputs on mounted volumes without overwriting files or starting jobs."""
    output(
        stage_inputs(
            package,
            expected_plan_digest,
            model_volume,
            data_volume,
            model_source=model_source,
            model_digest=model_digest,
            reward_volume=reward_volume,
            reward_source=reward_source,
        )
    )


@train.command("verify-inputs")
@handled
def verify_inputs(
    package: Path,
    expected_plan_digest: Annotated[str, typer.Option()],
    model_volume: Annotated[Path, typer.Option()],
    data_volume: Annotated[Path, typer.Option()],
    model_digest: str | None = None,
    reward_volume: Path | None = None,
):
    """Recheck staged files against the reviewed package without writing anything."""
    output(
        stage_inputs(
            package,
            expected_plan_digest,
            model_volume,
            data_volume,
            model_digest=model_digest,
            reward_volume=reward_volume,
            verify_only=True,
        )
    )
