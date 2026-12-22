"""Standalone Studio advertises local MLX even without a managed profile."""

import asyncio

from test_cpu_trial import save
from test_local_order_balance import sheet
from test_mcp_guide import follow
from test_reviewed_lora import enabled as enabled
from test_workspace_mcp import operator, refused, stdio, tool

from faraday_compute.compute_policy import CLOUD_REQUIRED, cloud_only


def test_discover_dataset_training_and_follow_the_quote_on_standalone(enabled):
    settings, workers = enabled

    async def exercise():
        async with stdio(api, settings) as client:
            found = await tool(client, "list_compute_targets")
            (dest,) = found["targets"]
            if cloud_only():
                assert dest["connected"] and not dest["training_available"]
                assert "local_training" not in dest
                plan = await tool(client, "next_step", goal="train")
                assert CLOUD_REQUIRED in plan["detail"]
                assert list(await follow(client, plan)) == ["check_dataset", "training_catalog"]
                assert not workers
                return
            assert dest["connected"] and dest["training_available"]
            assert dest["managed_training_available"] is False
            assert dest["local_training"]["model"] == "Qwen/Qwen3-4B"
            assert dest["local_training"]["device"] == "Apple GPU"
            assert dest["local_training"]["provider_charges_usd"] == "0.00"
            plan = await tool(client, "next_step", goal="train")
            assert "order_balance" not in str(plan)
            replies = await follow(client, plan)
            assert list(replies) == ["local_lora_status", "quote_local_lora"]
            assert replies["local_lora_status"]["dataset_id"] == ds
            assert replies["quote_local_lora"]["recipe"]["dataset_id"] == ds
            assert "balance" in plan["detail"].lower()
            specific = await tool(client, "next_step", dataset_id=ds)
            assert specific["calls"] == plan["calls"]
            await refused(client, "next_step", goal="sample", dataset_id=ds)
            await refused(
                client, "next_step", expected_workspace="ws-0123456789abcdef", dataset_id=ds
            )
            assert not workers

    with operator(settings) as api:
        ds = save(api, sheet())["dataset_id"]
        asyncio.run(exercise())
