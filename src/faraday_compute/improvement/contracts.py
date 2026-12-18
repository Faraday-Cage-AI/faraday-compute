"""Operator-owned profiles and the public, aggregate-only improvement contract."""

from typing import Literal
from uuid import UUID

from pydantic import Field, model_validator

from ..learning_models import Digest, Name
from ..models import Slug, StrictModel, TrainingMethod


class Knobs(StrictModel):
    learning_rate: float = Field(default=0.0002, ge=1e-7, le=0.01, allow_inf_nan=False)
    lora_rank: int = Field(default=8, ge=1, le=128, strict=True)
    kl_beta: float = Field(default=0.04, gt=0, le=1, allow_inf_nan=False)


class Profile(StrictModel):
    """Only read from operator configuration. Never use paths from clients."""

    tenant: Slug
    project: Name
    model_choice: str = Field(min_length=1, max_length=300)
    method: TrainingMethod
    base_model_path: str = Field(pattern=r"^/")
    base_model_sha256: Digest
    reward_model_path: str | None = Field(default=None, pattern=r"^/")
    reward_model_sha256: Digest | None = None
    feedback_origin: Literal["human", "synthetic"] | None = None
    feedback_ref: str | None = Field(default=None, min_length=1, max_length=1000)
    source_id: Digest | None = None
    start: Knobs = Field(default_factory=Knobs)
    max_rank: int = Field(default=16, ge=1, le=128)
    max_length: int = Field(default=1024, ge=32, le=32768)
    max_completion_length: int = Field(default=64, ge=2, le=4096)
    batch_size: int = Field(default=1, strict=True, ge=1, le=32)
    num_generations: int = Field(default=4, ge=2, le=16)
    step_limit: int = Field(default=100, ge=1, le=10000)
    trial_limit: int = Field(default=4, ge=2, le=12)
    timeout_seconds: int = Field(default=900, ge=10, le=86400)

    @model_validator(mode="after")
    def valid(self):
        if self.start.lora_rank > self.max_rank or self.max_completion_length >= self.max_length:
            raise ValueError("Invalid local rank or length limit")
        if self.method.startswith("grpo") and self.batch_size != 1:
            raise ValueError("Use one rollout group per optimizer step")
        if self.method in {"grpo", "reward"} and not self.source_id:
            raise ValueError("Bind reward provenance to an exact source")
        if self.method == "grpo":
            if not self.reward_model_path or not self.reward_model_sha256:
                raise ValueError("GRPO needs a verified reward model")
        elif self.reward_model_path or self.reward_model_sha256:
            raise ValueError("Only GRPO accepts a reward model")
        if self.method == "reward":
            if not self.feedback_origin or not (self.feedback_ref or "").strip():
                raise ValueError("Supply preference provenance")
        elif self.feedback_origin or self.feedback_ref:
            raise ValueError("Only reward training accepts feedback provenance")
        return self


class Request(StrictModel):
    draft_id: UUID
    draft_digest: Digest
    trials: int = Field(default=3, strict=True, ge=2, le=12)
    patience: int = Field(default=3, strict=True, ge=1, le=12)
    min_accuracy_pct: int = Field(default=0, strict=True, ge=0, le=100)
    max_p95_ms: int | None = Field(default=None, strict=True, ge=1, le=3600000)


class Plan(Request):
    run_id: Digest
    method: TrainingMethod
    source_id: Digest
    base_model_sha256: Digest
    reward_model_sha256: Digest | None
    profile_sha256: Digest
    evidence_kind: Literal["synthetic", "customer"]
    metric: Literal["exact_match", "json_match", "preference", "replay"]
    train_count: int
    search_count: int
    confirmation_count: int
    steps_per_trial: int
    timeout_seconds: int
    start: Knobs
    max_rank: int
    num_generations: int | None
    batch_size: int = Field(default=1, ge=1, le=32)


class Start(StrictModel):
    request: Request
    approved_run_id: Digest


class Score(StrictModel):
    correct: int = Field(ge=0)
    total: int = Field(gt=0)
    p50_ms: float = Field(ge=0, allow_inf_nan=False)
    p95_ms: float = Field(ge=0, allow_inf_nan=False)
    elapsed_ms: float = Field(ge=0, allow_inf_nan=False)


Decision = Literal[
    "baseline",
    "improved",
    "regression",
    "no_gain",
    "too_slow",
    "below_target",
    "no_reward_signal",
]


class Trial(StrictModel):
    number: int
    parent: int | None
    settings: Knobs | None
    score: Score | None
    decision: Decision
    regressions: int = 0
    training_seconds: float = Field(default=0, ge=0, allow_inf_nan=False)
    policy_updates: int | None = None
    contrast_intervals: int | None = None
    learning_kind: (
        Literal["rlhf", "synthetic_reward_rl", "workflow_supervision", "verifiable_reward_rl"]
        | None
    ) = None


class Confirmation(StrictModel):
    challenger: int
    baseline: Score
    candidate: Score
    regressions: int
    decision: Decision


class Run(StrictModel):
    plan: Plan
    state: Literal["running", "kept", "recommended", "failed", "timed_out"] = "running"
    phase: Literal["queued", "baseline", "training", "scoring", "confirmation", "finished"] = (
        "queued"
    )
    stop: (
        Literal[
            "trial_limit",
            "patience",
            "perfect",
            "exhausted",
            "below_target",
            "worker_error",
            "timeout",
            "source_changed",
            "model_error",
            "no_reward_signal",
        ]
        | None
    ) = None
    active_trial: int | None = None
    history: list[Trial] = Field(default_factory=list, max_length=13)
    confirmation: Confirmation | None = None
    recommended_trial: int | None = None
    artifact_sha256: Digest | None = None
