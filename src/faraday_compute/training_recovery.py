"""Private, opt-in recovery for a single bound SFT worker.

The operator supplies the receipt from a trusted channel. Never accept optimizer
files or their expected digest from an upload, training request or model export.
"""

import os
import stat
import tempfile
from collections.abc import Callable
from dataclasses import dataclass
from importlib.metadata import version
from pathlib import Path
from shutil import copyfileobj

from .connectors import strict_json
from .model_snapshot import plain_path, regular_digest
from .source_data import encode, sha
from .training_artifact import TrainingBinding

_REQUIRED = (
    "adapter_config.json",
    "adapter_model.safetensors",
    "optimizer.pt",
    "scheduler.pt",
    "rng_state.pth",
    "trainer_state.json",
)
_RECEIPT = "recovery.json"


@dataclass(frozen=True)
class Checkpoint:
    directory: Path
    step: int
    sha256: str


@dataclass(frozen=True)
class Recovery:
    """Publish the completed steps synchronously. Keep the last trusted receipt separately."""

    directory: Path
    every_steps: int
    publish: Callable[[Checkpoint], None]
    restore: Checkpoint | None = None
    private_roots: tuple[Path, ...] = ()
    binding_sha256: str | None = None


def validate(plan: Recovery, binding: TrainingBinding | None, output: Path) -> None:
    if binding is None or binding.method != "sft":
        raise ValueError("Recovery requires a bound LoRA SFT run")
    if type(plan.every_steps) is not int or not 0 < plan.every_steps < binding.max_steps:
        raise ValueError("Choose a checkpoint interval shorter than the training run")
    if not callable(plan.publish):
        raise ValueError("Recovery requires a trusted receipt destination")
    target = plain_path(plan.directory)
    model = plain_path(output)
    if target.is_relative_to(model) or model.is_relative_to(target) or target.exists():
        raise ValueError("Choose a new recovery directory outside the model export")
    if plan.binding_sha256 and sha(encode(binding.model_dump(mode="json"))) != plan.binding_sha256:
        raise ValueError("Recovery archive belongs to a different training run")
    for reserved in plan.private_roots:
        root = plain_path(reserved)
        if any(p.is_relative_to(root) or root.is_relative_to(p) for p in (target, model)):
            raise ValueError("Keep retained training state outside the export and worker directory")
    if plan.restore:
        src = plain_path(plan.restore.directory)
        if src.is_relative_to(model) or model.is_relative_to(src) or target.is_relative_to(src):
            raise ValueError("Keep recovery data separate from the model export and new attempt")


def _state_files(scaler: bool) -> tuple[str, ...]:
    return (*_REQUIRED, "scaler.pt") if scaler else _REQUIRED


def recovery_files(*, scaler: bool) -> tuple[str, ...]:
    """The fixed set of files that a private save records, including the manifest."""
    return (*_state_files(scaler), _RECEIPT)


def _files(folder):
    scaler = folder / "scaler.pt"
    return _state_files(scaler.exists() or scaler.is_symlink())


def _check_file(path):
    info = path.lstat()
    if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or not info.st_size:
        raise ValueError("Recovery requires complete, unlinked worker files")


def manifest(folder: Path, step: int, binding: TrainingBinding, runtime: dict) -> bytes:
    folder = plain_path(folder)
    if type(step) is not int or not 0 < step < binding.max_steps:
        raise ValueError("Invalid recovery step")
    files = {}
    for name in _files(folder):
        path = folder / name
        _check_file(path)
        digest, size = regular_digest(path)
        files[name] = {"sha256": digest, "bytes": size}
    if files["trainer_state.json"]["bytes"] > 16 * 1024**2:
        raise ValueError("Trainer state is too large")
    state = strict_json((folder / "trainer_state.json").read_text())
    if (
        not isinstance(state, dict)
        or type(state.get("global_step")) is not int
        or state["global_step"] != step
        or type(state.get("max_steps")) is not int
        or state["max_steps"] != binding.max_steps
    ):
        raise ValueError("Checkpoint cursor does not match the original training steps")
    return encode(
        dict(
            version=1,
            step=step,
            binding=binding.model_dump(mode="json"),
            runtime=runtime,
            files=files,
        )
    )


def publish(plan, step, binding, runtime):
    folder = plain_path(plan.directory / f"checkpoint-{step}")
    body = manifest(folder, step, binding, runtime)
    # A partial save is never a restore point. Publish the receipt last.
    with (folder / _RECEIPT).open("xb") as file:
        file.write(body)
        file.flush()
        os.fsync(file.fileno())
    plan.publish(Checkpoint(folder, step, sha(body)))


def restore(point, target, binding, runtime):
    """Stage only known files. Verify the private copy before Trainer can open any of it."""
    source = plain_path(point.directory)
    marker = source / _RECEIPT
    _check_file(marker)
    if marker.stat().st_size > 65536 or regular_digest(marker)[0] != point.sha256:
        raise ValueError("Recovery receipt does not match the approved checkpoint")
    for name in _files(source):
        src = source / name
        _check_file(src)
        with (
            os.fdopen(os.open(src, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), "rb") as reader,
            (target / name).open("xb") as writer,
        ):
            copyfileobj(reader, writer, length=1024**2)
    if sha(manifest(target, point.step, binding, runtime)) != point.sha256:
        raise ValueError("Recovery files, runtime or training inputs changed")


def train_with_recovery(trainer, binding, plan):
    from transformers import TrainerCallback

    if trainer.args.world_size != 1 or trainer.args.n_gpu > 1:
        raise ValueError("Recovery requires a single training worker")
    runtime = {key: version(key) for key in ("torch", "transformers", "peft", "trl", "accelerate")}
    runtime.update(device=trainer.args.device.type, bf16=trainer.args.bf16, fp16=trainer.args.fp16)

    class PublishCheckpoint(TrainerCallback):
        def on_step_end(self, args, state, control, **kwargs):
            # The last step goes directly to the normal model export.
            control.should_save = (
                state.global_step < state.max_steps and state.global_step % plan.every_steps == 0
            )

        def on_save(self, args, state, control, **kwargs):
            publish(plan, state.global_step, binding, runtime)

    trainer.add_callback(PublishCheckpoint())
    with tempfile.TemporaryDirectory(dir=plan.directory, prefix=".restore-") as staged:
        if plan.restore:
            restore(plan.restore, Path(staged), binding, runtime)
        return trainer.train(resume_from_checkpoint=staged if plan.restore else None)
