"""Operator-owned AWS placement. Customer requests cannot supply cloud resources."""

import os
import re
from datetime import date
from decimal import Decimal
from pathlib import Path
from typing import Annotated, Literal

from pydantic import Field, StrictBool, model_serializer, model_validator

from .inference_capacity import MAX_BATCH_SIZE, batch_width, input_limit
from .models import Image, StrictModel
from .serving_devices import SHARDED_HOSTS

SageMakerInstance = Literal[
    "ml.g6.xlarge",
    "ml.g6.2xlarge",
    "ml.g6.4xlarge",
    "ml.g5.xlarge",
    "ml.g5.2xlarge",
    "ml.g5.4xlarge",
    "ml.g6e.2xlarge",
    "ml.g6e.4xlarge",
    "ml.g6e.8xlarge",
    "ml.g7e.2xlarge",
    "ml.g7e.4xlarge",
    "ml.g7e.8xlarge",
    "ml.p5.4xlarge",
    "ml.g5.8xlarge",
    "ml.g5.12xlarge",
    "ml.g6.12xlarge",
    "ml.g6e.12xlarge",
    "ml.g7e.12xlarge",
]
L4_TYPES = frozenset({"ml.g6.xlarge", "ml.g6.2xlarge", "ml.g6.4xlarge", "ml.g6.12xlarge"})
# SageMaker limits both training InstancePreferences and serving InstancePools.
MAX_PLACEMENTS = 5


class SessionDefaults(StrictModel):
    """Reviewed defaults for a workspace. The absolute lease and request caps still apply."""

    sft_model: str = Field(min_length=1)
    sft_steps: int = Field(default=64, strict=True, ge=1, le=10000)
    serving_requests: int = Field(strict=True, ge=1, le=9900)
    idle_seconds: int = Field(strict=True, ge=10, le=86399)
    metric: Literal["exact_match", "contains", "json_match"] = "exact_match"


