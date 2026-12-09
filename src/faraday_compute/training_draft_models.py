"""Learning choices can be saved before any infrastructure has been selected."""

from copy import deepcopy
from typing import Literal
from uuid import UUID, uuid4

from pydantic import Field, create_model

from .learning_models import Digest
from .models import ComputeBudget, Slug, StrictModel, TrainingMethod, TrainingSpec


class TrainingSource(StrictModel):
    kind: Literal["datasets", "environments"]
    id: Digest


class TrainingDraftSpec(StrictModel):
    name: Slug
    method: TrainingMethod = "sft"
    source: TrainingSource | None = None
    model_choice: str | None = Field(default=None, min_length=1, max_length=300, pattern=r"\S")
    max_steps: int = Field(default=100, ge=1, le=10000)


class TrainingDraftCreate(StrictModel):
    id: UUID = Field(default_factory=uuid4)
    spec: TrainingDraftSpec


class TrainingDraftUpdate(StrictModel):
    expected_digest: Digest
    spec: TrainingDraftSpec


# Reuse the job contract's types and defaults. Learning and source fields are
# supplied only by the saved draft; a caller cannot substitute a test file/hash.
BOUND_FIELDS = {"kind", "tenant", "name", "method", "dataset_path", "dataset_sha256", "max_steps"}
TrainingSetup = create_model(
    "TrainingSetup",
    __base__=StrictModel,
    **{
        name: (field.annotation, deepcopy(field))
        for name, field in TrainingSpec.model_fields.items()
        if name not in BOUND_FIELDS | {"compute_budget"}
    },
    compute_budget=(ComputeBudget, ...),
)


class TrainingDraftPlan(StrictModel):
    expected_digest: Digest
    setup: TrainingSetup
