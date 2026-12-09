"""Save learning choices now; connect an explicit compute setup later."""

import sqlite3
from pathlib import Path
from typing import Annotated
from uuid import UUID, uuid4

import typer
import yaml

from .cli_support import handled, output
from .config import Settings
from .training_draft_models import TrainingDraftCreate, TrainingDraftPlan, TrainingDraftUpdate
from .training_drafts import TrainingDrafts

train = typer.Typer(help="Save learning drafts, then prepare unapproved training job plans.")


def read(file):
    if file.stat().st_size > 65_536:
        raise ValueError("Use a draft or compute setup of at most 64 KiB")
    return yaml.safe_load(file.read_text())


def call(method, *args):
    try:
        return getattr(TrainingDrafts(Settings.from_env()), method)(*args)
    except sqlite3.Error:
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