class SageMakerCompute(StrictModel):
    region: str = Field(pattern=r"^[a-z]{2}-[a-z]+-\d$")
    account_id: str = Field(pattern=r"^\d{12}$")
    workload_role_arn: str
    execution_role_arn: str
    cleanup_role_arn: str
    bucket: str = Field(pattern=r"^[a-z0-9][a-z0-9-]{1,61}[a-z0-9]$")
    prefix: str = Field(pattern=r"^[a-z][a-z0-9-]{1,19}$")
    serving_image: Image
    instance_types: list[SageMakerInstance] = Field(min_length=1, max_length=MAX_PLACEMENTS)
    volume_gib: int = Field(default=30, strict=True, ge=30, le=500)
    pending_seconds: int = Field(default=1800, strict=True, ge=1800, le=3600)
    provision_seconds: int = Field(default=600, strict=True, ge=60, le=600)
    download_seconds: int = Field(default=600, strict=True, ge=60, le=600)
    startup_seconds: int = Field(default=300, strict=True, ge=60, le=300)
    cleanup_seconds: int = Field(default=1800, strict=True, ge=1800, le=3600)
    max_training_seconds: int = Field(default=86400, strict=True, ge=60, le=86400)
    max_serving_seconds: int = Field(default=86400, strict=True, ge=60, le=86400)
    synthetic_only: bool = False
    # Operators may open one text policy to a project. Harbor stays synthetic.
    customer_sft_only: bool = Field(default=False, strict=True)
    customer_preferences: bool = Field(default=False, strict=True)
    harbor_workflows: bool = Field(default=False, strict=True)
    enable_thinking: bool | None = None
    evaluation_batch_size: int = Field(default=1, ge=1, le=MAX_BATCH_SIZE, strict=True)
    inference_batch_size: int = Field(default=1, ge=1, le=MAX_BATCH_SIZE, strict=True)
    continuous_batching: bool = Field(default=False, strict=True)
    continuous_page_admission: bool = Field(default=False, strict=True)
    reuse_batch_prefix: bool = Field(default=False, strict=True)
    reuse_mixed_prefixes: StrictBool | Literal["aligned", "short"] = False
    serving_attention: Literal["eager", "sdpa"] = "eager"
    serving_precision: Literal["native", "int8", "int4"] = "native"
    max_artifact_bytes: int = Field(default=4 * 1024**3, strict=True, ge=1024, le=500 * 1024**3)
    use_training_archive: bool = Field(default=False, strict=True)
    session_defaults: SessionDefaults | None = None
    inference_ami: Literal["al2023-ami-sagemaker-inference-gpu-4-1"] = (
        "al2023-ami-sagemaker-inference-gpu-4-1"
    )

    @model_serializer(mode="wrap")
    def preserve_profile_digest(self, handler):
        # Active runs and older worker images depend on the exact serialized profile.
        data = handler(self)
        if not self.customer_sft_only:
            data.pop("customer_sft_only", None)
        if not self.customer_preferences:
            data.pop("customer_preferences", None)
        if not self.harbor_workflows:
            data.pop("harbor_workflows", None)
        if self.evaluation_batch_size == 1:
            data.pop("evaluation_batch_size", None)
        if self.inference_batch_size == 1:
            data.pop("inference_batch_size", None)
        if not self.continuous_batching:
            data.pop("continuous_batching", None)
        if not self.continuous_page_admission:
            data.pop("continuous_page_admission", None)
        if not self.reuse_batch_prefix:
            data.pop("reuse_batch_prefix", None)
        if not self.reuse_mixed_prefixes:
            data.pop("reuse_mixed_prefixes", None)
        if self.serving_precision == "native":
            data.pop("serving_precision", None)
        if self.serving_attention == "eager":
            data.pop("serving_attention", None)
        if not self.use_training_archive:
            data.pop("use_training_archive", None)
        if self.session_defaults is None:
            data.pop("session_defaults", None)
        return data

    @property
    def serving_gpu_count(self) -> int:
        return SHARDED_HOSTS.get(self.instance_types[0], 1)

    def evaluation_width(self, run):
        return self._width(run, self.evaluation_batch_size)

    def inference_width(self, run):
        return self._width(
            run,
            min(self.inference_batch_size, run["request"]["serving_requests"]),
            page_admission=self.continuous_page_admission,
        )

    @property
    def idle_ceiling(self) -> int:
        """A request can shorten the workspace idle policy, never turn it off."""
        return min(self.session_defaults.idle_seconds, 300) if self.session_defaults else 300

    def session_idle(self, seconds: int) -> int:
        # The absolute lease already ends sooner for very short sessions.
        return min(self.idle_ceiling, seconds - 1) if seconds > 10 else 0

    @staticmethod
    def _width(run, desired, *, page_admission=False):
        request = run["request"]
        return batch_width(
            desired,
            input_limit(run),
            request["evaluation"]["max_tokens"],
            page_admission=page_admission,
        )

    @model_validator(mode="after")
    def scoped_roles(self):
        # Keep old signed profiles valid. Above the former fixed ceiling,
        # require room for both copies and direct, verified archive reuse.
        if self.max_artifact_bytes > 64 * 1024**3 and (
            not self.use_training_archive or 2 * self.max_artifact_bytes > self.volume_gib * 1024**3
        ):
            raise ValueError("Large archives require direct reuse and space for both copies")
        if self.continuous_page_admission and not self.continuous_batching:
            raise ValueError("Page admission requires continuous batching")
        if self.continuous_batching and (
            self.inference_batch_size < 2
            or self.serving_attention != "sdpa"
            or self.serving_precision != "native"
        ):
            raise ValueError("Continuous batching requires multiple slots, SDPA and native weights")
        if self.reuse_mixed_prefixes and not self.reuse_batch_prefix:
            raise ValueError("Mixed prefixes require reuse_batch_prefix")
        if self.session_defaults and self.session_defaults.idle_seconds >= self.max_serving_seconds:
            raise ValueError("The default idle period must be shorter than the serving limit")
        if self.customer_sft_only and self.synthetic_only:
            raise ValueError("A synthetic-only profile cannot accept customer SFT")
        if self.customer_preferences and (self.synthetic_only or self.customer_sft_only):
            raise ValueError("Choose only one company data policy for this profile")
        if self.harbor_workflows and (
            not (self.synthetic_only or self.customer_sft_only or self.customer_preferences)
            or self.enable_thinking is not False
        ):
            raise ValueError("Harbor JSON requires synthetic tasks and thinking disabled")
        pattern = rf"arn:aws:iam::{self.account_id}:role/[A-Za-z0-9_+=,.@/-]+"
        if any(
            not re.fullmatch(pattern, value)
            for value in (self.workload_role_arn, self.execution_role_arn, self.cleanup_role_arn)
        ):
            raise ValueError("AWS roles must belong to the configured account")
        roles = (self.workload_role_arn, self.execution_role_arn, self.cleanup_role_arn)
        if len({role.rsplit("/", 1)[-1].casefold() for role in roles}) != len(roles):
            raise ValueError("Use distinct workload, execution and cleanup roles")
        if len(set(self.instance_types)) != len(self.instance_types):
            raise ValueError("GPU instance preferences must be distinct")
        if any(SHARDED_HOSTS.get(x, 1) != self.serving_gpu_count for x in self.instance_types):
            raise ValueError("An endpoint pool must have the same GPU count on every host")
        if self.serving_gpu_count > 1 and (
            self.continuous_batching or self.reuse_batch_prefix or self.session_defaults
        ):
            raise ValueError("Sharded hosting requires ordinary batches and no training defaults")
        if not self.serving_image.startswith(
            f"{self.account_id}.dkr.ecr.{self.region}.amazonaws.com/"
        ):
            raise ValueError("Use a digest-pinned serving image in the configured AWS registry")
        return self


