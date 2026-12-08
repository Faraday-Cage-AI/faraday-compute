"""Operator-registered destinations and a deliberately small text inference contract."""

from datetime import date
from typing import Annotated, Literal

from pydantic import ConfigDict, Field, model_validator

from .learning_models import Contract, Name, Target
from .providers import ProviderSelection


class InferenceLimits(Contract):
    max_requests: Annotated[int, Field(ge=1, le=10000)] = 20
    max_concurrency: Annotated[int, Field(ge=1, le=8)] = 1
    max_input_chars: Annotated[int, Field(ge=1, le=128000)] = 16000
    max_output_tokens: Annotated[int, Field(ge=1, le=8192)] = 512
    timeout_seconds: Annotated[int, Field(ge=1, le=120)] = 30


class TokenPricing(Contract):
    input_usd_per_million: Annotated[float, Field(ge=0, le=10000, allow_inf_nan=False)]
    output_usd_per_million: Annotated[float, Field(ge=0, le=10000, allow_inf_nan=False)]
    reviewed_on: date
    source: Annotated[str, Field(min_length=1, max_length=1000)]


class InferenceEndpoint(Target):
    model_revision: Annotated[str, Field(min_length=1, max_length=200)]
    data_policy_ref: Annotated[str, Field(min_length=1, max_length=1000)]
    limits: InferenceLimits = Field(default_factory=InferenceLimits)
    pricing: TokenPricing | None = None


class InferenceSetup(ProviderSelection):
    data_policy_ref: Annotated[str, Field(min_length=1, max_length=1000)]
    limits: InferenceLimits = Field(default_factory=InferenceLimits)
    pricing: TokenPricing | None = None

    def endpoint(self) -> InferenceEndpoint:
        return InferenceEndpoint(
            **self.target().model_dump(),
            data_policy_ref=self.data_policy_ref,
            limits=self.limits,
            pricing=self.pricing,
        )


class ChatMessage(Contract):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=False)
    role: Literal["system", "user", "assistant"]
    content: Annotated[str, Field(min_length=1, max_length=128000)]


class ChatRequest(Contract):
    model: Name
    messages: Annotated[list[ChatMessage], Field(min_length=1, max_length=20)]
    max_tokens: Annotated[int | None, Field(ge=1, le=8192)] = None
    stream: Literal[False] = False

    @model_validator(mode="after")
    def bounded_conversation(self):
        if sum(len(m.content) for m in self.messages) > 128000:
            raise ValueError("Start a new conversation or shorten the messages")
        if self.messages[-1].role != "user":
            raise ValueError("End the conversation with a user message")
        if any(m.role == "system" for m in self.messages[1:]):
            raise ValueError("Put system instructions first")
        return self
