from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, TypeAdapter

Slug = Annotated[str, Field(pattern=r"^[a-z][a-z0-9]*(?:-[a-z0-9]+)*$", max_length=20)]
KubeName = Annotated[str, Field(pattern=r"^[a-z0-9](?:[a-z0-9-]*[a-z0-9])?$", max_length=63)]
Image = Annotated[
    str,
    Field(pattern=r"^[a-zA-Z0-9][a-zA-Z0-9._/:-]*@sha256:[a-f0-9]{64}$", max_length=512),
]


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
    resources: Resources = Field(
        default_factory=lambda: Resources(cpu_millis=4000, memory_mib=16384)
    )


class TrainingSpec(Workload):
    kind: Literal["training"]
    method: Literal["sft", "dpo"] = "sft"
    base_model_pvc: KubeName
    base_model_path: str = Field(pattern=r"^/models(?:/[a-zA-Z0-9_-][a-zA-Z0-9._-]*)+$")
    dataset_pvc: KubeName
    dataset_path: str = Field(pattern=r"^/datasets(?:/[a-zA-Z0-9_-][a-zA-Z0-9._-]*)+$")
    dataset_sha256: str = Field(pattern=r"^[a-f0-9]{64}$")
    output_pvc: KubeName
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


Spec = Annotated[EvaluationSpec | ModelSpec | TrainingSpec, Field(discriminator="kind")]
spec_adapter = TypeAdapter(Spec)


class Approval(StrictModel):
    digest: str = Field(pattern=r"^[a-f0-9]{64}$")
