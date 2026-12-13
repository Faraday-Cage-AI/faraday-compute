"""Contracts for reviewed company knowledge and paired model evaluations."""

import json
import re
from typing import Annotated, Literal
from urllib.parse import urlsplit

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from .provider_config import Provider, validate_provider_url

Name = Annotated[str, Field(pattern=r"^[a-z][a-z0-9-]{0,62}$")]
Text = Annotated[str, Field(min_length=1, max_length=32000)]
Actor = Annotated[str, Field(min_length=1, max_length=160)]
Digest = Annotated[str, Field(pattern=r"^[a-f0-9]{64}$")]
Scope = Annotated[dict[str, str], Field(min_length=1, max_length=20)]


class Contract(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)


class Scoped(Contract):
    scope: Scope

    @field_validator("scope")
    @classmethod
    def bounded_scope(cls, value):
        for key, item in value.items():
            if not re.fullmatch(r"[a-z][a-z0-9_]{0,63}", key):
                raise ValueError("Scope keys must be lowercase identifiers")
            if not item.strip() or item != item.strip() or len(item) > 160 or item == "*":
                raise ValueError("Scope values must be explicit, bounded, nonempty strings")
        return value


class Correction(Scoped):
    workflow: Name
    lesson_key: Name
    input: Text
    original_output: Text
    corrected_output: Text
    lesson: Text
    reason: Text
    source_ref: Annotated[str, Field(min_length=1, max_length=1000)]
    submitted_by: Actor

    @model_validator(mode="after")
    def changed_answer(self):
        if self.original_output == self.corrected_output:
            raise ValueError("A correction must change the original answer")
        return self


class Review(Contract):
    digest: Digest
    reviewer: Actor
    decision: Literal["approve", "reject"] = "approve"
    note: Annotated[str, Field(max_length=2000)] = ""


class CapabilitySpec(Contract):
    name: Name
    workflow: Name
    correction_ids: Annotated[list[str], Field(min_length=1, max_length=200)]

    @field_validator("correction_ids")
    @classmethod
    def unique_ids(cls, value):
        if len(set(value)) != len(value):
            raise ValueError("Correction IDs must be unique")
        return value


class Activation(Contract):
    digest: Digest
    report_id: str
    reviewer: Actor


class Deactivation(Contract):
    digest: Digest
    reviewer: Actor
    reason: Text


class ContextRequest(Scoped):
    name: Name
    workflow: Name


class EvaluationCase(Scoped):
    id: Name
    input: Text
    expected: Text
    metric: Literal["exact_match", "json_match"] = "json_match"
    slice: Name = "general"
    critical: bool = False

    @model_validator(mode="after")
    def valid_expected(self):
        if self.metric == "json_match":
            json.loads(self.expected)
        return self


class EvaluationSuite(Contract):
    workflow: Name
    evidence_kind: Literal["synthetic", "customer"] = "synthetic"
    evaluation_split: Literal["development", "test"] = "development"
    system_prompt: Text
    reference_context: Annotated[str, Field(max_length=64000)] = ""
    cases: Annotated[list[EvaluationCase], Field(min_length=1, max_length=500)]

    @model_validator(mode="after")
    def unique_cases(self):
        if len({case.id for case in self.cases}) != len(self.cases):
            raise ValueError("Evaluation case IDs must be unique")
        if len({" ".join(case.input.split()).casefold() for case in self.cases}) != len(self.cases):
            raise ValueError("Evaluation inputs must be unique after normalization")
        return self


class Target(Contract):
    name: Name
    base_url: str
    model: Annotated[str, Field(min_length=1, max_length=200)]
    model_revision: Annotated[str | None, Field(min_length=1, max_length=200)] = None
    api_key_env: Annotated[str, Field(pattern=r"^[A-Z][A-Z0-9_]{0,100}$")]
    provider: Provider = "custom"
    completion_limit_parameter: Literal["max_tokens", "max_completion_tokens"] = "max_tokens"
    temperature: Annotated[float | None, Field(ge=0, le=2, allow_inf_nan=False)] = 0.0
    reasoning_effort: Literal["none", "minimal", "low", "medium", "high", "xhigh", "max"] | None = (
        None
    )

    @field_validator("base_url")
    @classmethod
    def explicit_endpoint(cls, value):
        parts = urlsplit(value)
        if (
            parts.scheme not in ("http", "https")
            or not parts.hostname
            or parts.username is not None
            or parts.password is not None
            or parts.query
            or parts.fragment
        ):
            raise ValueError(
                "Use an explicit HTTP(S) endpoint without credentials, query or fragment"
            )
        return value.rstrip("/")

    @model_validator(mode="after")
    def valid_provider(self):
        validate_provider_url(self.provider, self.base_url)
        if self.reasoning_effort is not None and self.provider not in {
            "openai",
            "gemini",
            "river",
            "custom",
        }:
            raise ValueError("This preset does not support an explicit reasoning effort")
        if self.provider == "river" and self.completion_limit_parameter != "max_tokens":
            raise ValueError("River requires max_tokens")
        return self


class ComparisonSpec(Contract):
    source_target: Name
    targets: Annotated[list[Target], Field(min_length=2, max_length=5)]
    min_score: Annotated[float, Field(ge=0, le=1, allow_inf_nan=False)] = 0.9
    max_regression: Annotated[float, Field(ge=0, le=1, allow_inf_nan=False)] = 0.0
    max_tokens: Annotated[int, Field(ge=1, le=8192)] = 512
    timeout_seconds: Annotated[int, Field(ge=1, le=120)] = 30
    decision_policy_digest: Annotated[str | None, Field(pattern=r"^[a-f0-9]{64}$")] = None

    @model_validator(mode="after")
    def valid_targets(self):
        names = [target.name for target in self.targets]
        if len(set(names)) != len(names) or self.source_target not in names:
            raise ValueError("Target names must be unique and include source_target")
        identities = {(target.base_url, target.model) for target in self.targets}
        if len(identities) != len(self.targets):
            raise ValueError("Use distinct model endpoints or model identifiers for comparison")
        return self
