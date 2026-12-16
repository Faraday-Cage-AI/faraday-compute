"""Private S3 handoff. Publish the ready manifest last and never overwrite objects."""

import asyncio
import base64
import hashlib
import tempfile
from contextlib import closing
from typing import Literal

import botocore.session
from botocore.config import Config
from botocore.exceptions import ClientError
from pydantic import Field, field_validator

from ..learning_models import Contract, Digest, Name
from ..source_data import encode
from .checkpoint_io import BLOCK, FILES, File, _verified


class S3Store(Contract):
    source: Name
    kind: Literal["s3"]
    bucket: str = Field(pattern=r"^[a-z0-9][a-z0-9-]{1,61}[a-z0-9]$")
    region: str = Field(pattern=r"^[a-z]{2}(-[a-z]+){1,3}-[0-9]$")
    owner: str = Field(pattern=r"^[0-9]{12}$")
    prefix: str = Field(pattern=r"^[a-zA-Z0-9_-][a-zA-Z0-9_./-]{0,479}$")
    bases: list[Digest] = Field(min_length=1, max_length=256)
    max_bytes: int = Field(strict=True, ge=1, le=4 * 1024**3)

    @field_validator("prefix")
    @classmethod
    def path(cls, value):
        if set(value.split("/")) & {"", ".", ".."}:
            raise ValueError("Choose a dedicated checkpoint prefix")
        return value


async def _call(func, *args, **kwargs):
    """Drain blocking calls before the caller closes the file and S3 client."""
    task = asyncio.create_task(asyncio.to_thread(func, *args, **kwargs))
    try:
        return await asyncio.shield(task)
    except asyncio.CancelledError:
        # Cancellation cannot interrupt a synchronous SDK call. Even a second
        # cancellation must leave both resources open until the thread returns.
        while not task.done():
            try:
                await asyncio.wait({task})
            except asyncio.CancelledError:
                continue
        if not task.cancelled() and task.exception() is None and func is _client:
            task.result().close()
        raise


def _client(store):
    return botocore.session.Session().create_client(
        "s3",
        region_name=store.region,
        config=Config(
            ignore_configured_endpoint_urls=True,
            connect_timeout=10,
            read_timeout=60,
            retries={"total_max_attempts": 2},
        ),
    )


def _exists(client, address, file):
    try:
        response = client.get_object(**address)
    except ClientError as exc:
        if exc.response["Error"]["Code"] == "NoSuchKey":
            return False
        raise
    with closing(response["Body"]) as body:
        if (
            response["ContentLength"] != file.bytes
            or response.get("ServerSideEncryption") != "AES256"
        ):
            raise ValueError("Invalid checkpoint object")
        digest = hashlib.sha256()
        size = 0
        while block := body.read(BLOCK):
            size += len(block)
            if size > file.bytes:
                raise ValueError("Oversized checkpoint object")
            digest.update(block)
        if size != file.bytes or digest.hexdigest() != file.sha256:
            raise ValueError("Checkpoint object mismatch")
    return True


def _write(client, address, file, body):
    client.put_object(
        **address,
        Body=body,
        ContentLength=file.bytes,
        IfNoneMatch="*",
        ChecksumSHA256=base64.b64encode(bytes.fromhex(file.sha256)).decode(),
        ServerSideEncryption="AES256",
    )
    if not _exists(client, address, file):
        raise ValueError("Checkpoint readback failed")


class _Sink:
    def __init__(self, stream):
        self.stream = stream

    async def write(self, block):
        await _call(self.stream.write, block)


async def _publish(client, store, checkpoint, read, authorize):
    scope = {"Bucket": store.bucket, "ExpectedBucketOwner": store.owner}
    block = await _call(client.get_public_access_block, **scope)
    config = block["PublicAccessBlockConfiguration"]
    required = ("BlockPublicAcls", "BlockPublicPolicy", "IgnorePublicAcls", "RestrictPublicBuckets")
    if not all(config.get(key) is True for key in required):
        raise ValueError("S3 public access must be blocked")
    root = f"{store.prefix}/{checkpoint.digest}"
    ready = {**scope, "Key": f"{root}/ready.json"}
    data = encode(checkpoint.model_dump())
    manifest = File(sha256=checkpoint.digest, bytes=len(data))
    published = await _call(_exists, client, ready, manifest)
    if not published and read is None:
        return "missing"

    for name in FILES:
        address = {**scope, "Key": f"{root}/adapter/{name}"}
        file = checkpoint.files[name]
        if await _call(_exists, client, address, file):
            continue
        if published:
            raise ValueError("Published checkpoint is incomplete")
        # A retry can reuse verified files left by an interrupted transfer.
        with tempfile.TemporaryFile() as stream:
            await _verified(read(name), file, _Sink(stream))
            stream.seek(0)
            await authorize()
            await _call(_write, client, address, file, stream)
    await authorize()
    if published:
        return "verified"
    await _call(_write, client, ready, manifest, data)
    return "copied"


async def transfer_s3(store, checkpoint, read, authorize):
    checkpoint.check(store)
    await authorize()
    async with asyncio.timeout(1800):
        with closing(await _call(_client, store)) as client:
            return await _publish(client, store, checkpoint, read, authorize)
