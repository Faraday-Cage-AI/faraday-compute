"""Operator-registered destinations and bounded inference contracts."""

import re
from datetime import date
from typing import Annotated, Literal

from pydantic import Field, model_serializer, model_validator

from .chat_contract import ChatMessage as ChatMessage
from .chat_contract import ChatRequest as ChatRequest
from .inference_capacity import MAX_BATCH_SIZE
from .learning_models import Contract, Name, Target
from .order_session import LOCAL_KEY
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
    reuse_batch_prefix: bool = Field(default=False, strict=True)

    @model_serializer(mode="wrap")
    def preserve_endpoint_digest(self, handler):
        data = handler(self)
        if not self.reuse_batch_prefix:
            data.pop("reuse_batch_prefix", None)
        return data


class BedrockInferenceProfile(Contract):
    identifier: Annotated[
        str, Field(pattern=r"^(us|eu|apac)\.[a-z0-9-]+\.[a-z0-9.:-]+$", max_length=140)
    ]
    destination_regions: list[Annotated[str, Field(pattern=r"^[a-z]{2}-[a-z]+-[0-9]$")]] = Field(
        min_length=1, max_length=5
    )
    reviewed_sha256: Annotated[str | None, Field(pattern=r"^[a-f0-9]{64}$")] = None

    @model_validator(mode="after")
    def distinct_regions(self):
        if len(set(self.destination_regions)) != len(self.destination_regions):
            raise ValueError("Inference profile destination regions must be distinct")
        return self


class AwsIam(Contract):
    region: Annotated[str, Field(pattern=r"^[a-z]{2}-[a-z]+-[0-9]$")]
    account_id: Annotated[str, Field(pattern=r"^[0-9]{12}$")]
    profile: Annotated[str | None, Field(pattern=r"^[A-Za-z0-9_.-]{1,100}$")] = None
    private_route: PrivateRoute | None = None
    service: Literal["bedrock", "sagemaker"] = "bedrock"
    deployment: SageMakerDeployment | None = None
    bedrock_api: Literal["chat-completions", "converse"] = "chat-completions"
    inference_profile: BedrockInferenceProfile | None = None

    @model_validator(mode="after")
    def hosted_deployment(self):
        if (self.service == "sagemaker") != (self.deployment is not None):
            raise ValueError("SageMaker IAM requires an explicit hosted deployment")
        if self.service == "sagemaker" and (
            self.bedrock_api != "chat-completions" or self.inference_profile is not None
        ):
            raise ValueError("Bedrock options cannot be used with SageMaker")
        if self.inference_profile and self.bedrock_api != "converse":
            raise ValueError("Reviewed inference profiles require Bedrock Converse")
        return self

    def runtime_url(self):
        if self.service == "sagemaker":
            return (
                f"https://runtime.sagemaker.{self.region}.amazonaws.com/endpoints/"
                + self.deployment.endpoint_name
            )
        if self.bedrock_api == "converse":
            return f"https://bedrock-runtime.{self.region}.amazonaws.com"
        return provider_url("bedrock", self.region)


class InferenceLimits(Contract):
    max_requests: Annotated[int, Field(ge=1, le=10000)] = 20
    max_concurrency: Annotated[int, Field(ge=1, le=MAX_BATCH_SIZE)] = 1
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
    # Only an operator may register a decision policy. Callers cannot turn it off.
    shipment_policy: (
        Literal["qa-stock-v1", "qa-stock-inventory-v1", "qa-stock-import-v1"] | None
    ) = None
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

    @model_serializer(mode="wrap")
    def preserve_existing_digest(self, handler):
        data = handler(self)
        if self.shipment_policy is None:
            data.pop("shipment_policy", None)
        return data

    @model_validator(mode="after")
    def valid_provider(self):
        if self.aws and self.aws.service == "bedrock" and self.aws.bedrock_api == "converse":
            if self.provider != "bedrock" or self.base_url != self.aws.runtime_url():
                raise ValueError("Converse requires the exact regional Bedrock runtime URL")
            return self
        return super().valid_provider()

    @model_validator(mode="after")
    def authentication(self):
        if self.shipment_policy == "qa-stock-import-v1" and self.api_key_env != LOCAL_KEY:
            raise ValueError("Worksheet imports require a qualified private session")
        if self.api_key_env == LOCAL_KEY and (
            self.shipment_policy != "qa-stock-import-v1"
            or not re.fullmatch(r"http://127[.]0[.]0[.]1:[1-9][0-9]{3,4}/v1", self.base_url)
            or int(self.base_url.split(":")[-1].split("/")[0]) > 65535
            or not re.fullmatch(r"[a-f0-9]{64}", self.model_revision or "")
            or not self.budget
        ):
            raise ValueError("Private order relays require loopback, a budget and a pinned adapter")
        if self.shipment_policy in ("qa-stock-inventory-v1", "qa-stock-import-v1") and (
            self.provider != "custom" or self.aws is not None
        ):
            raise ValueError("Inventory worksheets require a custom HTTP classifier endpoint")
        if self.limits.max_concurrency > 8 and not (self.aws and self.aws.service == "sagemaker"):
            raise ValueError("More than eight concurrent requests require a SageMaker endpoint")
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
            if self.aws.inference_profile and (
                self.aws.inference_profile.identifier.split(".", 1)[1] != self.model
            ):
                raise ValueError("The inference profile must route to this exact foundation model")
            if self.aws.bedrock_api == "converse" and (
                self.tool_calling != "disabled" or self.reasoning_effort is not None
            ):
                raise ValueError("Bedrock Converse uses text or JSON actions and default reasoning")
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
