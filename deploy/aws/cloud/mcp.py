"""Stateless Streamable HTTP for the approved, SigV4-signed cloud operator role."""

import json
import os
import re

from .gateway import error, response, roster

VERSIONS = ("2025-11-25", "2025-06-18", "2025-03-26")
TOOLS = {
    "recommend_compute": "Compare measured training and inference costs by workload.",
    "list_compute_targets": "Read cloud connections and the launch gate for this workspace.",
    "check_compute_target": "Check Modal or Shadeform access without starting a GPU.",
    "list_training_history": "List synthetic training presets and their run status.",
}


def arguments(name):
    if name == "check_compute_target":
        return {"provider": {"type": "string", "enum": ["modal", "shadeform"]}}
    if name == "recommend_compute":
        return {
            "windows": {
                "type": "integer",
                "minimum": 1,
                "maximum": 1000,
                "description": "Full repeats of each measured inference window on one allocation.",
            },
            "idle_seconds": {
                "type": "integer",
                "minimum": 0,
                "maximum": 86400,
                "description": "Additional idle time billed on that allocation.",
            },
        }
    return {}


def serve(context, headers, body):
    iam = context.get("authorizer", {}).get("iam", {})
    roles = [os.environ["MCP_ROLE"]]
    if os.environ.get("SERVICE_ROLE"):
        roles.append(os.environ["SERVICE_ROLE"])
    if (
        context.get("routeKey") != "POST /mcp"
        or context["http"]["method"] != "POST"
        or not any(
            re.fullmatch(re.escape(role) + r"/[\w+=,.@-]{1,64}", iam.get("userArn", ""))
            for role in roles
        )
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
                            "properties": arguments(k),
                            "required": ["provider"] if k == "check_compute_target" else [],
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
        args = params.get("arguments", {})
        if not isinstance(name, str) or name not in TOOLS or not isinstance(args, dict):
            return reject(-32602, "Unknown tool or arguments")
        if name == "check_compute_target":
            if set(args) != {"provider"} or args["provider"] not in ("modal", "shadeform"):
                return reject(-32602, "Choose a provider")
        elif name == "recommend_compute":
            fields = arguments(name)
            if any(
                k not in fields
                or type(v) is not int
                or not fields[k]["minimum"] <= v <= fields[k]["maximum"]
                for k, v in args.items()
            ):
                return reject(-32602, "Invalid usage window")
        elif args:
            return reject(-32602, "Unexpected arguments")
        report = roster(args.get("provider"), args.get("windows", 1), args.get("idle_seconds", 0))
        fields = (
            ("providers", "launch_enabled", "synthetic_only")
            if name != "list_training_history"
            else ("training", "synthetic_only")
        )
        if name == "recommend_compute":
            fields = ("routes", "launch_enabled", "synthetic_only")
        output = {k: report[k] for k in fields}
        return send(
            {"structuredContent": output, "content": [{"type": "text", "text": json.dumps(output)}]}
        )
    return reject(-32601, "Method not found")
