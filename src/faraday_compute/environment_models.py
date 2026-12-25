"""Reviewed workflow traces, not arbitrary executable tools or live-system credentials."""

from typing import Annotated, Literal
from uuid import UUID

from pydantic import (
    AfterValidator,
    Field,
    JsonValue,
    StrictBool,
    field_validator,
    model_serializer,
    model_validator,
)

from .learning_models import Contract, Digest, Name
from .source_models import SourcePolicy

Text = Annotated[str, Field(min_length=1, max_length=16000)]
ToolName = Annotated[str, Field(pattern=r"^[a-zA-Z][a-zA-Z0-9_.-]{0,99}$")]


class RecordedCall(Contract):
    name: ToolName
    description: Annotated[str, Field(min_length=1, max_length=500)]
    arguments: dict[str, JsonValue]
    result: JsonValue


class WorkflowTask(Contract):
    id: Annotated[str, Field(min_length=1, max_length=200)]
    group: Annotated[str, Field(min_length=1, max_length=200)]
    input: Text
    expected: Text
    metric: Literal["exact_match", "json_match"] = "exact_match"
    calls: list[RecordedCall] = Field(default_factory=list, max_length=8)
    review_ref: Annotated[str, Field(min_length=1, max_length=1000)]
    approved: Literal[True]

    @field_validator("approved", mode="before")
    @classmethod
    def explicit_review(cls, value):
        if value is not True:
            raise ValueError("Every task needs an explicit reviewed approval")
        return value


class EnvironmentSpec(Contract):
    name: Name
    evidence_kind: Literal["synthetic", "customer"]
    policy: SourcePolicy
    source_ref: Annotated[str, Field(min_length=1, max_length=1000)]
    format: Literal["tasks", "chat_traces"] = "tasks"
    train_fraction: float = Field(default=0.6, gt=0, lt=1, allow_inf_nan=False)
    dev_fraction: float = Field(default=0.2, gt=0, lt=1, allow_inf_nan=False)
    split_seed: Annotated[str, Field(min_length=1, max_length=100)] = "faraday-workflow-v1"

    @model_validator(mode="after")
    def permitted_split(self):
        if self.train_fraction + self.dev_fraction >= 1:
            raise ValueError("Reserve a nonempty test fraction")
        if not {"training", "evaluation"} <= set(self.policy.allowed_uses):
            raise ValueError("Environment data must permit training and evaluation")
        return self


class EnvironmentImport(EnvironmentSpec):
    content: Annotated[str, Field(min_length=1, max_length=1048576)]
    trace_export_id: UUID | None = None


class DatasetEnvironment(Contract):
    dataset: Digest
    approve_retained_copy: StrictBool

    @model_validator(mode="after")
    def consent(self):
        if not self.approve_retained_copy:
            raise ValueError("Approve a separately retained evaluation package")
        return self


CaseLimit = Annotated[int, Field(ge=1, le=256)] | Literal["all"]


