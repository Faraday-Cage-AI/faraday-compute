"""Operator-registered destinations and bounded inference contracts."""

import re
from datetime import date
from typing import Annotated, Literal

from pydantic import Field, model_validator

from .chat_contract import ChatMessage as ChatMessage
from .chat_contract import ChatRequest as ChatRequest
from .learning_models import Contract, Name, Target
from .provider_config import FRONTIER_TEXT_PROVIDERS, provider_url
from .providers import ProviderSelection
from .trace_models import TracePolicy


class InferenceError(ValueError):
    def __init__(
        self, status: int, message: str, request_id: str | None = None, *, code: str | None = None
    ):
        self.status = status
        self.request_id = request_id
        self.code = code
        self.before_reservation = False
        super().__init__(message)


class PrivateRoute(Contract):
    vpc_id: Annotated[str, Field(pattern=r"^vpc-([a-f0-9]{8}|[a-f0-9]{17})$")]
    endpoint_id: Annotated[str, Field(pattern=r"^vpce-([a-f0-9]{8}|[a-f0-9]{17})$")]
    # Optional until reviewed. Private dispatch requires this exact policy digest.
    policy_sha256: Annotated[str | None, Field(pattern=r"^[a-f0-9]{64}$")] = None


class SageMakerDeployment(Contract):
    endpoint_name: Annotated[str, Field(pattern=r"^[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?$")]
    endpoint_config_name: Annotated[
        str, Field(pattern=r"^[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?$")
    ]
    model_name: Annotated[str, Field(pattern=r"^[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?$")]
    # Readiness can produce the digest without making an inference request.
    deployment_sha256: Annotated[str | None, Field(pattern=r"^[a-f0-9]{64}$")] = None


class AwsIam(Contract):
    region: Annotated[str, Field(pattern=r"^[a-z]{2}-[a-z]+-[0-9]$")]
    account_id: Annotated[str, Field(pattern=r"^[0-9]{12}$")]
    profile: Annotated[str | None, Field(pattern=r"^[A-Za-z0-9_.-]{1,100}$")] = None
    private_route: PrivateRoute | None = None
    service: Literal["bedrock", "sagemaker"] = "bedrock"
    deployment: SageMakerDeployment | None = None

    @model_validator(mode="after")
    def hosted_deployment(self):
        if (self.service == "sagemaker") != (self.deployment is not None):
            raise ValueError("SageMaker IAM requires an explicit hosted deployment")
        return self

    def runtime_url(self):
        if self.service == "sagemaker":
            return (
                f"https://runtime.sagemaker.{self.region}.amazonaws.com/endpoints/"
                + self.deployment.endpoint_name
            )
        return provider_url("bedrock", self.region)


class InferenceLimits(Contract):
    max_requests: Annotated[int, Field(ge=1, le=10000)] = 20
    max_concurrency: Annotated[int, Field(ge=1, le=8)] = 1
    max_input_chars: Annotated[int, Field(ge=1, le=128000)] = 16000
    max_output_tokens: Annotated[int, Field(ge=1, le=8192)] = 512
    timeout_seconds: Annotated[int, Field(ge=1, le=120)] = 30


class TokenPricing(Contract):
    input_usd_per_million: Annotated[float, Field(ge=0, le=10000, allow_inf_nan=False)]
    output_usd_per_million: Annotated[float, Field(ge=0, le=10000, allow_inf_nan=False)]
    cached_input_usd_per_million: Annotated[
        float | None, Field(ge=0, le=10000, allow_inf_nan=False)
    ] = None
    reviewed_on: date
    source: Annotated[str, Field(min_length=1, max_length=1000)]


class InferenceEndpoint(Target):
    trace: TracePolicy | None = None
    budget: Name | None = None
    api_key_env: Annotated[str | None, Field(pattern=r"^[A-Z][A-Z0-9_]{0,100}$")] = None
    aws: AwsIam | None = None
    model_revision: Annotated[str, Field(min_length=1, max_length=200)]
    data_policy_ref: Annotated[str, Field(min_length=1, max_length=1000)]
    limits: InferenceLimits = Field(default_factory=InferenceLimits)
    pricing: TokenPricing | None = None
    tool_calling: Literal["disabled", "native"] = "disabled"
    chat_template_ref: Annotated[str | None, Field(min_length=1, max_length=500)] = None
    chat_template_sha256: Annotated[str | None, Field(pattern=r"^[a-f0-9]{64}$")] = None

    @model_validator(mode="after")
    def authentication(self):
        if self.tool_calling == "native" and self.provider in FRONTIER_TEXT_PROVIDERS:
            raise ValueError(
                "This frontier preset supports JSON-action workflows; "
                "choose json_actions for every model in the comparison"
            )
        if self.tool_calling == "native" and not self.chat_template_ref:
            raise ValueError("Native tools require a template or provider-contract reference")
        if self.aws:
            provider = "custom" if self.aws.service == "sagemaker" else "bedrock"
            if self.provider != provider or self.base_url != self.aws.runtime_url():
                raise ValueError("IAM requires the exact AWS runtime URL in the configured region")
            if self.api_key_env is not None:
                raise ValueError("Choose IAM or an API key, not both")
            if self.aws.service == "sagemaker" and self.completion_limit_parameter != "max_tokens":
                raise ValueError("Hosted SageMaker chat models must use max_tokens")
            if self.aws.service == "bedrock" and (
                len(self.model) > 140
                or not re.fullmatch(r"[a-z0-9-]+\.[a-z0-9.-]+(?::[a-z0-9-]+){0,2}", self.model)
                or self.model.startswith(("us.", "eu.", "apac.", "global."))
            ):
                raise ValueError("Use a regional foundation model ID for IAM inference")
        elif not self.api_key_env:
            raise ValueError("Choose IAM or supply a credential variable name")
        return self


class InferenceSetup(ProviderSelection):
    trace: TracePolicy | None = None
    budget: Name | None = None
    aws: AwsIam | None = None
    data_policy_ref: Annotated[str, Field(min_length=1, max_length=1000)]
    limits: InferenceLimits = Field(default_factory=InferenceLimits)
    pricing: TokenPricing | None = None
    tool_calling: Literal["disabled", "native"] = "disabled"
    chat_template_ref: Annotated[str | None, Field(min_length=1, max_length=500)] = None
    chat_template_sha256: Annotated[str | None, Field(pattern=r"^[a-f0-9]{64}$")] = None

    def endpoint(self) -> InferenceEndpoint:
        if self.aws:
            if self.region is not None and self.region != self.aws.region:
                raise ValueError("The AWS regions must match")
            if self.base_url is not None:
                raise ValueError(
                    "Do not override a preset URL; select custom for a private endpoint"
                )
            return InferenceEndpoint(
                **self.model_dump(exclude={"region", "base_url", "completion_limit_parameter"}),
                base_url=self.aws.runtime_url(),
                completion_limit_parameter=self.completion_limit_parameter
                or ("max_tokens" if self.aws.service == "sagemaker" else "max_completion_tokens"),
            )
        return InferenceEndpoint(
            **self.target().model_dump(),
            budget=self.budget,
            data_policy_ref=self.data_policy_ref,
            limits=self.limits,
            pricing=self.pricing,
            tool_calling=self.tool_calling,
            chat_template_ref=self.chat_template_ref,
            chat_template_sha256=self.chat_template_sha256,
            trace=self.trace,
        )
