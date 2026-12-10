"""Generate validated comparison targets without calling the providers."""

from typing import Annotated, Literal

from pydantic import Field, ValidationError

from .learning_models import ComparisonSpec, Contract, Name, Target
from .provider_config import FRONTIER_TEXT_PROVIDERS, PROVIDERS, Provider, provider_url
from .validation import ValidationIssues


class ProviderSelection(Contract):
    name: Name
    provider: Provider
    model: Annotated[str, Field(min_length=1, max_length=200)]
    model_revision: Annotated[str, Field(min_length=1, max_length=200)]
    region: Annotated[str | None, Field(max_length=40)] = None
    base_url: Annotated[str | None, Field(max_length=2000)] = None
    api_key_env: Annotated[str | None, Field(pattern=r"^[A-Z][A-Z0-9_]{0,100}$")] = None
    completion_limit_parameter: Literal["max_tokens", "max_completion_tokens"] | None = None
    temperature: Annotated[float | None, Field(ge=0, le=2, allow_inf_nan=False)] = 0.0
    reasoning_effort: Literal["none", "minimal", "low", "medium", "high", "xhigh", "max"] | None = (
        None
    )

    def target(self) -> Target:
        preset = PROVIDERS[self.provider]
        if self.provider == "custom":
            if not self.base_url or not self.api_key_env or self.region is not None:
                raise ValueError(
                    "Custom targets need a base URL and credential variable, no region"
                )
            url = self.base_url
        else:
            if self.base_url is not None:
                raise ValueError(
                    "Do not override a preset URL; select custom for a private endpoint"
                )
            url = provider_url(self.provider, self.region)
        return Target(
            name=self.name,
            provider=self.provider,
            base_url=url,
            model=self.model,
            model_revision=self.model_revision,
            api_key_env=self.api_key_env or preset["api_key_env"],
            completion_limit_parameter=(
                self.completion_limit_parameter or preset["completion_limit_parameter"]
            ),
            temperature=(
                None
                if self.provider in FRONTIER_TEXT_PROVIDERS
                and "temperature" not in self.model_fields_set
                else self.temperature
            ),
            reasoning_effort=self.reasoning_effort,
        )


class ProviderComparison(Contract):
    source_target: Name
    targets: Annotated[list[ProviderSelection], Field(min_length=2, max_length=5)]
    min_score: Annotated[float, Field(ge=0, le=1, allow_inf_nan=False)] = 0.9
    max_regression: Annotated[float, Field(ge=0, le=1, allow_inf_nan=False)] = 0.0
    max_tokens: Annotated[int, Field(ge=1, le=8192)] = 512
    timeout_seconds: Annotated[int, Field(ge=1, le=120)] = 30

    def configuration(self) -> ComparisonSpec:
        seen, targets = set(), []
        for i, selection in enumerate(self.targets):
            if selection.name in seen:
                raise ValidationIssues(
                    [{"loc": ("targets", i, "name"), "type": "duplicate_target"}]
                )
            seen.add(selection.name)
            try:
                targets.append(selection.target())
            except ValidationError as exc:
                raise ValidationIssues(
                    [{**e, "loc": ("targets", i, *e["loc"])} for e in exc.errors()]
                ) from None
            except ValueError as exc:
                raise ValidationIssues(
                    [
                        {
                            "loc": (
                                "targets",
                                i,
                                "region" if selection.provider == "bedrock" else "base_url",
                            ),
                            "type": "value_error",
                            "msg": str(exc),
                        }
                    ]
                ) from None
        if self.source_target not in seen:
            raise ValidationIssues([{"loc": ("source_target",), "type": "reference_target"}])
        return ComparisonSpec(**self.model_dump(exclude={"targets"}), targets=targets)
