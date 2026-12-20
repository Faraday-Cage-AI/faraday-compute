"""Operator-owned profiles and improvement receipts without raw training content."""

from decimal import Decimal
from typing import Literal
from uuid import UUID

from pydantic import Field, model_validator

from ..learning_models import Digest, Name
from ..models import Slug, StrictModel, TrainingMethod


class Knobs(StrictModel):
    learning_rate: float = Field(default=0.0002, ge=1e-7, le=0.01, allow_inf_nan=False)
    lora_rank: int = Field(default=8, ge=1, le=128, strict=True)
    kl_beta: float = Field(default=0.04, gt=0, le=1, allow_inf_nan=False)


class Request(StrictModel):
    draft_id: UUID
    order_balance: Literal["v1"] | None = Field(default=None, exclude_if=lambda v: v is None)
    draft_digest: Digest
    trials: int = Field(default=3, strict=True, ge=2, le=12)
    patience: int = Field(default=3, strict=True, ge=1, le=12)
    min_accuracy_pct: int = Field(default=0, strict=True, ge=0, le=100)
    min_latency_reduction_pct: int | None = Field(
        default=None, strict=True, ge=1, le=99, exclude_if=lambda v: v is None
    )
    max_p95_ms: int | None = Field(default=None, strict=True, ge=1, le=3600000)


class AWSJob(StrictModel):
    region: str = Field(pattern=r"^[a-z]{2}-[a-z]+-\d+$")
    job_name: str = Field(pattern=r"^fc-auto-[0-9a-f]{20}$")
    instance_type: Literal["ml.g5.4xlarge", "ml.g6.2xlarge"] = "ml.g5.4xlarge"
    hold_cents: int = Field(ge=1, le=10000, strict=True)
    runtime_seconds: int = Field(ge=60, le=3600, strict=True)
    hourly_usd: Decimal | None = Field(
        default=None, gt=0, le=100, decimal_places=10, exclude_if=lambda value: value is None
    )


class AWSRoute(StrictModel):
    """The dispatcher is private and single-use. Never expose its ARN in a preview."""

    function_arn: str = Field(
        pattern=r"^arn:aws:lambda:[a-z0-9-]+:[0-9]{12}:function:fc-auto-[0-9a-f]{20}:1$"
    )
    job: AWSJob
    preset: Request

    @model_validator(mode="after")
    def bound(self):
        arn = self.function_arn.split(":")
        if arn[3] != self.job.region or arn[6] != self.job.job_name:
            raise ValueError("Inconsistent AWS job binding")
        return self


class RequiredCase(StrictModel):
    """Operator-reviewed regression case, kept out of public plans and receipts."""

    evidence_kind: Literal["synthetic", "customer"]
    input: str = Field(min_length=1, max_length=4096, pattern=r"\S")
    expected: str = Field(min_length=1, max_length=1024, pattern=r"\S")


class Profile(StrictModel):
    """Only read from operator configuration. Never use paths from clients."""

    aws: AWSRoute | None = None
    record_token_probability: bool = Field(default=False, strict=True, exclude_if=lambda v: not v)
    required_cases: list[RequiredCase] | None = Field(
        default=None, min_length=1, max_length=64, repr=False, exclude_if=lambda v: v is None
    )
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
        if self.record_token_probability and (self.aws or not self.method.endswith("_env")):
            raise ValueError("Token sampling requires a local replay profile")
        if self.required_cases and (self.method != "sft" or not self.source_id):
            raise ValueError("Bind required cases to a specific supervised dataset")
        if self.aws and any(c.evidence_kind != "synthetic" for c in self.required_cases or []):
            raise ValueError("Use only synthetic required cases on AWS")
        if self.aws and (
            self.method != "sft"
            or not self.source_id
            or self.base_model_path != "/opt/ml/input/data/model"
            or self.timeout_seconds + 60 > self.aws.job.runtime_seconds
            or self.aws.preset.trials > self.trial_limit
        ):
            raise ValueError("AWS requires a bounded, source-specific SFT preset")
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


class Plan(Request):
    required_count: int | None = Field(
        default=None, ge=1, le=64, strict=True, exclude_if=lambda v: v is None
    )
    order_grades: str | None = Field(
        default=None, pattern=r"^[A-Z]{1,26}$", exclude_if=lambda v: v is None
    )
    aws: AWSJob | None = None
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
    approved_hold_cents: int | None = Field(default=None, strict=True, gt=0)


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
    "required_miss",
]


class TokenPoint(StrictModel):
    """Lowest greedy probability within the first failed action. Token text stays private."""

    index: int = Field(strict=True, ge=1, le=4096)
    probability: float = Field(strict=True, ge=0, le=1, allow_inf_nan=False)


class LostCase(StrictModel):
    """Position in one development slice. Never include prompts, answers or tool data."""

    position: int = Field(strict=True, ge=1)
    reason: Literal[
        "lost_pass",
        "incorrect",
        "preference",
        "truncated",
        "invalid_action",
        "incomplete_tools",
        "extra_tool",
        "wrong_tool",
        "wrong_arguments",
        "step_limit",
    ]
    step: int | None = Field(default=None, strict=True, ge=1, exclude_if=lambda v: v is None)
    # Index of a tool in this task's recorded calls. Zero means an unlisted tool.
    selected_call: int | None = Field(
        default=None, strict=True, ge=0, le=8, exclude_if=lambda v: v is None
    )
    token: TokenPoint | None = Field(default=None, exclude_if=lambda v: v is None)

    @model_validator(mode="after")
    def replay_evidence(self):
        if self.selected_call is not None and (self.reason != "wrong_tool" or not self.step):
            raise ValueError("Tool selection requires a mismatched replay step")
        if self.token and not self.step:
            raise ValueError("Token evidence requires a replay step")
        return self


