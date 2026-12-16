"""Private IAM Invoke transport. No public HTTP listener or function URL."""

import asyncio
import json
import os
import re
import sys

import botocore.session
import httpx
from botocore.config import Config
from mcp.server.streamable_http_manager import StreamableHTTPSessionManager

from .comparison import Comparison, Plan, create_server

_DEFAULT_VERSION = "2025-11-25"
_MAX_BYTES = 65536


def deployed():
    plan = Plan.model_validate_json(os.environ["FARADAY_COMPARISON_PLAN"])
    prefix = os.environ["FARADAY_COMPARISON_PREFIX"]
    if not prefix.endswith(f"/{plan.digest}/"):
        raise ValueError("Mismatched namespace")
    return Comparison(
        botocore.session.get_session().create_client("s3"),
        os.environ["FARADAY_COMPARISON_BUCKET"],
        prefix,
        plan,
    )


async def dispatch(comparison, event):
    rpc = event["rpc"]
    if len(json.dumps(rpc).encode()) > _MAX_BYTES:
        raise ValueError("Oversized request")
    manager = StreamableHTTPSessionManager(
        create_server(comparison), stateless=True, json_response=True
    )
    headers = {
        "accept": "application/json, text/event-stream",
        "mcp-protocol-version": event.get("version", _DEFAULT_VERSION),
    }
    async with (
        manager.run(),
        httpx.AsyncClient(
            transport=httpx.ASGITransport(app=manager.handle_request), base_url="http://127.0.0.1"
        ) as client,
    ):
        response = await client.post("/mcp", json=rpc, headers=headers)
        response.raise_for_status()
        return response.json() if response.content else None


def handler(event, context):
    """AWS Lambda entry point. No event-derived configuration or log messages."""
    try:
        return asyncio.run(dispatch(deployed(), event))
    except Exception:
        return {"error": "Comparison transport unavailable"}


def relay(arn, stream, output):
    """Relay newline-delimited stdio MCP messages to a pinned Lambda version."""
    match = re.fullmatch(
        r"arn:aws:lambda:([a-z0-9-]+):[0-9]{12}:function:[A-Za-z0-9_-]+:[1-9]\d*", arn
    )
    if not match:
        raise ValueError("Expected a versioned Lambda ARN")
    client = botocore.session.get_session().create_client(
        "lambda",
        region_name=match[1],
        config=Config(retries={"total_max_attempts": 1}, connect_timeout=8, read_timeout=35),
    )
    version = _DEFAULT_VERSION
    for line in stream:
        if len(line) > _MAX_BYTES:
            raise ValueError("Oversized request")
        rpc = json.loads(line)
        result = client.invoke(
            FunctionName=arn,
            InvocationType="RequestResponse",
            Payload=json.dumps({"rpc": rpc, "version": version}).encode(),
        )
        if result.get("FunctionError"):
            raise ValueError("Invocation failed")
        response = json.loads(result["Payload"].read())
        if "id" not in rpc:
            continue
        if (
            not isinstance(response, dict)
            or response.get("jsonrpc") != "2.0"
            or response.get("id") != rpc["id"]
        ):
            raise ValueError("Invalid MCP response")
        if rpc.get("method") == "initialize" and "result" in response:
            version = response["result"]["protocolVersion"]
        print(json.dumps(response), file=output, flush=True)


def main():
    try:
        relay(os.environ["FARADAY_MCP_LAMBDA_ARN"], sys.stdin.buffer, sys.stdout)
    except Exception:
        raise SystemExit(
            "Private MCP unavailable. Verify the pinned function and AWS session."
        ) from None
