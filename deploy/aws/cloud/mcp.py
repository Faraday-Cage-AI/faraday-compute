"""Stateless Streamable HTTP for the approved, SigV4-signed cloud operator role."""

import json
import os
import re

from .gateway import error, response, roster

VERSIONS = ("2025-11-25", "2025-06-18", "2025-03-26")
TOOLS = {
    "list_compute_targets": "Read cloud connections and the launch gate for this workspace.",
    "list_training_history": "List synthetic training presets and their run status.",
}


def serve(context, headers, body):
    iam = context.get("authorizer", {}).get("iam", {})
    role = os.environ["MCP_ROLE"]
    if (
        context.get("routeKey") != "POST /mcp"
        or context["http"]["method"] != "POST"
        or not re.fullmatch(re.escape(role) + r"/[\w+=,.@-]{1,64}", iam.get("userArn", ""))
        or "origin" in headers
    ):
        return error(403)
    if headers.get("content-type", "").split(";")[0] != "application/json":
        return error(415)
    if headers.get("mcp-protocol-version", VERSIONS[0]) not in VERSIONS or len(body) > 16384:
        return error(400)
    try:
        data = json.loads(body)
    except (ValueError, RecursionError):
        return error(400)
    if not isinstance(data, dict) or data.get("jsonrpc") != "2.0":
        return error(400)
    if "id" not in data:
        return (
            response(202)
            if str(data.get("method", "")).startswith("notifications/")
            else error(400)
        )
    rid = data["id"]
    if type(rid) not in (str, int):
        return error(400)

    def send(result):
        return response(200, dict(jsonrpc="2.0", id=rid, result=result))

    def reject(code, reason):
        return response(200, dict(jsonrpc="2.0", id=rid, error={"code": code, "message": reason}))

    method = data.get("method")
    params = data.get("params", {})
    if not isinstance(params, dict):
        return reject(-32602, "Invalid parameters")
    if method == "initialize":
        v = params.get("protocolVersion")
        return send(
            dict(
                protocolVersion=v if v in VERSIONS else VERSIONS[0],
                capabilities={"tools": {"listChanged": False}},
                serverInfo={"name": "faraday-cloud", "version": "1.0.0"},
            )
        )
    if method == "ping":
        return send({})
    if method == "tools/list":
        return send(
            {
                "tools": [
                    dict(
                        name=k,
                        description=v,
                        inputSchema={
                            "type": "object",
                            "properties": {},
                            "additionalProperties": False,
                        },
                        annotations={"readOnlyHint": True, "destructiveHint": False},
                    )
                    for k, v in TOOLS.items()
                ]
            }
        )
    if method == "tools/call":
        name = params.get("name")
        if not isinstance(name, str) or name not in TOOLS or params.get("arguments", {}) != {}:
            return reject(-32602, "Unknown tool or arguments")
        report = roster()
        fields = (
            ("providers", "launch_enabled", "synthetic_only")
            if name == "list_compute_targets"
            else ("training", "synthetic_only")
        )
        output = {k: report[k] for k in fields}
        return send(
            {"structuredContent": output, "content": [{"type": "text", "text": json.dumps(output)}]}
        )
    return reject(-32601, "Method not found")
