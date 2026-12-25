"""Customer run choices and the separate, host-owned compute catalog.

Per Datta, Compute build chat, 9 December 2026: standard API callers choose data,
model, method and budget. Cluster names, images, credentials and paths are operator
configuration, never customer request fields.
"""

from copy import deepcopy
from decimal import Decimal
from pathlib import Path
from typing import Annotated, Literal
from uuid import UUID, uuid4

from pydantic import Field, StrictBool, create_model, model_serializer, model_validator

from .customer_compute import CustomerCloud
from .inference_budget import USD
from .learning_models import Digest, Name
from .managed_compute_budget import MIN_STAGE_SECONDS
from .managed_sagemaker_models import SageMakerCompute, SageMakerInstance
from .models import Image, KubeName, Slug, StrictModel, TrainingMethod
from .open_models import Repository
from .training_draft_models import TrainingSource


class ManagedEvaluation(StrictModel):
    metric: Literal["exact_match", "contains", "json_match"] = "exact_match"
    min_score: float = Field(default=0.9, ge=0, le=1, allow_inf_nan=False)
    max_samples: int = Field(default=100, strict=True, ge=1, le=1000)
    max_tokens: int = Field(default=256, strict=True, ge=1, le=8192)
    request_timeout_seconds: int = Field(default=30, strict=True, ge=1, le=120)


class ManagedRecipe(StrictModel):
    method: TrainingMethod = "sft"
    order_balance: Literal["v1"] | None = Field(default=None, exclude_if=lambda v: v is None)
    sample_every_steps: int | None = Field(
        default=None,
        strict=True,
        ge=1,
        le=9999,
        exclude_if=lambda v: v is None,
        description=(
            "Optional LoRA SFT development checks every N steps, up to 8 before the final step. "
            "Uses training time on this worker."
        ),
    )
    max_steps: int = Field(default=100, strict=True, ge=1, le=10000)
    max_length: int = Field(default=2048, strict=True, ge=16, le=32768)
    lora_rank: int = Field(default=16, strict=True, ge=1, le=128)
    learning_rate: float = Field(default=0.0002, gt=0, le=0.01, allow_inf_nan=False)
    batch_size: int = Field(default=1, strict=True, ge=1, le=32)
    gradient_accumulation_steps: int = Field(default=8, strict=True, ge=1, le=128)
    num_generations: int = Field(default=2, strict=True, ge=2, le=16)
    max_completion_length: int = Field(default=256, strict=True, ge=1, le=8192)
    kl_beta: float = Field(default=0.04, gt=0, le=1, allow_inf_nan=False)

    @model_validator(mode="after")
    def rl_limits(self):
        if self.sample_every_steps is not None:
            from .development_samples import schedule

            if self.method != "sft":
                raise ValueError("Development samples require SFT")
            schedule(self.max_steps, self.sample_every_steps)
        if self.order_balance and self.method != "sft":
            raise ValueError("Order balance requires supervised training")
        if self.method in {"grpo", "grpo_env"}:
            if self.batch_size * self.gradient_accumulation_steps % self.num_generations:
                raise ValueError("RL batch size must be divisible by the number of generations")
            if self.max_completion_length >= self.max_length:
                raise ValueError("Leave room for the RL prompt within the sequence length")
        return self


class ManagedPlacement(StrictModel):
    instance_type: SageMakerInstance | None = Field(
        default=None,
        description="Pin training and serving to one approved SageMaker instance type.",
    )

    @model_serializer(mode="wrap")
    def preserve_automatic_request(self, handler):
        # Replaying an automatic launch must keep its pre-placement idempotency digest.
        value = handler(self)
        if self.instance_type is None:
            value.pop("instance_type", None)
        return value


class StartingWeights(StrictModel):
    """Server-resolved identities. Never accept a URI, path, optimizer or pickle."""

    run_id: str = Field(pattern=r"^[0-9a-f]{32}$")
    catalog_sha256: Digest
    artifact_sha256: Digest
    model_sha256: Digest
    test_sha256: Digest


