"""Portable, content-addressed training output for managed evaluation and serving.

The manifest binds actual safetensors files to one authorized training contract.
It is an integrity receipt from a trusted worker, not evidence of model quality.
"""

import os
import re
import stat
from pathlib import Path
from typing import Literal

from pydantic import Field, model_validator

from .connectors import strict_json
from .model_snapshot import inspect_model, plain_path, regular_digest
from .models import Slug, StrictModel, TrainingMethod
from .source_data import encode, sha

MANIFEST = "training-artifact.json"
MAX_MANIFEST_BYTES = 1024 * 1024
DIGEST = r"^[a-f0-9]{64}$"


class TrainingBinding(StrictModel):
    run_id: str = Field(pattern=r"^[a-f0-9]{32}$")
    tenant: Slug
    contract_sha256: str = Field(pattern=DIGEST)
    method: TrainingMethod
    dataset_sha256: str = Field(pattern=DIGEST)
    base_model_sha256: str = Field(pattern=DIGEST)
    max_steps: int = Field(strict=True, ge=1, le=10000)
    order_balance: Literal["v1"] | None = Field(default=None, exclude_if=lambda v: v is None)

    @model_validator(mode="after")
    def check_recipe(self):
        if self.order_balance and self.method != "sft":
            raise ValueError("Order balance requires supervised training")
        return self


class TrainingEvidence(StrictModel):
    method: TrainingMethod
    dataset_sha256: str = Field(pattern=DIGEST)
    base_model_sha256: str = Field(pattern=DIGEST)
    rows: int = Field(strict=True, gt=0)
    steps: int = Field(strict=True, gt=0)
    training_loss: float = Field(strict=True, allow_inf_nan=False)
    feedback_origin: Literal["human", "synthetic"] | None = None
    feedback_ref: str | None = Field(default=None, min_length=1, max_length=1000)
    reward_model_sha256: str | None = Field(default=None, pattern=DIGEST)
    learning_kind: (
        Literal["rlhf", "synthetic_reward_rl", "workflow_supervision", "verifiable_reward_rl"]
        | None
    ) = None
    environment_spec_sha256: str | None = Field(default=None, pattern=DIGEST)
    chat_template_sha256: str | None = Field(default=None, pattern=DIGEST)
    evidence_kind: Literal["synthetic", "customer"] | None = None
    order_balance: Literal["v1"] | None = Field(default=None, exclude_if=lambda v: v is None)
    order_grades: str | None = Field(
        default=None, pattern=r"^[A-Z]{1,26}$", exclude_if=lambda v: v is None
    )
    workflow_counts: dict[str, int] | None = Field(default=None, exclude_if=lambda v: v is None)

    @model_validator(mode="after")
    def provenance(self):
        if self.order_grades is not None and (
            self.order_balance != "v1"
            or self.method != "sft"
            or self.order_grades != "".join(sorted(set(self.order_grades)))
        ):
            raise ValueError("Expected sorted distinct QA grades for a supervised order model")
        if self.method in {"reward", "grpo"}:
            if not all((self.feedback_origin, self.feedback_ref, self.reward_model_sha256)):
                raise ValueError("Reward-based artifacts must retain feedback provenance")
        if self.method == "grpo":
            expected = "rlhf" if self.feedback_origin == "human" else "synthetic_reward_rl"
            if self.learning_kind != expected:
                raise ValueError("RLHF identity must match verified reward provenance")
        elif self.method in {"sft_env", "grpo_env"}:
            expected = (
                "workflow_supervision" if self.method == "sft_env" else "verifiable_reward_rl"
            )
            if self.learning_kind != expected or not all(
                (self.environment_spec_sha256, self.chat_template_sha256, self.evidence_kind)
            ):
                raise ValueError("Workflow artifacts must retain their task and template identity")
        elif self.learning_kind is not None:
            raise ValueError("Training method and learning kind do not match")
        return self


def binding_for(plan_id: str, spec: dict) -> TrainingBinding:
    """Bind output to a job's full spec without a self-referential manifest digest."""
    return TrainingBinding(
        run_id=plan_id,
        tenant=spec["tenant"],
        contract_sha256=sha(encode({"run_id": plan_id, "spec": spec})),
        method=spec["method"],
        dataset_sha256=spec["dataset_sha256"],
        base_model_sha256=spec["base_model_sha256"],
        max_steps=spec["max_steps"],
        order_balance=spec.get("order_balance"),
    )


def _adapter_snapshot(directory: Path) -> dict:
    directory = plain_path(directory)
    required = {"adapter_config.json", "adapter_model.safetensors"}
    names = {path.name for path in directory.iterdir()}
    if not required <= names or names - required - {"README.md"}:
        raise ValueError("Use one complete LoRA adapter with safetensors weights")
    files = {}
    for name in sorted(names):
        digest, size = regular_digest(directory / name)
        files[name] = {"sha256": digest, "bytes": size}
    body = {"format": "peft-safetensors", "files": files}
    return {**body, "sha256": sha(encode(body))}


