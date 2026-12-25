"""Offline import into an operator-owned PEFT directory. No training or activation."""

import os
import stat
import tempfile
from pathlib import Path

from .lora_layout import FILES, check_layout
from .lora_transfer import BLOCK, Checkpoint
from .model_snapshot import inspect_model, plain_path, regular_digest
from .source_data import encode, sha


def _pair(source, base_digest, expected):
    if {p.name for p in source.iterdir()} != set(FILES):
        raise ValueError("Choose a directory containing only the approved LoRA pair")
    files = {}
    for name in FILES:
        path = plain_path(source / name)
        info = path.stat()
        if (
            not stat.S_ISREG(info.st_mode)
            or info.st_nlink != 1
            or info.st_size > (BLOCK if name == FILES[0] else 16 * 1024**3)
        ):
            raise ValueError("Expected two regular adapter files")
        digest, size = regular_digest(path)
        files[name] = {"sha256": digest, "bytes": size}
    pair = Checkpoint(base_sha256=base_digest, files=files)
    if pair.digest != expected:
        raise ValueError("The adapter or base differs from the reviewed checkpoint")
    return pair


def _copy(source, stage, pair):
    for name, expected in pair.files.items():
        fd = os.open(plain_path(source / name), os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        with os.fdopen(fd, "rb") as reader, (stage / name).open("xb") as out:
            if not stat.S_ISREG(os.fstat(reader.fileno()).st_mode):
                raise ValueError("Adapter file type changed")
            left = expected.bytes
            while left and (part := reader.read(min(BLOCK, left))):
                out.write(part)
                left -= len(part)
            if left or reader.read(1):
                raise ValueError("Adapter size changed")
            out.flush()
            os.fsync(out.fileno())
    # Verify the copy itself before publishing it under the approved identity.
    _pair(stage, pair.base_sha256, pair.digest)


def import_adapter(source: Path, base: Path, into: Path, checkpoint_sha256: str, approve=None):
    """Pin source, full base digest, bytes and private destination to one approval."""
    source, base, into = map(plain_path, (source, base, into))
    info = into.stat()
    if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o077:
        raise ValueError("Choose an existing private destination directory with mode 0700")
    if into.is_relative_to(base) or into.is_relative_to(source):
        raise ValueError("Choose a destination outside the source and base")
    # The operator supplies the checkpoint digest from the trusted Studio or MCP
    # review, never a digest discovered in the drop directory.
    base_digest = inspect_model(base)["sha256"]
    pair = _pair(source, base_digest, checkpoint_sha256)
    # The trusted digest above binds both exact adapter files and the full local
    # base. A historical SageMaker input label cannot select a different base.
    rank, layers = check_layout(base, source, pair, allow_sagemaker_mount=True)
    target = plain_path(into / pair.digest)
    if any(path.is_relative_to(target) for path in (source, base)):
        raise ValueError("Choose a separate destination")
    review = dict(
        source=str(source),
        base=str(base),
        destination=str(target),
        checkpoint_sha256=pair.digest,
        checkpoint=pair.model_dump(),
        bytes=pair.size,
        format="peft-safetensors",
        rank=rank,
        layers=layers,
        permitted_use="copy_for_evaluation",
        starts_compute=False,
    )
    token = sha(encode(review))
    if approve is not None and approve != token:
        raise ValueError("Import changed. Preview again and approve the exact destination.")
    if target.exists():
        _pair(target, base_digest, pair.digest)
        return {**review, "state": "verified"}
    if approve is None:
        return {**review, "state": "preview", "approval_digest": token}
    with tempfile.TemporaryDirectory(prefix=".adapter-", dir=into) as tmp:
        stage = Path(tmp)
        _copy(source, stage, pair)
        if plain_path(target).exists():
            raise ValueError("Destination changed. Check the existing adapter.")
        stage.rename(target)
    return {**review, "state": "imported"}
