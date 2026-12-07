"""Explicit assumptions for comparing model quality and operating cost."""

from datetime import date
from typing import Annotated, Literal

from pydantic import Field, field_validator, model_validator

from .learning_models import Contract, Name

Money = Annotated[float, Field(ge=0, le=1e9, allow_inf_nan=False)]
Rate = Annotated[float, Field(ge=0, le=1e6, allow_inf_nan=False)]


class ModelEconomics(Contract):
    target: Name
    model: Annotated[str, Field(min_length=1, max_length=200)]
    model_revision: Annotated[str, Field(min_length=1, max_length=200)]
    category: Literal["frontier_api", "open_base", "tuned_model"]
    input_usd_per_million: Rate
    output_usd_per_million: Rate
    retry_factor: Annotated[float, Field(ge=1, le=10, allow_inf_nan=False)] = 1
    scoring_usd_per_attempt: Money = 0
    gpu_hourly_usd: Rate = 0
    gpu_count: Annotated[int, Field(ge=0, le=1024)] = 0
    provisioned_hours_per_month: Annotated[float, Field(ge=0, le=744, allow_inf_nan=False)] = 0
    productive_hours_per_month: Annotated[float, Field(ge=0, le=744, allow_inf_nan=False)] = 0
    other_monthly_usd: Money = 0
    training_usd: Money = 0
    amortization_tasks: Annotated[int, Field(ge=1, le=10**12)] = 1
    review_minutes_baseline: Annotated[float, Field(ge=0, le=1440, allow_inf_nan=False)] = 0
    review_minutes_with_lessons: Annotated[float, Field(ge=0, le=1440, allow_inf_nan=False)] = 0
    reviewer_hourly_usd: Rate = 0

    @model_validator(mode="after")
    def consistent_compute(self):
        if self.productive_hours_per_month > self.provisioned_hours_per_month:
            raise ValueError("Productive GPU hours cannot exceed provisioned hours")
        if self.gpu_hourly_usd and not (self.gpu_count and self.provisioned_hours_per_month):
            raise ValueError("GPU pricing requires a count and provisioned hours")
        if self.provisioned_hours_per_month and not self.gpu_count:
            raise ValueError("Provisioned hours require a GPU count")
        return self


class DecisionPolicy(Contract):
    name: Name
    price_date: date
    price_source: Annotated[str, Field(min_length=1, max_length=2000)]
    monthly_tasks: Annotated[int, Field(ge=1, le=10**12)]
    min_score: Annotated[float, Field(ge=0, le=1, allow_inf_nan=False)] = 0.9
    min_samples: Annotated[int, Field(ge=1, le=10000)] = 30
    min_confidence_lower_bound: Annotated[float, Field(ge=0, le=1, allow_inf_nan=False)] = 0
    max_p95_ms: Annotated[float | None, Field(gt=0, le=1e9, allow_inf_nan=False)] = None
    max_usd_per_success: Money | None = None
    models: Annotated[list[ModelEconomics], Field(min_length=2, max_length=5)]
    assumptions_reviewed: Literal[True]

    @field_validator("assumptions_reviewed", mode="before")
    @classmethod
    def explicit_acknowledgment(cls, value):
        if value is not True:
            raise ValueError("Explicit review of cost assumptions is required")
        return value

    @model_validator(mode="after")
    def unique_models(self):
        if len({m.target for m in self.models}) != len(self.models):
            raise ValueError("Use one cost model per target")
        self.models = sorted(self.models, key=lambda m: m.target)
        return self


class ScorecardRequest(Contract):
    report_id: str
    policy_id: str