def _evidence(report: dict) -> dict:
    if report.get("status") != "completed_pending_evaluation" or report.get("exported") is not True:
        raise ValueError("Only completed optimization with exported weights is a training artifact")
    return TrainingEvidence.model_validate(
        {key: report[key] for key in TrainingEvidence.model_fields if key in report}
    ).model_dump(mode="json")


def _matches(binding: TrainingBinding, training: dict):
    if (
        any(
            training[key] != getattr(binding, key)
            for key in ("method", "dataset_sha256", "base_model_sha256")
        )
        or training.get("order_balance") != binding.order_balance
        or training["steps"] > binding.max_steps
    ):
        raise ValueError("Training evidence does not match the authorized inputs and step limit")


def finalize(directory: Path, binding: TrainingBinding, report: dict) -> dict:
    """Write the completion receipt last. Never replace an existing output receipt."""
    directory = plain_path(directory)
    training = _evidence(report)
    _matches(binding, training)
    body = {
        "schema_version": 1,
        "kind": "reward-model" if training["method"] == "reward" else "causal-lm",
        "state": "requires_evaluation",
        "binding": binding.model_dump(mode="json"),
        "training": training,
        "model": inspect_model(directory / "merged"),
        "adapter": _adapter_snapshot(directory / "adapter"),
    }
    # Reward provenance remains in the hashed model snapshot's reward manifest.
    # Workflow protocol/template metadata remain in the hashed tokenizer files.
    manifest = {**body, "sha256": sha(encode(body))}
    content = encode(manifest) + b"\n"
    if len(content) > MAX_MANIFEST_BYTES:
        raise ValueError("Training artifact manifest exceeds 1 MiB")
    destination = directory / MANIFEST
    fd = os.open(destination, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(content)
            handle.flush()
            os.fsync(handle.fileno())
        directory_fd = os.open(directory, os.O_RDONLY)
        try:
            os.fsync(directory_fd)
        finally:
            os.close(directory_fd)
    except BaseException:
        # A partial receipt must not look complete after an interrupted write.
        destination.unlink(missing_ok=True)
        raise
    return manifest


def _receipt(directory: Path, expected_sha256: str) -> dict:
    if not re.fullmatch(DIGEST, expected_sha256):
        raise ValueError("Use the exact recorded training artifact SHA-256")
    directory = plain_path(directory)
    path = directory / MANIFEST
    # The metadata is small; do not allocate from an unbounded worker-produced file.
    with os.fdopen(os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), "rb") as handle:
        if not stat.S_ISREG(os.fstat(handle.fileno()).st_mode):
            raise ValueError("Training artifact manifest must be a regular file")
        content = handle.read(MAX_MANIFEST_BYTES + 1)
    if len(content) > MAX_MANIFEST_BYTES:
        raise ValueError("Training artifact manifest exceeds 1 MiB")
    manifest = strict_json(content.decode("utf-8"))
    keys = {"schema_version", "kind", "state", "binding", "training", "model", "adapter", "sha256"}
    if not isinstance(manifest, dict) or set(manifest) != keys:
        raise ValueError("Invalid training artifact manifest")
    body = {key: value for key, value in manifest.items() if key != "sha256"}
    if manifest["sha256"] != expected_sha256 or sha(encode(body)) != expected_sha256:
        raise ValueError("Training artifact identity mismatch")
    return manifest


def verify_recommendation(directory: Path, expected_sha256: str) -> dict:
    """Restore a binding from a retained receipt pinned by the recorded recommendation."""
    binding = TrainingBinding.model_validate(_receipt(directory, expected_sha256)["binding"])
    return verify(directory, binding, expected_sha256)


def verify_receipt(directory: Path, binding: TrainingBinding, expected_sha256: str) -> dict:
    """Validate only the bounded receipt. Consumers must still verify files before use."""
    manifest = _receipt(directory, expected_sha256)
    training = TrainingEvidence.model_validate(manifest["training"])
    _matches(binding, training.model_dump(mode="json"))
    if (
        type(manifest["schema_version"]) is not int
        or manifest["schema_version"] != 1
        or manifest["binding"] != binding.model_dump(mode="json")
        or manifest["state"] != "requires_evaluation"
        or manifest["kind"] != ("reward-model" if training.method == "reward" else "causal-lm")
    ):
        raise ValueError("Training artifact does not match the authorized run")
    return manifest


def verify_adapter(directory: Path, binding: TrainingBinding, expected_sha256: str) -> dict:
    """Verify the bound receipt and LoRA files. Merged weights are outside this check."""
    manifest = verify_receipt(directory, binding, expected_sha256)
    if _adapter_snapshot(directory / "adapter") != manifest["adapter"]:
        raise ValueError("Exported adapter files changed")
    return manifest


def verify(directory: Path, binding: TrainingBinding, expected_sha256: str) -> dict:
    """Rehash the model and adapter before a downstream stage uses the full output."""
    manifest = verify_adapter(directory, binding, expected_sha256)
    if inspect_model(directory / "merged") != manifest["model"]:
        raise ValueError("Exported model files changed")
    return manifest