class ManagedRunOptions(ManagedPlacement):
    """Short form for a no-spend LoRA preview. The server resolves the model and allowances."""

    id: UUID = Field(default_factory=uuid4)
    name: Slug
    dataset: Digest
    start_from: UUID | None = Field(
        default=None,
        exclude_if=lambda v: v is None,
        description="Saved SFT run ID. Keep its data and evaluation. Start a fresh optimizer.",
    )
    method: Literal["auto", "sft", "dpo", "reward", "grpo", "sft_env", "grpo_env"]
    reward_model: Name | None = None
    feedback_origin: Literal["human", "synthetic"] | None = None
    feedback_ref: str | None = Field(default=None, min_length=1, max_length=1000)
    model: Name | None = None
    lora_rank: int = Field(default=16, strict=True, ge=1, le=128)
    sample_every_steps: int | None = Field(
        default=None,
        strict=True,
        ge=1,
        le=9999,
        exclude_if=lambda v: v is None,
        description=(
            "Optional LoRA SFT development checks every N steps, up to 8 before the final step. "
            "Uses training time on this worker."
        ),
    )
    max_steps: int = Field(default=64, strict=True, ge=1, le=10000)
    batch_size: int = Field(default=1, strict=True, ge=1, le=32)
    gradient_accumulation_steps: int = Field(default=2, strict=True, ge=1, le=128)
    metric: Literal["exact_match", "contains", "json_match"] = "exact_match"
    serving_requests: int = Field(
        default=5,
        strict=True,
        ge=0,
        le=9900,
        description="Use zero to evaluate and stop without publishing an inference endpoint.",
    )
    short_answers: bool = Field(default=False, strict=True)
    retry_on_capacity: bool = Field(
        default=False,
        strict=True,
        exclude_if=lambda v: not v,
        description="Quote one extra AWS GPU session after a capacity failure on synthetic SFT.",
    )
    order_balance: bool = Field(
        default=False,
        strict=True,
        exclude_if=lambda value: not value,
        description="Include signed stock balance for supervised order worksheets.",
    )
    stage_limit_seconds: int | None = Field(
        default=None,
        strict=True,
        ge=MIN_STAGE_SECONDS,
        le=900,
        exclude_if=lambda value: value is None,
        description="Time limit per stage for training and evaluation with zero serving requests.",
    )
    full_test_split: bool = Field(
        default=False,
        strict=True,
        exclude_if=lambda value: not value,
        description="Evaluate every held-out text case, up to 1,000. Reject larger splits.",
    )

    @model_validator(mode="after")
    def provenance(self):
        if self.retry_on_capacity and (self.method not in {"sft", "auto"} or self.start_from):
            raise ValueError("A capacity retry requires a new synthetic text SFT run")
        if self.sample_every_steps is not None and self.method != "sft":
            raise ValueError("Choose SFT to sample development prompts")
        if self.order_balance and (
            self.method not in ("auto", "sft") or self.metric != "exact_match"
        ):
            raise ValueError("Order balance requires supervised training and exact match")
        if self.stage_limit_seconds is not None and (
            self.serving_requests != 0
            or self.start_from is not None
            or self.method in {"reward", "sft_env", "grpo_env"}
        ):
            raise ValueError("Set zero serving requests and use a new text run for stage limits")
        if self.full_test_split and (
            self.start_from is not None or self.method in {"reward", "sft_env", "grpo_env"}
        ):
            raise ValueError("Full test evaluation requires a new SFT, DPO or GRPO text run")
        if self.start_from is not None and (
            self.method != "sft"
            or self.short_answers
            or ("serving_requests" in self.model_fields_set and self.serving_requests != 0)
        ):
            raise ValueError(
                "Start from weights with SFT, the saved evaluation and zero serving requests"
            )
        if self.method == "auto":
            if self.reward_model or (self.feedback_origin is None) != (self.feedback_ref is None):
                raise ValueError("Include feedback origin and review evidence together")
            return self
        if self.short_answers and (self.method != "sft" or self.metric != "exact_match"):
            raise ValueError("Short answers require supervised training and exact match")
        check_feedback(self.method, self.reward_model, self.feedback_origin, self.feedback_ref)
        return self


def check_feedback(method, reward, origin, reference):
    if method == "grpo":
        if not reward:
            raise ValueError("Choose a verified reward model for reward-based RL")
    elif reward is not None:
        raise ValueError("Reward models are inputs to reward-based RL only")
    if method == "reward":
        if not origin or not reference or not reference.strip():
            raise ValueError("Reward training requires feedback origin and review evidence")
    elif origin is not None or reference is not None:
        raise ValueError("Feedback provenance is read from the verified reward model")