class EnvironmentBenchmark(Contract):
    models: list[Name] = Field(min_length=1, max_length=4)
    prompt_search: StrictBool = False
    blind_review: StrictBool = Field(
        default=False,
        description="Require output capture for a blind comparison of two models on a dataset.",
    )
    split: Literal["dev", "test"] = "dev"
    protocol: Literal["native_tools", "json_actions", "direct_answer"] = "native_tools"
    max_cases: CaseLimit = Field(
        default=3,
        description="Tasks per endpoint, or all for the entire selected split. "
        "The total request allowance still applies.",
    )
    max_requests: int = Field(default=24, ge=1, le=256)
    repetitions: int = Field(default=1, ge=1, le=10)
    concurrency: int = Field(default=1, ge=1, le=4)
    warmup_cases: int = Field(default=0, ge=0, le=5)
    seed: int = Field(default=0, ge=0, le=2**32 - 1)
    deadline_seconds: int = Field(default=600, ge=1, le=600)
    requests_per_minute: dict[Name, Annotated[int, Field(strict=True, ge=1, le=60000)]] = Field(
        default_factory=dict,
        max_length=4,
        description="Optional per-endpoint pacing within this comparison. "
        "Counts every tool step. Waiting counts toward latency and the run deadline.",
    )
    task_deadline_ms: int | None = Field(
        default=None,
        ge=1,
        le=600_000,
        strict=True,
        description="Per-task scoring target for cost comparisons. Does not cancel calls.",
    )
    evaluation_policy_id: UUID | None = None
    personal_providers: list[Literal["openai", "anthropic"]] = Field(
        default_factory=list, max_length=2
    )

    @model_serializer(mode="wrap")
    def preserve_benchmark_approvals(self, handler):
        # Keep existing approvals and nested evaluation rules stable on Pydantic 2.10+.
        data = handler(self)
        if not self.blind_review:
            data.pop("blind_review", None)
        if not self.requests_per_minute:
            data.pop("requests_per_minute", None)
        return data

    @model_validator(mode="after")
    def unique_models(self):
        if self.requests_per_minute.keys() - set(self.models):
            raise ValueError("Set request rates only for selected endpoints")
        if self.blind_review and (
            self.split != "dev"
            or self.protocol != "direct_answer"
            or len(self.models) != 2
            or self.prompt_search
            or self.evaluation_policy_id
            or self.repetitions != 1
            or self.warmup_cases
        ):
            raise ValueError(
                "Blind review needs two direct answers on fixed development prompts, "
                "without repeats, warm-ups or final evaluation rules."
            )
        if self.prompt_search and (self.max_cases == "all" or self.max_cases > 20):
            raise ValueError("Choose up to 20 development tasks for prompt search")
        if self.prompt_search and (
            self.protocol != "direct_answer"
            or self.split != "dev"
            or len(self.models) != 1
            or self.repetitions != 1
            or self.warmup_cases
            or self.evaluation_policy_id
        ):
            raise ValueError(
                "Improve prompts on one direct-answer development benchmark without "
                "repeats, warm-ups or final evaluation rules"
            )
        if len(self.personal_providers) != len(set(self.personal_providers)):
            raise ValueError("Choose each personal provider once")
        if len(self.models) != len(set(self.models)):
            raise ValueError("Choose distinct endpoint names for the benchmark")
        return self


def development_only(spec: EnvironmentBenchmark) -> EnvironmentBenchmark:
    if spec.protocol != "direct_answer" or spec.split != "dev" or spec.evaluation_policy_id:
        raise ValueError("Build a direct-answer development benchmark first")
    return spec


DevelopmentBenchmark = Annotated[EnvironmentBenchmark, AfterValidator(development_only)]


class DatasetBenchmarkPreview(Contract):
    benchmark: DevelopmentBenchmark
    expected_dev_sha256: Digest | None = None


class DatasetBenchmark(Contract):
    approve_retained_copy: StrictBool
    expected_dev_sha256: Digest | None = None
    benchmark: DevelopmentBenchmark | None = None

    @model_validator(mode="after")
    def dataset_scope(self):
        if not self.approve_retained_copy:
            raise ValueError("Approve the separate evaluation copy first")
        return self


class EnvironmentRun(EnvironmentBenchmark):
    approved: Literal[True]

    @field_validator("approved", mode="before")
    @classmethod
    def approved_calls(cls, value):
        if value is not True:
            raise ValueError("Approve the benchmark request allowance before running")
        return value


class EnvironmentReview(EnvironmentBenchmark):
    resume_run_id: UUID | None = None
    retry_timeouts: StrictBool = False

    @model_validator(mode="after")
    def retry_scope(self):
        if self.retry_timeouts and (not self.resume_run_id or self.split != "dev"):
            raise ValueError("Review timeouts on a saved development run.")
        return self


class EnvironmentSubmission(EnvironmentRun, EnvironmentReview):
    approved_plan: Digest
