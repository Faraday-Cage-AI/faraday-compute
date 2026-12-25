"""Exercise the installed stdio protocol against a disposable Go operator."""

import asyncio
import sys
from pathlib import Path

from mcp import Client, StdioServerParameters

ROOT = Path(__file__).resolve().parents[4]
sys.path.insert(0, str(ROOT / "src"))


def connect(url, token):
    return Client(
        StdioServerParameters(
            command=sys.executable,
            args=["-m", "faraday_compute.mcp"],
            env={
                "PYTHONPATH": str(ROOT / "src"),
                "FARADAY_URL": url,
                "FARADAY_API_TOKEN": token,
                "FARADAY_MCP_MAX_HOLD_USD": "1",
            },
        )
    )


async def main(url, token, scoped):
    from faraday_compute.mcp.compute import schema
    from faraday_compute.mcp.operator import Operator
    from faraday_compute.mcp.server import TOOLS, exposed_tools

    async with connect(url, scoped) as restricted:
        result = await restricted.call_tool("workspace", {})
        assert result.is_error and "Access denied" in result.content[0].text, result
    async with connect(url, "x" * 40) as denied:
        result = await denied.call_tool("list_endpoints", {})
        assert result.is_error and "Check the installation token" in result.content[0].text, result
    async with connect(url, token) as client:
        op = Operator(url, token, "home", "1")
        async with op.http:
            tools = (await client.list_tools()).tools
            assert {t.name: t.input_schema for t in tools} == {
                name: schema(op, name, TOOLS[name][0]) for name in exposed_tools(op)
            }

        async def call(name, **args):
            reply = await client.call_tool(name, args)
            assert not reply.is_error, (name, reply.content)
            return reply.structured_content

        assert (await call("list_endpoints"))["items"][0]["name"] == "ep"
        targets = await call("list_compute_targets")
        assert targets["targets"][0]["connected"], targets
        inventory = await call("workspace")
        assert inventory["workspace_name"] == "demo"
        assert inventory["items"][0]["name"] == "inventory", inventory
        blocked = await client.call_tool(
            "quote_training",
            {
                "name": "inventory",
                "dataset": inventory["items"][0]["id"],
                "method": "sft",
                "inspect_only": True,
            },
        )
        assert blocked.is_error and "Managed compute unavailable" in blocked.content[0].text, (
            blocked
        )
        await call("list_budgets")
        await call("list_traces")
        quote = await call("quote_inference", model="ep", prompts=["hi"], max_tokens=32)
        approval = dict(
            run_id=quote["run_id"],
            approval_digest=quote["approval_digest"],
            approved=True,
            max_hold_usd=quote["total_hold_usd"],
        )
        result = await call("start_inference", **approval)
        assert result["items"][0]["output"] == "hello"
        assert (await client.call_tool("start_inference", approval)).is_error
        await call("inference_status", request_id=quote["run_id"])
        await call(
            "preview_synthetic",
            task="compare",
            left="OnHand",
            right="Needed",
            count=200,
            seed=66194,
            edge_percent=50,
        )

        for task in ("difference", "extract", "order_release"):
            fields = {} if task == "order_release" else {"left": "Á", "right": "B"}
            await call(
                "preview_synthetic",
                task=task,
                pairs=True,
                count=100,
                offset=7,
                seed=2147483647,
                **fields,
            )
        await call(
            "preview_synthetic", task="compare", left="A", right="B", input_format="json", seed=0
        )


asyncio.run(main(*sys.argv[1:]))
