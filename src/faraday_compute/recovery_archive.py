"""Private, operator-owned LoRA SFT saves on persistent POSIX storage.

The receipt directory is a trust boundary. Supply both directories and the
approved training binding outside the user request. Never import a receipt
from a model, dataset, upload or untrusted worker.
"""

import errno
import os
import stat
import tempfile
from datetime import UTC, datetime
from pathlib import Path

from pydantic import AwareDatetime, Field

from .connectors import strict_json
from .model_snapshot import plain_path
from .models import StrictModel
from .source_data import encode, sha
from .training_artifact import DIGEST, TrainingBinding
from .training_recovery import Checkpoint, Recovery, manifest, recovery_files, restore


class SavedStep(StrictModel):
    """A retention receipt. No paths, hyperparameters, examples or optimizer state."""

    run_id: str = Field(pattern=r"^[a-f0-9]{32}$")
    contract_sha256: str = Field(pattern=DIGEST)
    step: int = Field(strict=True, gt=0)
    sha256: str = Field(pattern=DIGEST)
    bytes: int = Field(strict=True, gt=0)
    saved_at: AwareDatetime


def _sync(path):
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def _private(path, create):
    path = plain_path(path)
    if create:
        try:
            path.mkdir(mode=0o700)
        except FileExistsError:
            pass
        _sync(path.parent)
    elif not path.exists():
        return path
    info = path.lstat()
    if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o077:
        raise ValueError("Use a private operator-owned directory")
    return path


def _publish_directory(path, write):
    """Make an entire directory visible in one rename. An existing save wins a race."""
    with tempfile.TemporaryDirectory(dir=path.parent, prefix=".partial-") as tmp:
        stage = Path(tmp)
        write(stage)
        for file in stage.iterdir():
            _sync(file)
        _sync(stage)
        try:
            stage.rename(path)
        except OSError as error:
            if error.errno not in (errno.EEXIST, errno.ENOTEMPTY):
                raise
            _sync(path.parent)
            return False
        _sync(path.parent)
        return True


def _read(file):
    with os.fdopen(os.open(file, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), "rb") as handle:
        info = os.fstat(handle.fileno())
        if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or not 0 < info.st_size <= 65536:
            raise ValueError("Invalid private training receipt")
        return handle.read(65537)


