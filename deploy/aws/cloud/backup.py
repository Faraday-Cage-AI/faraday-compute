"""Isolated copy role. The web function never receives S3 permissions or backup contents."""

import base64
import hashlib
import os
from contextlib import closing

from .access import aws


def handler(event, context):
    if event != {"action": "snapshot"}:
        return {"verified": False}
    s3 = aws("s3")
    target = dict(Bucket=os.environ["RECOVERY"], Key="studio/workspace.zip")
    source = dict(Bucket=os.environ["SOURCE"], Key=os.environ["WORKSPACE"])
    result = s3.get_object(**source)
    with closing(result["Body"]) as stream:
        data = stream.read(24 * 1024**2 + 1)
    if result.get("ServerSideEncryption") != "AES256" or not 0 < len(data) <= 24 * 1024**2:
        return {"verified": False}
    digest = hashlib.sha256(data).digest()
    saved = s3.put_object(
        **target,
        Body=data,
        ServerSideEncryption="AES256",
        ChecksumSHA256=base64.b64encode(digest).decode(),
    )
    version = saved["VersionId"]
    restored = s3.get_object(**target, VersionId=version)
    with closing(restored["Body"]) as stream:
        verified = (
            version != "null"
            and restored.get("ServerSideEncryption") == "AES256"
            and hashlib.sha256(stream.read(len(data) + 1)).digest() == digest
        )
    return {"verified": verified, "source_etag": result["ETag"], "version": version}