class EvaluateSavedModel(StrictModel):
    """A bounded, evaluation-only lease. This request cannot publish an endpoint."""

    id: UUID
    target: Literal["base", "checkpoint"]
    match_with: UUID | None = Field(default=None, exclude_if=lambda v: v is None)
    quote_sha256: Digest
    serving_seconds: int = Field(strict=True, ge=1, le=86400)
    max_serving_usd: USD


class ServeSavedModel(StrictModel):
    id: UUID
    quote_sha256: Digest
    serving_seconds: int = Field(strict=True, ge=1, le=86400)
    serving_requests: int = Field(strict=True, ge=1, le=9999)
    max_serving_usd: USD
    idle_seconds: int = Field(default=0, strict=True, ge=0, le=86400)
    ready_at: int | None = Field(default=None, strict=True, gt=0, le=4102444800)
    l4_only: bool = Field(default=False, strict=True)


class ManagedRunCreate(ManagedPlacement):
    id: UUID = Field(default_factory=uuid4)
    name: Slug
    source: TrainingSource
    weights_from: StartingWeights | None = Field(default=None, exclude_if=lambda v: v is None)
    model: Name
    recipe: ManagedRecipe = Field(default_factory=ManagedRecipe)
    evaluation: ManagedEvaluation = Field(default_factory=ManagedEvaluation)
    max_training_usd: USD
    max_serving_usd: USD
    capacity_retry_usd: USD | None = Field(
        default=None,
        exclude_if=lambda v: v is None,
        description="Maximum for one reviewed AWS capacity retry from saved weights.",
    )
    training_timeout_seconds: int = Field(default=7200, strict=True, ge=1, le=86400)
    serving_seconds: int = Field(default=3600, strict=True, ge=1, le=86400)
    serving_requests: int = Field(
        default=100,
        strict=True,
        ge=0,
        le=10000,
        description="Use zero to evaluate and stop without publishing an inference endpoint.",
    )
    reward_model: Name | None = None
    feedback_origin: Literal["human", "synthetic"] | None = None
    feedback_ref: str | None = Field(default=None, min_length=1, max_length=1000)

    @model_validator(mode="after")
    def feedback(self):
        if self.weights_from and self.recipe.method != "sft":
            raise ValueError("Starting from weights requires SFT")
        check_feedback(
            self.recipe.method, self.reward_model, self.feedback_origin, self.feedback_ref
        )
        if self.evaluation.max_tokens > self.recipe.max_length:
            raise ValueError("Evaluation output must fit the model sequence length")
        if self.serving_requests + self.evaluation.max_samples > 10000:
            raise ValueError(
                "The combined evaluation and serving allowance exceeds 10,000 requests"
            )
        return self


# Draft launches cannot replace the reviewed data, model, method or step count.
# Reuse field constraints; the bound ManagedRunCreate also runs all cross-field
# validators once the saved choices have been loaded inside admission.
ManagedDraftRecipe = create_model(
    "ManagedDraftRecipe",
    __base__=StrictModel,
    **{
        name: (field.annotation, deepcopy(field))
        for name, field in ManagedRecipe.model_fields.items()
        if name not in {"method", "max_steps"}
    },
)
ManagedDraftRunCreate = create_model(
    "ManagedDraftRunCreate",
    __base__=ManagedPlacement,
    expected_digest=(Digest, ...),
    recipe=(ManagedDraftRecipe, Field(default_factory=ManagedDraftRecipe)),
    **{
        name: (field.annotation, deepcopy(field))
        for name, field in ManagedRunCreate.model_fields.items()
        if name
        not in {
            "name",
            "source",
            "model",
            "recipe",
            "instance_type",
            "weights_from",
            "capacity_retry_usd",
        }
    },
)


class ConnectionCheck(StrictModel):
    model: Name | None = None
    gpu_quotas: StrictBool = False

    @model_validator(mode="after")
    def require_optional_check(self):
        if self.model is None and not self.gpu_quotas:
            raise ValueError("Select model files or GPU quotas, or omit the request body.")
        return self