# Keep the largest receipt well within the 128 KiB dispatcher limit.
MAX_LOSSES = 32


class RegressionEvidence(StrictModel):
    decision: Decision
    regressions: int = Field(default=0, ge=0, strict=True)
    losses: list[LostCase] | None = Field(
        default=None, max_length=MAX_LOSSES, exclude_if=lambda v: v is None
    )

    @model_validator(mode="after")
    def valid_losses(self):
        if self.losses is not None:
            positions = [c.position for c in self.losses]
            if (
                self.decision != "regression"
                or not positions
                or len(positions) != min(self.regressions, MAX_LOSSES)
                or positions != sorted(set(positions))
            ):
                raise ValueError("Invalid regression samples")
        return self


class Trial(RegressionEvidence):
    number: int
    parent: int | None
    settings: Knobs | None
    score: Score | None
    training_seconds: float = Field(default=0, ge=0, allow_inf_nan=False)
    policy_updates: int | None = None
    contrast_intervals: int | None = None
    learning_kind: (
        Literal["rlhf", "synthetic_reward_rl", "workflow_supervision", "verifiable_reward_rl"]
        | None
    ) = None


class Confirmation(RegressionEvidence):
    required: Score | None = Field(default=None, exclude_if=lambda v: v is None)
    challenger: int
    baseline: Score
    candidate: Score
    regressions: int = Field(ge=0, strict=True)


class Run(StrictModel):
    billable_seconds: int | None = Field(default=None, ge=0, strict=True)
    plan: Plan
    state: Literal["running", "kept", "recommended", "failed", "timed_out"] = "running"
    phase: Literal[
        "queued",
        "checking",
        "baseline",
        "training",
        "scoring",
        "confirmation",
        "finished",
        "starting",
        "pending",
        "downloading",
        "uploading",
        "stopping",
        "restarting",
    ] = "queued"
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

    @model_validator(mode="after")
    def required_evidence(self):
        for row in [*self.history, self.confirmation]:
            if row is None or not row.losses:
                continue
            score = row.score if isinstance(row, Trial) else row.candidate
            count = (
                self.plan.search_count if isinstance(row, Trial) else self.plan.confirmation_count
            )
            if (
                self.plan.evidence_kind != "synthetic"
                or score is None
                or score.total != count
                or row.regressions > count - score.correct
                or row.losses[-1].position > count
                or (
                    self.plan.metric != "replay"
                    and any(c.selected_call is not None or c.token for c in row.losses)
                )
            ):
                raise ValueError("Invalid development evidence")
        count = self.plan.required_count
        evidence = self.confirmation
        observed = evidence.required if evidence else None
        if evidence and (observed.total if observed else None) != count:
            raise ValueError("Required checks do not match the plan")
        if observed and observed.correct > observed.total:
            raise ValueError("Invalid required score")
        passed = observed and observed.correct == count
        if evidence and evidence.decision == "required_miss" and (not observed or passed):
            raise ValueError("Missing evidence of a required miss")
        if (
            count
            and not passed
            and (
                self.state == "recommended"
                or self.recommended_trial is not None
                or self.artifact_sha256 is not None
                or (evidence and evidence.decision == "improved")
            )
        ):
            raise ValueError("Cannot recommend without passing every required case")
        return self


class OrderCoverage(StrictModel):
    """Aggregate warnings, separate from the immutable plan and worker receipts."""

    single_example_grades: str = Field(pattern=r"^[A-Z]{0,26}$")
    missing_confirmation_grades: str = Field(pattern=r"^[A-Z]{0,26}$")

    def check(self, plan: Plan):
        if not plan.order_balance or not plan.order_grades:
            raise ValueError("Order coverage requires a reviewed order plan")
        for letters in (self.single_example_grades, self.missing_confirmation_grades):
            if letters != "".join(sorted(set(letters))) or not set(letters) <= set(
                plan.order_grades
            ):
                raise ValueError("Check the order coverage grades")


class ReviewPlan(Plan):
    order_coverage: OrderCoverage | None = Field(default=None, exclude_if=lambda v: v is None)

    @model_validator(mode="after")
    def coverage_matches(self):
        if self.order_coverage is not None:
            self.order_coverage.check(self)
        return self


class CaseReference(StrictModel):
    stage: Literal["search", "confirmation"]
    position: int = Field(strict=True, ge=1)
    case_id: str = Field(pattern=r"^(case-[a-f0-9]{40}|[a-f0-9]{64})$")


class RunStatus(Run):
    """A live response can flag stale progress without changing the durable run."""

    order_coverage: OrderCoverage | None = Field(default=None, exclude_if=lambda v: v is None)
    case_refs: list[CaseReference] | None = Field(
        default=None, max_length=14 * MAX_LOSSES, exclude_if=lambda v: v is None
    )
    status_issue: Literal["aws_access_required", "aws_unconfirmed"] | None = Field(
        default=None, exclude_if=lambda v: v is None
    )

    @model_validator(mode="after")
    def live_status(self):
        if self.case_refs is not None:
            keys = {(ref.stage, ref.position) for ref in self.case_refs}
            allowed = {
                ("search" if isinstance(row, Trial) else "confirmation", item.position)
                for row in [*self.history, self.confirmation]
                if row
                for item in row.losses or []
            }
            if (
                self.state not in {"kept", "recommended"}
                or len(keys) != len(self.case_refs)
                or keys != allowed
            ):
                raise ValueError("Mismatched case references")
        if self.order_coverage is not None:
            self.order_coverage.check(self.plan)
        if self.status_issue and (not self.plan.aws or self.state != "running"):
            raise ValueError("Only a pending AWS result can have a status issue")
        return self
