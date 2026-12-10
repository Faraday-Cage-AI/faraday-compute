"""Explicit USD assumptions for planning from a recorded workflow comparison."""

from datetime import date
from decimal import Decimal
from typing import Annotated, Literal

from pydantic import Field, model_validator

from .learning_models import Contract, Digest, Name

USD = Annotated[Decimal, Field(ge=0, le=1_000_000_000, decimal_places=6, allow_inf_nan=False)]
Volume = Annotated[int, Field(ge=1, le=1_000_000_000, strict=True)]

# Fixed units keep the worksheet small. Setup is the total allocated across its horizon.
COST_FIELDS = (
    ("training_usd", "Training", "setup"),
    ("data_preparation_usd", "Data preparation", "setup"),
    ("hosting_monthly_usd", "Hosting, including idle capacity", "monthly"),
    ("storage_monthly_usd", "Storage", "monthly"),
    ("platform_monthly_usd", "Platform fees", "monthly"),
    ("review_per_task_usd", "Human review", "per_task"),
    ("tools_per_task_usd", "Tools and retrieval", "per_task"),
    ("network_per_task_usd", "Network and egress", "per_task"),
    ("scoring_fallback_per_task_usd", "Scoring, retries and fallback", "per_task"),
)


class WorkflowModelCosts(Contract):
    endpoint: Name
    inference_billing: Literal["request_charges", "included_in_hosting"] = "request_charges"
    training_usd: USD | None = None
    data_preparation_usd: USD | None = None
    hosting_monthly_usd: USD | None = None
    storage_monthly_usd: USD | None = None
    platform_monthly_usd: USD | None = None
    review_per_task_usd: USD | None = None
    tools_per_task_usd: USD | None = None
    network_per_task_usd: USD | None = None
    scoring_fallback_per_task_usd: USD | None = None
    price_date: date | None = None
    reference: Annotated[str, Field(max_length=2000)] = ""

    @model_validator(mode="after")
    def documented_assumptions(self):
        entered = any(getattr(self, key) is not None for key, _, _ in COST_FIELDS)
        if entered or self.inference_billing == "included_in_hosting":
            if not self.reference or not self.price_date:
                raise ValueError("Entered costs need a dated reference, including explicit zeroes")
        return self


class WorkflowCostSpec(Contract):
    monthly_tasks_low: Volume = 1000
    monthly_tasks_expected: Volume = 10000
    monthly_tasks_peak: Volume = 100000
    amortization_months: Annotated[int, Field(ge=1, le=60, strict=True)] = 12
    models: Annotated[list[WorkflowModelCosts], Field(min_length=1, max_length=4)]

    @model_validator(mode="after")
    def consistent_scenarios(self):
        if not self.monthly_tasks_low <= self.monthly_tasks_expected <= self.monthly_tasks_peak:
            raise ValueError("Use low, expected and peak volumes in increasing order")
        if len({model.endpoint for model in self.models}) != len(self.models):
            raise ValueError("Use one cost record per endpoint")
        self.models = sorted(self.models, key=lambda model: model.endpoint)
        return self


class WorkflowCostSubmission(Contract):
    basis_digest: Digest
    expected_revision: Annotated[int, Field(ge=0, le=2_147_483_647, strict=True)]
    spec: WorkflowCostSpec
