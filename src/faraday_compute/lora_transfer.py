"""An adapter identity binds only the approved base and the two portable files."""

from typing import Literal

from pydantic import Field, model_validator

from .learning_models import Contract, Digest, Name
from .lora_layout import FILES, check_layout
from .managed_files import ManagedFiles
from .source_data import encode, sha
from .store import Conflict

BLOCK = 1024 * 1024


class File(Contract):
    sha256: Digest
    bytes: int = Field(strict=True, gt=0)


class Checkpoint(Contract):
    base_sha256: Digest
    files: dict[str, File]

    @model_validator(mode="after")
    def pair(self):
        if (
            set(self.files) != set(FILES)
            or self.files[FILES[0]].bytes > BLOCK
            or self.size > 16 * 1024**3
        ):
            raise ValueError("Require a LoRA config and safetensors pair")
        return self

    @property
    def digest(self):
        return sha(encode(self.model_dump()))

    @property
    def size(self):
        return sum(file.bytes for file in self.files.values())

    def destination_blockers(self, store) -> list[str]:
        blockers = []
        if self.base_sha256 not in store.bases:
            blockers.append("base_not_approved")
        if self.size > store.max_bytes:
            blockers.append("size_limit_exceeded")
        return blockers

    def check(self, store):
        if self.destination_blockers(store):
            raise ValueError("Base or size outside the checkpoint destination policy")


class AdapterReview(Contract):
    run_id: str = Field(pattern="^[0-9a-f]{32}$")
    tenant: Name
    artifact_sha256: Digest
    checkpoint: Checkpoint
    checkpoint_sha256: Digest
    format: Literal["peft-safetensors"] = "peft-safetensors"
    rank: int = Field(strict=True, ge=1, le=128)
    layers: int = Field(strict=True, ge=1)
    evidence_kind: Literal["synthetic"] = "synthetic"
    permitted_use: Literal["copy_for_evaluation"] = "copy_for_evaluation"
    starts_compute: Literal[False] = False
    manifest: dict | None = None

    @model_validator(mode="after")
    def validate_identity(self):
        if self.checkpoint.digest != self.checkpoint_sha256:
            raise ValueError("Checkpoint manifest changed")
        return self


def review_adapter(runs, identifier, *, include_manifest=False):
    """Review a synthetic export without reading the merged model or private state."""
    artifact, directory = runs.export_adapter(identifier)
    run = runs.journal.get(identifier)
    profile = runs.artifact_access(run)
    binding = artifact["binding"]
    if (
        artifact["adapter"]["format"] != "peft-safetensors"
        or run["model"]["sha256"] != binding["base_model_sha256"]
        or binding["run_id"] != identifier
        or binding["tenant"] != runs.settings.tenant
    ):
        raise Conflict("The checkpoint no longer matches the source run.")
    pair = Checkpoint(
        base_sha256=binding["base_model_sha256"],
        files={name: artifact["adapter"]["files"][name] for name in FILES},
    )
    base = ManagedFiles(runs.settings, profile).starting_folder(run)
    rank, layers = check_layout(
        base,
        directory,
        pair,
        rank=run["request"]["recipe"]["lora_rank"],
        allow_sagemaker_mount=profile.compute.backend == "aws-sagemaker",
    )
    current = runs.journal.get(identifier)
    runs.artifact_access(current)
    if (
        current["result"]["artifact"]["sha256"] != artifact["sha256"]
        or current["result"].get("evaluation", {}).get("gate_passed") is not True
    ):
        raise Conflict("The checkpoint changed. Review the run again.")
    return AdapterReview(
        run_id=identifier,
        tenant=runs.settings.tenant,
        artifact_sha256=artifact["sha256"],
        checkpoint=pair,
        checkpoint_sha256=pair.digest,
        rank=rank,
        layers=layers,
        manifest=artifact if include_manifest else None,
    )