HourlyRate = Annotated[Decimal, Field(gt=0, decimal_places=6, allow_inf_nan=False)]


class SageMakerRates(StrictModel):
    region: str
    reviewed_on: date
    training: dict[str, HourlyRate]
    serving: dict[str, HourlyRate]
    pinned_training_hourly_usd: dict[str, HourlyRate] | None = None


def reviewed_rates(compute):
    """Load operator prices and optional single-instance training caps once."""
    path = os.getenv("FARADAY_SAGEMAKER_RATES")
    if not path or not compute.aws:
        return None
    from .connectors import strict_json
    from .managed_compute_budget import training_caps

    with Path(path).open("rb") as stream:
        data = stream.read(16385)
    if len(data) > 16384:
        raise ValueError("SageMaker price table is too large")
    rates = SageMakerRates.model_validate(strict_json(data.decode("utf-8")))
    if rates.region != compute.aws.region:
        raise ValueError("SageMaker price region does not match the compute profile")
    for table in (rates.training, rates.serving):
        if table.keys() != set(compute.aws.instance_types):
            raise ValueError("SageMaker prices must cover exactly the approved instance types")
        if max(table.values()) > compute.full_hourly_usd:
            raise ValueError("SageMaker price exceeds the compute ceiling")
    # Keep old price sheet digests stable, including on restart.
    result = rates.model_dump(mode="json", exclude_none=True)
    training_caps(result, compute.aws.instance_types, compute.full_hourly_usd)
    return result


def serving_digest(compute):
    """Optionally roll the serving worker within the profile's approved ECR repository."""
    digest = os.getenv("FARADAY_SAGEMAKER_SERVING_DIGEST")
    if digest is None or not compute.aws:
        return None
    if not re.fullmatch(r"sha256:[a-f0-9]{64}", digest):
        raise ValueError("Expected a pinned SHA-256 inference worker digest")
    return digest
