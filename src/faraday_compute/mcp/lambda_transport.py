"""Private IAM Invoke transport. No public HTTP listener or function URL."""

import asyncio
import json
import os
import re
import sys
import time

import botocore.session
import httpx
from botocore.config import Config
from botocore.exceptions import (
    BotoCoreError,
    ClientError,
    CredentialRetrievalError,
    LoginError,
    NoCredentialsError,
    PartialCredentialsError,
    ProfileNotFound,
    SSOError,
    TokenRetrievalError,
)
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
        botocore.session.get_session().create_client(
            "s3",
            config=Config(retries={"total_max_attempts": 2}, connect_timeout=2, read_timeout=4),
        ),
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
    for line in _lines(stream):
        rpc = None
        try:
            if len(line) > _MAX_BYTES:
                raise ValueError
            rpc = json.loads(line)
        except (ValueError, RecursionError):
            _error(output, None, -32700, "Invalid or oversized JSON.")
            continue
        if (
            not isinstance(rpc, dict)
            or rpc.get("jsonrpc") != "2.0"
            or not isinstance(rpc.get("method"), str)
            or ("id" in rpc and type(rpc["id"]) not in (str, int))
        ):
            _error(output, None, -32600, "Invalid MCP request.")
            continue
        try:
            body = json.dumps({"rpc": rpc, "version": version}, allow_nan=False).encode()
            response = _invoke(client, arn, body, rpc)
            if "id" not in rpc:
                continue
            if rpc["method"] == "initialize" and "result" in response:
                version = response["result"]["protocolVersion"]
            print(json.dumps(response, allow_nan=False), file=output, flush=True)
        except (
            BotoCoreError,
            ClientError,
            ValueError,
            KeyError,
            TypeError,
            RecursionError,
            OSError,
        ) as exc:
            if "id" in rpc:
                hint = _aws_hint(exc)
                if _read_only(rpc):
                    message = hint or "Comparison read failed. Reconnect and retry this read."
                else:
                    message = "Request unconfirmed. Check comparison_health before retrying."
                    if hint:
                        message = f"{hint} {message}"
                _error(output, rpc["id"], -32000, message)


def _lines(stream):
    if not hasattr(stream, "readline"):
        yield from stream
        return
    while line := stream.readline(_MAX_BYTES + 1):
        if len(line) > _MAX_BYTES:
            while line and not line.endswith(b"\n"):
                line = stream.readline(_MAX_BYTES + 1)
            yield b""
        else:
            yield line


def _error(output, request_id, code, message):
    print(
        json.dumps(
            {"jsonrpc": "2.0", "id": request_id, "error": {"code": code, "message": message}}
        ),
        file=output,
        flush=True,
    )


def _aws_hint(exc):
    # Never forward an SDK message, profile name, request ID or Lambda ARN.
    code = None
    if isinstance(exc, ClientError):
        error = exc.response.get("Error")
        if isinstance(error, dict) and isinstance(error.get("Code"), str):
            code = error["Code"]
    if isinstance(exc, (SSOError, TokenRetrievalError, LoginError)) or code in {
        "ExpiredToken",
        "ExpiredTokenException",
        "InvalidClientTokenId",
        "UnrecognizedClientException",
    }:
        return "Refresh the configured AWS sign-in, then reconnect the comparison client."
    if isinstance(
        exc,
        (NoCredentialsError, PartialCredentialsError, CredentialRetrievalError, ProfileNotFound),
    ):
        return "AWS credentials unavailable. Check the configured profile and reconnect."
    if code in {"AccessDenied", "AccessDeniedException"}:
        return "AWS denied the request. Check permission to invoke the pinned Lambda version."
    if code == "ResourceNotFoundException":
        return "Comparison service unavailable. Check the pinned Lambda version and region."
    return None


def _read_only(rpc):
    params = rpc.get("params")
    return rpc["method"] in {"tools/list", "initialize", "ping"} or (
        rpc["method"] == "tools/call"
        and isinstance(params, dict)
        and params.get("name") in {"quote_comparison", "comparison_status", "comparison_health"}
    )


def _invoke(client, arn, body, rpc):
    for attempt in range(2):
        try:
            result = client.invoke(FunctionName=arn, InvocationType="RequestResponse", Payload=body)
            if result.get("FunctionError"):
                raise ValueError("Invocation failed")
            response = json.loads(result["Payload"].read())
            break
        except (BotoCoreError, ClientError, OSError) as exc:
            if not _read_only(rpc) or attempt or _aws_hint(exc):
                raise
            time.sleep(0.25)
    if "id" in rpc and (
        not isinstance(response, dict)
        or response.get("jsonrpc") != "2.0"
        or response.get("id") != rpc["id"]
        or ("result" in response) == ("error" in response)
    ):
        raise ValueError("Invalid MCP response")
    return response


def main():
    try:
        relay(os.environ["FARADAY_MCP_LAMBDA_ARN"], sys.stdin.buffer, sys.stdout)
    except Exception as exc:
        raise SystemExit(
            _aws_hint(exc) or "Private MCP unavailable. Verify the pinned function and AWS session."
        ) from None
