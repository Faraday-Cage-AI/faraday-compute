from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, TypeAdapter, model_validator

Slug = Annotated[str, Field(pattern=r"^[a-z][a-z0-9]*(?:-[a-z0-9]+)*$", max_length=20)]
KubeName = Annotated[str, Field(pattern=r"^[a-z0-9](?:[a-z0-9-]*[a-z0-9])?$", max_length=63)]
Image = Annotated[
    str,
    Field(pattern=r"^[a-zA-Z0-9][a-zA-Z0-9._/:-]*@sha256:[a-f0-9]{64}$", max_length=512),
]
TrainingMethod = Literal["sft", "sft_env", "dpo", "reward", "grpo", "grpo_env"]


class StrictModel(BaseModel):
    model_config = ConfigDict(extra="forbid")


class Resources(StrictModel):
    cpu_millis: int = Field(default=1000, ge=100, le=64000)
    memory_mib: int = Field(default=1024, ge=128, le=524288)
    ephemeral_storage_mib: int = Field(default=1024, ge=128, le=65536)


class Workload(StrictModel):
    tenant: Slug = "demo"
    name: Slug
    image: Image
    resources: Resources = Field(default_factory=Resources)


class EvaluationSpec(Workload):
    kind: Literal["evaluation"]
    target_namespace: KubeName
    target_service: KubeName
    served_model_name: Slug
    dataset_pvc: KubeName
    dataset_path: str = Field(pattern=r"^/datasets(?:/[a-zA-Z0-9_-][a-zA-Z0-9._-]*)+$")
    dataset_sha256: str = Field(pattern=r"^[a-f0-9]{64}$")
    api_key_secret: KubeName
    metric: Literal["exact_match", "contains", "json_match"] = "exact_match"
    min_score: float = Field(default=0.9, ge=0, le=1, allow_inf_nan=False)
    max_samples: int = Field(default=100, ge=1, le=10000)
    max_tokens: int = Field(default=256, ge=1, le=8192)
    request_timeout_seconds: int = Field(default=60, ge=1, le=120)
    timeout_seconds: int = Field(default=3600, ge=1, le=86400)
    cleanup_after_seconds: int = Field(default=86400, ge=60, le=604800)


class ModelSpec(Workload):
    kind: Literal["model"]
    model_path: str = Field(pattern=r"^/models(?:/[a-zA-Z0-9_-][a-zA-Z0-9._-]*)*$")
    model_pvc: KubeName
    api_key_secret: KubeName
    served_model_name: Slug
    gpu_count: int = Field(default=1, ge=1, le=8)
    max_model_len: int = Field(default=4096, ge=256, le=131072)
    tool_call_parser: Literal["hermes", "openai", "qwen3_xml"] | None = None
    resources: Resources = Field(
        default_factory=lambda: Resources(cpu_millis=4000, memory_mib=16384)
    )


class ComputeBudget(StrictModel):
    gpu_hourly_usd: float = Field(gt=0, le=100000, allow_inf_nan=False)
    max_compute_usd: float = Field(gt=0, le=1000000, allow_inf_nan=False)
    price_ref: str = Field(min_length=1, max_length=1000, pattern=r"\S")


class TrainingSpec(Workload):
    kind: Literal["training"]
    method: TrainingMethod = "sft"
    base_model_pvc: KubeName
    base_model_path: str = Field(pattern=r"^/models(?:/[a-zA-Z0-9_-][a-zA-Z0-9._-]*)+$")
    base_model_sha256: str | None = Field(default=None, pattern=r"^[a-f0-9]{64}$")
    dataset_pvc: KubeName
    dataset_path: str = Field(pattern=r"^/datasets(?:/[a-zA-Z0-9_-][a-zA-Z0-9._-]*)+$")
    dataset_sha256: str = Field(pattern=r"^[a-f0-9]{64}$")
    output_pvc: KubeName
    compute_budget: ComputeBudget | None = None
    reward_model_pvc: KubeName | None = None
    reward_model_path: str | None = Field(
        default=None, pattern=r"^/rewards(?:/[a-zA-Z0-9_-][a-zA-Z0-9._-]*)+$"
    )
    reward_model_sha256: str | None = Field(default=None, pattern=r"^[a-f0-9]{64}$")
    feedback_origin: Literal["human", "synthetic"] | None = None
    feedback_ref: str | None = Field(default=None, min_length=1, max_length=1000)
    num_generations: int = Field(default=2, ge=2, le=16)
    max_completion_length: int = Field(default=256, ge=1, le=8192)
    kl_beta: float = Field(default=0.04, gt=0, le=1, allow_inf_nan=False)
    max_steps: int = Field(default=100, ge=1, le=10000)
    max_length: int = Field(default=2048, ge=32, le=32768)
    lora_rank: int = Field(default=16, ge=1, le=128)
    learning_rate: float = Field(default=0.0002, gt=0, le=0.01, allow_inf_nan=False)
    batch_size: int = Field(default=1, ge=1, le=32)
    gradient_accumulation_steps: int = Field(default=8, ge=1, le=128)
    timeout_seconds: int = Field(default=7200, ge=60, le=86400)
    cleanup_after_seconds: int = Field(default=86400, ge=3600, le=604800)
    resources: Resources = Field(
        default_factory=lambda: Resources(
            cpu_millis=4000, memory_mib=32768, ephemeral_storage_mib=8192
        )
    )

    @model_validator(mode="after")
    def training_stages(self):
        if self.compute_budget:
            estimated = self.compute_budget.gpu_hourly_usd * self.timeout_seconds / 3600
            if estimated > self.compute_budget.max_compute_usd + 1e-9:
                raise ValueError(
                    "Training deadline at the declared GPU rate exceeds compute budget"
                )
        reward_fields = (self.reward_model_pvc, self.reward_model_path, self.reward_model_sha256)
        if self.method == "grpo":
            if not all(reward_fields):
                raise ValueError("GRPO requires a reward-model volume, path and manifest SHA-256")
        elif any(reward_fields):
            raise ValueError("Reward-model inputs only apply to GRPO")
        if self.method in ("grpo", "grpo_env"):
            if self.max_completion_length >= self.max_length:
                raise ValueError("Completion limit must leave room for prompts")
            if self.batch_size * self.gradient_accumulation_steps % self.num_generations:
                raise ValueError("Effective batch size must be divisible by num_generations")
        if self.method == "reward":
            if not self.feedback_origin or not self.feedback_ref or not self.feedback_ref.strip():
                raise ValueError("Reward training requires feedback origin and a review reference")
        elif self.feedback_origin or self.feedback_ref:
            raise ValueError("Feedback provenance is recorded by the reward-training stage")
        return self


Spec = Annotated[EvaluationSpec | ModelSpec | TrainingSpec, Field(discriminator="kind")]
spec_adapter = TypeAdapter(Spec)


class Approval(StrictModel):
    digest: str = Field(pattern=r"^[a-f0-9]{64}$")
