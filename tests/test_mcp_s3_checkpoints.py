"""Exercise the same approval boundary and byte checks with an in-memory S3 client."""

import asyncio
import base64
import hashlib
import io
import json

import pytest
from botocore.exceptions import ClientError
from pydantic import ValidationError

from faraday_compute.mcp import checkpoint_s3, checkpoints, compute
from faraday_compute.mcp.checkpoint_io import FILES, Checkpoint
from faraday_compute.mcp.checkpoint_s3 import S3Store, transfer_s3
from faraday_compute.source_data import encode, sha

PAYLOAD = {name: name.encode() for name in FILES}
CHECKPOINT = Checkpoint(
    base_sha256="a" * 64,
    files={k: {"sha256": sha(v), "bytes": len(v)} for k, v in PAYLOAD.items()},
)
STORE = S3Store(
    source="default",
    kind="s3",
    bucket="private-adapters",
    prefix="tenant-x/checkpoints",
    region="us-east-1",
    owner="012345678901",
    bases=["a" * 64],
    max_bytes=4096,
)


class Storage:
    def __init__(self):
        self.objects = {}
        self.private = True
        self.writes = []
        self.closed = False
        self.encryption = "AES256"

    def close(self):
        self.closed = True

    def guard(self, args):
        assert args["Bucket"] == STORE.bucket and args["ExpectedBucketOwner"] == STORE.owner

    def get_public_access_block(self, **args):
        self.guard(args)
        return {
            "PublicAccessBlockConfiguration": {
                "BlockPublicPolicy": self.private,
                "BlockPublicAcls": True,
                "IgnorePublicAcls": True,
                "RestrictPublicBuckets": True,
            }
        }

    def get_object(self, Key, **args):
        self.guard(args)
        if Key not in self.objects:
            raise ClientError({"Error": {"Code": "NoSuchKey"}}, "GetObject")
        return {
            "ContentLength": len(self.objects[Key]),
            "Body": io.BytesIO(self.objects[Key]),
            "ServerSideEncryption": self.encryption,
        }

    def put_object(self, Key, Body, **args):
        self.guard(args)
        assert args["ServerSideEncryption"] == "AES256" and args["IfNoneMatch"] == "*"
        assert Key not in self.objects
        payload = Body if isinstance(Body, bytes) else Body.read()
        assert len(payload) == args["ContentLength"]
        assert base64.b64decode(args["ChecksumSHA256"]) == hashlib.sha256(payload).digest()
        self.objects[Key] = payload
        self.writes.append(Key)


@pytest.fixture
def storage(monkeypatch):
    service = Storage()
    monkeypatch.setattr(checkpoint_s3, "_client", lambda store: service)
    return service


async def read(name):
    yield PAYLOAD[name][:3]
    yield PAYLOAD[name][3:]


async def allow():
    pass


def test_publish_once_verify_and_detect_corruption(storage):
    def send(reader=read):
        return asyncio.run(transfer_s3(STORE, CHECKPOINT, reader, allow))

    assert send(None) == "missing"
    assert not storage.writes
    assert send() == "copied"
    assert send(None) == send() == "verified"
    root = f"{STORE.prefix}/{CHECKPOINT.digest}"
    assert storage.writes == [f"{root}/adapter/{k}" for k in FILES] + [f"{root}/ready.json"]
    assert storage.objects[storage.writes[-1]] == encode(CHECKPOINT.model_dump())
    assert storage.closed
    storage.encryption = "none"
    with pytest.raises(ValueError):
        send(None)
    storage.encryption = "AES256"
    first = storage.writes[0]
    storage.objects[first] = b"a" * len(storage.objects[first])
    with pytest.raises(ValueError):
        send(None)
    del storage.objects[first]
    with pytest.raises(ValueError):
        send()
    assert len(storage.writes) == 3


def test_interrupted_publication_and_resume(storage):
    async def revoke():
        if len(storage.writes) == 2:
            raise PermissionError

    async def broken(name):
        yield PAYLOAD[name] if name == FILES[0] else b"wrong"

    with pytest.raises(ValueError):
        asyncio.run(transfer_s3(STORE, CHECKPOINT, broken, allow))
    assert len(storage.writes) == 1
    assert asyncio.run(transfer_s3(STORE, CHECKPOINT, None, allow)) == "missing"
    with pytest.raises(PermissionError):
        asyncio.run(transfer_s3(STORE, CHECKPOINT, read, revoke))
    assert len(storage.writes) == 2
    assert asyncio.run(transfer_s3(STORE, CHECKPOINT, read, allow)) == "copied"
    assert len(storage.writes) == 3


def test_s3_operator_routing_and_denials(storage, monkeypatch):
    config = compute.Connections.model_validate(
        {"tenant": "demo", "targets": {}, "checkpoint_stores": {"east": STORE.model_dump()}}
    )
    store = config.checkpoint_stores["east"]
    assert store == STORE
    storage.private = False
    with pytest.raises(ValueError):
        asyncio.run(transfer_s3(store, CHECKPOINT, read, allow))
    assert not storage.writes
    for change in [
        {"prefix": "tmp/../elsewhere"},
        {"bucket": "https://fake.com"},
        {"owner": "1"},
        {"region": "us-east-1:1"},
        {"kind": "http"},
        {"token": "abc"},
    ]:
        with pytest.raises(ValidationError):
            S3Store.model_validate(STORE.model_dump() | change)
    with pytest.raises(ValueError):
        asyncio.run(transfer_s3(store.model_copy(update={"max_bytes": 1}), CHECKPOINT, read, allow))

    async def inspect(op, args, *, for_copy):
        assert not for_copy
        return store, CHECKPOINT, {"artifact_sha256": "b" * 64}

    class Op:
        async def check_session(self):
            pass

    monkeypatch.setattr(checkpoints, "_inspect", inspect)
    monkeypatch.setattr(
        checkpoints, "_source_digest", lambda op, args: asyncio.sleep(0, result="b" * 64)
    )
    storage.private = True
    result = asyncio.run(checkpoints.checkpoint_status(Op(), object()))
    assert result["state"] == "missing"
    assert STORE.bucket not in json.dumps(result)


def test_cancel_drains_blocked_upload_before_closing_resources(storage, monkeypatch):
    import threading

    active = threading.Event()
    unblock = threading.Event()
    put = storage.put_object
    seen = []

    def wait_for_cancel(**args):
        active.set()
        assert unblock.wait(timeout=10)
        seen.append((storage.closed, args["Body"].closed))
        put(**args)

    monkeypatch.setattr(storage, "put_object", wait_for_cancel)

    async def interrupt():
        task = asyncio.create_task(transfer_s3(STORE, CHECKPOINT, read, allow))
        try:
            assert await asyncio.to_thread(active.wait, 5)
            for _ in range(2):
                task.cancel()
                await asyncio.sleep(0)
            assert not storage.closed
            assert not task.done()
        finally:
            unblock.set()
        with pytest.raises(asyncio.CancelledError):
            await task

    asyncio.run(interrupt())
    assert seen == [(False, False)]
    assert storage.closed
    assert len(storage.writes) == 1
    assert not any(key.endswith("/ready.json") for key in storage.writes)