class ManagedModel(StrictModel):
    name: Name
    repository: Repository | None = None
    sha256: Digest
    license_ref: str = Field(min_length=1, max_length=1000)
    methods: list[TrainingMethod] = Field(min_length=1, max_length=6)
    kind: Literal["causal-lm", "reward-model"] = "causal-lm"
    reward_sha256: Digest | None = None

    @model_serializer(mode="wrap")
    def preserve_profile_digest(self, handler):
        data = handler(self)
        if self.repository is None:
            data.pop("repository", None)
        return data

    @model_validator(mode="after")
    def unique_methods(self):
        if len(set(self.methods)) != len(self.methods):
            raise ValueError("Model methods must be distinct")
        if (self.kind == "reward-model") != (self.reward_sha256 is not None):
            raise ValueError("A reward model must include its verified reward receipt")
        return self


class ManagedCompute(StrictModel):
    backend: Literal["kubernetes", "local-qualification", "aws-sagemaker"]
    aws: SageMakerCompute | None = None
    shared_root: Path
    # Records live in Postgres. This separate artifact mount may use a shared
    # filesystem, including a qualified AWS EFS PVC.
    context: str | None = Field(default=None, min_length=1, max_length=200)
    namespace: KubeName | None = None
    volume_claim: KubeName | None = None
    worker_image: Image | None = None
    controller_namespace: KubeName | None = None
    controller_selector: dict[str, str] = Field(default_factory=dict, max_length=8)
    training_pool: KubeName = "training"
    inference_pool: KubeName = "inference"
    worker_arch: Literal["amd64", "arm64"] = "amd64"
    gpu_count: int = Field(default=1, strict=True, ge=0, le=8)
    cpu_millis: int = Field(default=4000, strict=True, ge=250, le=64000)
    memory_mib: int = Field(default=32768, strict=True, ge=512, le=1048576)
    full_hourly_usd: USD
    per_run_overhead_usd: USD = Decimal("0")
    price_ref: str = Field(min_length=1, max_length=1000)
    network_policy_verified: bool = False
    kubernetes_customer_uploads: bool = Field(default=False, strict=True)

    @model_serializer(mode="wrap")
    def preserve_existing_profile(self, handler):
        # Existing deployment and recovery journals pin the complete profile digest.
        value = handler(self)
        if not self.kubernetes_customer_uploads:
            value.pop("kubernetes_customer_uploads", None)
        return value

    def customer_uploads_enabled(self, settings):
        if self.backend == "kubernetes":
            return (
                self.kubernetes_customer_uploads
                and self.network_policy_verified
                and settings.network_policy_verified
                and settings.apply_enabled
                and settings.context == self.context
            )
        return self.aws is not None and not self.aws.synthetic_only

    @model_validator(mode="after")
    def explicit_backend(self):
        if self.kubernetes_customer_uploads and (
            self.backend != "kubernetes" or not self.network_policy_verified
        ):
            raise ValueError("Customer uploads need a verified Kubernetes compute profile")
        if not self.shared_root.is_absolute():
            raise ValueError("Use an absolute, operator-owned artifact mount")
        cloud = (
            self.context,
            self.namespace,
            self.volume_claim,
            self.worker_image,
            self.controller_namespace,
        )
        if self.backend == "kubernetes":
            if self.aws is not None:
                raise ValueError("AWS placement belongs to the SageMaker backend")
            if not all(cloud) or not self.controller_selector or self.gpu_count < 1:
                raise ValueError(
                    "Kubernetes compute requires explicit GPU, storage and controller settings"
                )
            if self.full_hourly_usd <= 0:
                raise ValueError("Declare a reviewed full infrastructure rate")
        elif self.backend == "aws-sagemaker":
            if (
                self.aws is None
                or not self.worker_image
                or self.gpu_count != self.aws.serving_gpu_count
                or self.worker_arch != "amd64"
                or self.full_hourly_usd <= 0
                or any((self.context, self.namespace, self.volume_claim, self.controller_namespace))
                or self.controller_selector
            ):
                raise ValueError(
                    "SageMaker requires explicit AWS placement and a matching GPU count"
                )
            if not self.worker_image.startswith(
                f"{self.aws.account_id}.dkr.ecr.{self.aws.region}.amazonaws.com/"
            ):
                raise ValueError("Use a pinned training image in the configured AWS registry")
        elif (
            any(cloud)
            or self.aws is not None
            or self.gpu_count != 0
            or self.full_hourly_usd != 0
            or self.per_run_overhead_usd != 0
        ):
            raise ValueError("Local qualification must use CPU with zero external compute charges")
        return self