class RecoveryArchive:
    """Retain complete copies and expose only steps with an independent committed receipt."""

    def __init__(self, storage: Path, receipts: Path, binding: TrainingBinding):
        if binding.method != "sft":
            raise ValueError("Private recovery requires a bound LoRA SFT run")
        self._binding = TrainingBinding.model_validate(binding.model_dump(mode="json"))
        self.roots = (plain_path(storage), plain_path(receipts))
        a, b = self.roots
        if a.is_relative_to(b) or b.is_relative_to(a):
            raise ValueError("Keep recovery files and trusted receipts in separate directories")
        self.namespace = sha(encode(self._binding.model_dump(mode="json")))

    def _folder(self, index, *, create=False):
        root = _private(self.roots[index], create)
        return _private(root / self.namespace, create)

    def _entry(self, step, *, create=False):
        if type(step) is not int or not 0 < step < self._binding.max_steps:
            raise ValueError("Invalid saved training step")
        return plain_path(self._folder(1, create=create) / f"step-{step}")

    def receipt(self, step):
        entry = self._entry(step)
        saved = SavedStep.model_validate_json(_read(entry / "step.json"), strict=True)
        if (
            saved.run_id != self._binding.run_id
            or saved.contract_sha256 != self._binding.contract_sha256
            or saved.step != step
        ):
            raise ValueError("Saved training step does not match this run")
        return saved

    def steps(self) -> list[SavedStep]:
        """List receipt metadata only. Selection rechecks all retained bytes."""
        return self.receipts()

    def receipts(self, *, before: int | None = None, limit: int | None = None) -> list[SavedStep]:
        folder = self._folder(1)
        if not folder.exists():
            return []
        steps = []
        for item in folder.iterdir():
            if not item.name.startswith("step-"):
                continue
            step = int(item.name[5:])
            if item.name != f"step-{step}" or not 0 < step < self._binding.max_steps:
                raise ValueError("Unexpected recovery entry")
            if before is None or step < before:
                steps.append(step)
        return [self.receipt(step) for step in sorted(steps, reverse=True)[:limit]]

    def _metadata(self, point):
        src = plain_path(point.directory)
        body = _read(src / "recovery.json")
        if sha(body) != point.sha256:
            raise ValueError("Private recovery receipt changed")
        metadata = strict_json(body.decode())
        if not isinstance(metadata, dict) or not isinstance(metadata.get("runtime"), dict):
            raise ValueError("Invalid recovery metadata")
        return body, metadata["runtime"]

    def _verified_size(self, point):
        body, runtime = self._metadata(point)
        if manifest(point.directory, point.step, self._binding, runtime) != body:
            raise ValueError("Private recovery bytes or training contract changed")
        return self._size(body)

    @staticmethod
    def _size(body):
        return len(body) + sum(f["bytes"] for f in strict_json(body.decode())["files"].values())

    def inventory(self, saved: SavedStep) -> tuple[str, ...]:
        """Check recorded file names and sizes. Only select() verifies the payload hashes."""
        folder = self._folder(0) / saved.sha256
        body, _ = self._metadata(Checkpoint(folder, saved.step, saved.sha256))
        data = strict_json(body.decode())
        files = data["files"]
        names = recovery_files(scaler="scaler.pt" in files)
        if (
            data["binding"] != self._binding.model_dump(mode="json")
            or data["step"] != saved.step
            or not isinstance(files, dict)
            or set(files) != set(names[:-1])
            or {f.name for f in folder.iterdir()} != set(names)
            or self._size(body) != saved.bytes
        ):
            raise ValueError("Private save inventory changed")
        for name in names[:-1]:
            stat_info = (folder / name).lstat()
            if (
                not stat.S_ISREG(stat_info.st_mode)
                or stat_info.st_nlink != 1
                or stat_info.st_size != files[name]["bytes"]
            ):
                raise ValueError("Private save files changed")
        return names

    def select(self, step: int) -> Checkpoint:
        saved = self.receipt(step)
        point = Checkpoint(self._folder(0) / saved.sha256, step, saved.sha256)
        if self._verified_size(point) != saved.bytes:
            raise ValueError("Retained training state has an unexpected size")
        return point

    def retain(self, point: Checkpoint) -> SavedStep:
        """Only call synchronously from an approved worker's private publish callback."""
        src = plain_path(point.directory)
        if any(src.is_relative_to(r) or r.is_relative_to(src) for r in self.roots):
            raise ValueError("Keep the worker directory separate from private recovery storage")
        entry = self._entry(point.step, create=True)
        if entry.exists():
            _sync(entry.parent)
            if self.select(point.step).sha256 != point.sha256:
                raise ValueError("A different checkpoint already exists for this step")
            return self.receipt(point.step)
        body, runtime = self._metadata(point)
        target = plain_path(self._folder(0, create=True) / sha(body))

        def copy_state(stage):
            # restore checks the copied bytes against this run before we publish.
            restore(point, stage, self._binding, runtime)
            (stage / "recovery.json").write_bytes(body)

        if target.exists() or not _publish_directory(target, copy_state):
            # Another writer won the race or a previous attempt missed its receipt.
            _sync(target.parent)
            size = self._verified_size(Checkpoint(target, point.step, point.sha256))
        else:
            size = self._size(body)
        record = SavedStep(
            run_id=self._binding.run_id,
            contract_sha256=self._binding.contract_sha256,
            step=point.step,
            sha256=point.sha256,
            bytes=size,
            saved_at=datetime.now(UTC),
        )
        _publish_directory(
            entry, lambda stage: (stage / "step.json").write_text(record.model_dump_json())
        )
        result = self.receipt(point.step)
        if result.sha256 != point.sha256:
            raise ValueError("A different checkpoint already exists for this step")
        return result

    def plan(
        self, directory: Path, every_steps: int, *, resume_step: int | None = None
    ) -> Recovery:
        # Reject bad mounts before spending any time on training. The first save
        # creates the private roots, never the mounts themselves.
        for index, root in enumerate(self.roots):
            if not root.parent.is_dir():
                raise ValueError("Mount the private recovery storage before training")
            self._folder(index)
        return Recovery(
            directory,
            every_steps,
            self.retain,
            self.select(resume_step) if resume_step is not None else None,
            private_roots=self.roots,
            binding_sha256=self.namespace,
        )
