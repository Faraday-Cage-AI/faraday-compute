"""Explicit criteria frozen before a recorded-path final test."""

from decimal import Decimal
from typing import Annotated, Literal
from uuid import UUID, uuid4

from pydantic import Field, field_validator, model_validator

from .environment_models import EnvironmentBenchmark, ToolName
from .learning_models import Contract, Digest, Name
from .workflow_cost_models import USD

Rate = Annotated[Decimal, Field(ge=0, le=1, decimal_places=6, allow_inf_nan=False)]


class WorkflowToolCriterion(Contract):
    tool: ToolName
    min_pass_rate: Rate


class WorkflowCostReference(Contract):
    run_id: UUID
    revision: Annotated[int, Field(ge=1, strict=True)]
    digest: Digest


class WorkflowEvaluationCriteria(Contract):
    min_pass_rate: Rate
    min_independent_groups: Annotated[int, Field(ge=1, le=256, strict=True)]
    min_group_confidence: Rate = Decimal(0)
    critical_tasks: Annotated[list[Digest], Field(max_length=256)] = []
    tool_slices: Annotated[list[WorkflowToolCriterion], Field(max_length=12)] = []
    max_rollout_p95_ms: Annotated[float, Field(gt=0, le=1e9, allow_inf_nan=False)] | None = None
    max_cost_per_pass_usd: USD | None = None
    cost_plan: WorkflowCostReference | None = None
    independence_ref: Annotated[str, Field(min_length=1, max_length=2000)]
    independence_reviewed: Literal[True]

    @field_validator("independence_ref")
    @classmethod
    def review_reference(cls, value):
        if not value.strip():
            raise ValueError("Name the independent test review")
        return value.strip()

    @field_validator("independence_reviewed", mode="before")
    @classmethod
    def explicit_review(cls, value):
        if value is not True:
            raise ValueError("Review test independence explicitly")
        return value

    @model_validator(mode="after")
    def consistent_criteria(self):
        if (self.cost_plan is None) != (self.max_cost_per_pass_usd is None):
            raise ValueError("A full-cost ceiling needs a saved cost plan, and vice versa")
        if len(set(self.critical_tasks)) != len(self.critical_tasks):
            raise ValueError("Choose each critical task once")
        if len({s.tool for s in self.tool_slices}) != len(self.tool_slices):
            raise ValueError("Choose each tool slice once")
        self.critical_tasks = sorted(self.critical_tasks)
        self.tool_slices = sorted(self.tool_slices, key=lambda s: s.tool)
        return self


class WorkflowFinalComparison(EnvironmentBenchmark):
    split: Literal["test"] = "test"
    evaluation_policy_id: None = None


class WorkflowEvaluationSubmission(Contract):
    id: UUID = Field(default_factory=uuid4)
    name: Name
    comparison: WorkflowFinalComparison
    approved_plan: Digest
    criteria: WorkflowEvaluationCriteria
