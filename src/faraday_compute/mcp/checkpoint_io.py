"""Stream an approved LoRA pair to a private, pinned SFTP drop. No shell or agent."""

import asyncio
import hashlib
from collections.abc import AsyncIterator, Awaitable, Callable
from pathlib import Path, PurePosixPath
from uuid import uuid4

import asyncssh
from pydantic import Field, model_validator

from ..learning_models import Contract, Digest, Name
from ..source_data import encode, sha

FILES = ("adapter_config.json", "adapter_model.safetensors")
BLOCK = 1024 * 1024
Reader = Callable[[str], AsyncIterator[bytes]]


class Store(Contract):
    source: Name
    host: str = Field(pattern=r"^[a-zA-Z0-9][a-zA-Z0-9.-]{0,252}$")
    port: int = Field(default=22, strict=True, ge=1, le=65535)
    user: str = Field(pattern=r"^[a-zA-Z0-9_][a-zA-Z0-9_.-]{0,63}$")
    key_file: Path
    known_hosts: Path
    root: str = Field(pattern=r"^(/[a-zA-Z0-9_-][a-zA-Z0-9_.-]*)+$", max_length=1024)
    bases: list[Digest] = Field(min_length=1, max_length=256)
    max_bytes: int = Field(strict=True, ge=1, le=16 * 1024**3)

    @model_validator(mode="after")
    def paths(self):
        if not self.key_file.is_absolute() or not self.known_hosts.is_absolute():
            raise ValueError("Set absolute host paths for the SSH identity and host keys")
        return self


class File(Contract):
    sha256: Digest
    bytes: int = Field(strict=True, gt=0)


class Checkpoint(Contract):
    base_sha256: Digest
    files: dict[str, File]

    @model_validator(mode="after")
    def pair(self):
        if set(self.files) != set(FILES) or self.files[FILES[0]].bytes > BLOCK:
            raise ValueError("Require a LoRA config and safetensors pair")
        return self

    @property
    def digest(self):
        return sha(encode(self.model_dump()))

    @property
    def size(self):
        return sum(file.bytes for file in self.files.values())

    def check(self, store):
        if self.base_sha256 not in store.bases or self.size > store.max_bytes:
            raise ValueError("Base or size outside the checkpoint destination policy")


async def _verified(blocks, expected, writer=None):
    digest = hashlib.sha256()
    size = 0
    async for block in blocks:
        size += len(block)
        if size > expected.bytes:
            raise ValueError("Checkpoint length exceeded")
        digest.update(block)
        if writer:
            await writer.write(block)
    if size != expected.bytes or digest.hexdigest() != expected.sha256:
        raise ValueError("Checkpoint content mismatch")


async def _blocks(stream):
    while block := await stream.read(BLOCK):
        yield block


async def _verify(sftp, path, checkpoint):
    if (await sftp.lstat(path)).type != asyncssh.FILEXFER_TYPE_DIRECTORY:
        raise ValueError("Missing checkpoint directory")
    if set(await sftp.listdir(path)) - {".", ".."} != set(FILES):
        raise ValueError("Unexpected checkpoint contents")
    for name in FILES:
        attrs = await sftp.lstat(path / name)
        expected = checkpoint.files[name]
        if attrs.type != asyncssh.FILEXFER_TYPE_REGULAR or attrs.size != expected.bytes:
            raise ValueError("Unexpected checkpoint file")
        async with sftp.open(path / name, "rb") as stream:
            await _verified(_blocks(stream), expected)


async def _stage(sftp, store, checkpoint, read, authorize):
    root = PurePosixPath(store.root)
    if await sftp.realpath(root) != str(root):
        raise ValueError("Checkpoint root must be canonical")
    attrs = await sftp.lstat(root)
    if attrs.type != asyncssh.FILEXFER_TYPE_DIRECTORY or attrs.permissions & 0o077:
        raise ValueError("Use a private checkpoint root")
    final = root / checkpoint.digest
    if await sftp.lexists(final):
        await _verify(sftp, final, checkpoint)
        await authorize()
        return "verified"
    if read is None:
        return "missing"

    tmp = root / (".partial-" + uuid4().hex)
    await sftp.mkdir(tmp, asyncssh.SFTPAttrs(permissions=0o700))
    try:
        for name in FILES:
            async with sftp.open(tmp / name, "xb", asyncssh.SFTPAttrs(permissions=0o600)) as out:
                await _verified(read(name), checkpoint.files[name], out)
        await _verify(sftp, tmp, checkpoint)
        await authorize()
        # SFTP standard rename (no overwrite). Never replace an earlier copy.
        await sftp.rename(tmp, final)
    except BaseException:
        await sftp.rmtree(tmp, ignore_errors=True)
        raise
    return "copied"


async def transfer(
    store: Store,
    checkpoint: Checkpoint,
    read: Reader | None,
    authorize: Callable[[], Awaitable[None]],
):
    """With no reader this checks the existing destination without writing any bytes."""
    checkpoint.check(store)
    await authorize()
    async with asyncio.timeout(1800):
        async with (
            asyncssh.connect(
                store.host,
                port=store.port,
                username=store.user,
                config=None,
                known_hosts=str(store.known_hosts),
                client_keys=[str(store.key_file)],
                agent_path=None,
                agent_forwarding=False,
                password_auth=False,
                kbdint_auth=False,
                connect_timeout=20,
            ) as connection,
            connection.start_sftp_client() as sftp,
        ):
            return await _stage(sftp, store, checkpoint, read, authorize)
