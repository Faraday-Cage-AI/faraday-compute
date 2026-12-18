"""Cloud-to-cloud MCP client for a read-only routing check after managed job completion."""

import http.client
import json
import os
import ssl
from contextlib import closing
from datetime import UTC, datetime

import botocore.session
from botocore.auth import SigV4Auth
from botocore.awsrequest import AWSRequest

from .access import aws


def rpc(method, params):
    host = os.environ["DOMAIN"]
    data = json.dumps(dict(jsonrpc="2.0", method=method, id=1, params=params)).encode()
    request = AWSRequest(
        method="POST",
        url=f"https://{host}/mcp",
        data=data,
        headers={
            "Content-Type": "application/json",
            "Accept": "application/json, text/event-stream",
        },
    )
    credentials = botocore.session.get_session().get_credentials().get_frozen_credentials()
    SigV4Auth(credentials, "execute-api", os.environ["AWS_REGION"]).add_auth(request)
    with closing(
        http.client.HTTPSConnection(host, timeout=20, context=ssl.create_default_context())
    ) as connection:
        connection.request("POST", "/mcp", body=data, headers=dict(request.headers))
        reply = connection.getresponse()
        if reply.status != 200:
            raise RuntimeError("MCP access unavailable")
        result = json.loads(reply.read(100000))
        if result.get("id") != 1 or "result" not in result:
            raise RuntimeError("Invalid MCP response")
        return result["result"]


def handler(event, context):
    if event != {"action": "recheck"}:
        raise ValueError("Expected routing check")
    result = rpc("tools/call", dict(name="recommend_compute", arguments={}))["structuredContent"]
    if result["launch_enabled"] is not False or result["synthetic_only"] is not True:
        raise RuntimeError("Unexpected workspace permissions")
    report = dict(checked_at=datetime.now(UTC).isoformat(), **result)
    # Versioned audit copy only. Every request still consults the current study,
    # so a cached quote can never be mistaken for permission to run a job.
    saved = aws("s3").put_object(
        Bucket=os.environ["RECOVERY"],
        Key="routing/latest.json",
        Body=json.dumps(report, sort_keys=True).encode(),
        ContentType="application/json",
        ServerSideEncryption="AES256",
    )
    if not saved.get("VersionId") or saved["VersionId"] == "null":
        raise RuntimeError("Unversioned receipt")
    return {
        "checked": len(result["routes"]),
        "quoted": sum(r["choice"] is not None for r in result["routes"]),
        "launch_enabled": False,
    }