class ManagedProfile(StrictModel):
    customer_cloud: CustomerCloud | None = None
    # Per Datta's Dec 21, 2026 product brief following the 15:13 ET engineering call.
    # Only the reviewed operator can grant this scope. Preserve earlier receipt hashes.
    reviewed_sft_only: bool = Field(default=False, strict=True, exclude_if=lambda v: not v)
    reviewed_dpo: bool = Field(default=False, strict=True, exclude_if=lambda v: not v)

    @property
    def requires_reviewed_connection(self) -> bool:
        return self.reviewed_sft_only or self.reviewed_dpo

    @model_serializer(mode="wrap")
    def preserve_existing_profile(self, handler):
        result = handler(self)
        if self.customer_cloud is None:
            result.pop("customer_cloud", None)
        return result

    name: Name
    tenant: Slug
    project: Name
    compute: ManagedCompute
    models: list[ManagedModel] = Field(min_length=1, max_length=100)
    max_reserved_usd: Annotated[Decimal, Field(gt=0, le=1000000, decimal_places=6)]
    max_active_runs: int = Field(default=1, strict=True, ge=1, le=8)
    approval_ref: str = Field(min_length=1, max_length=1000)
    inference_budget: Name
    raw_order_min_score: float | None = Field(
        default=None, strict=True, gt=0, le=1, allow_inf_nan=False, exclude_if=lambda v: v is None
    )

    @property
    def customer_cluster(self) -> bool:
        return self.customer_cloud is not None and self.compute.backend == "kubernetes"

    @property
    def serve_saved(self) -> bool:
        return self.compute.aws is not None or self.customer_cluster

    @property
    def idle_ceiling(self) -> int:
        return self.compute.aws.idle_ceiling if self.compute.aws else 300

    def session_idle(self, seconds: int) -> int:
        if self.compute.aws:
            return self.compute.aws.session_idle(seconds)
        return min(self.idle_ceiling, seconds - 1) if self.customer_cluster and seconds > 10 else 0

    def synthetic_only(self, settings) -> bool:
        # An attachment never expands the operator's approved data policy.
        if self.customer_cloud:
            return not self.compute.customer_uploads_enabled(settings)
        return self.compute.backend == "local-qualification" or bool(
            self.compute.aws and self.compute.aws.synthetic_only
        )

    @model_validator(mode="after")
    def distinct_models(self):
        if self.reviewed_sft_only:
            aws = self.compute.aws
            if (
                not (aws.customer_sft_only if aws else self.compute.kubernetes_customer_uploads)
                or self.compute.backend not in {"aws-sagemaker", "kubernetes"}
                or any(m.kind != "causal-lm" or m.methods != ["sft"] for m in self.models)
                or not self.approval_ref.strip()
            ):
                raise ValueError("Reviewed uploads require an approved supervised cloud profile")
        if self.reviewed_dpo:
            aws = self.compute.aws
            if (
                self.compute.backend != "aws-sagemaker"
                or not aws
                or not aws.customer_preferences
                or self.reviewed_sft_only
                or any(m.kind != "causal-lm" or m.methods != ["sft", "dpo"] for m in self.models)
                or not self.approval_ref.strip()
            ):
                raise ValueError("Reviewed pairs require an approved SageMaker SFT and DPO profile")
        if cloud := self.customer_cloud:
            if cloud.workspace != "home" and self.tenant != cloud.workspace:
                raise ValueError("Connect compute only to its own workspace")
            if cloud.provider == "aws":
                if not self.compute.aws or cloud.account != self.compute.aws.account_id:
                    raise ValueError("Customer account must match the SageMaker profile")
            elif self.compute.backend != "kubernetes" or not self.compute.network_policy_verified:
                raise ValueError("Customer clusters need an isolated Kubernetes profile")
        if len({model.name for model in self.models}) != len(self.models):
            raise ValueError("Model names must be unique within the compute profile")
        defaults = self.compute.aws and self.compute.aws.session_defaults
        if defaults and not any(
            m.name == defaults.sft_model and m.kind == "causal-lm" and "sft" in m.methods
            for m in self.models
        ):
            raise ValueError("The default SFT model must support supervised training")
        return self
