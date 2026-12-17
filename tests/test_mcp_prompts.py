import asyncio
from types import SimpleNamespace
from uuid import uuid4

import pytest
from mcp import MCPError, types
from test_workspace_mcp import operator, stdio, tool

from faraday_compute.mcp import guide, prompts


def test_native_tasks_are_read_only_and_match_guide(settings):
    async def exercise():
        async with stdio(api, settings) as client:
            options = (await client.list_prompts()).prompts
            goals = guide.Guide.model_json_schema()["properties"]["goal"]["enum"]
            assert {p.name for p in options} == {f"faraday-{goal}" for goal in goals}
            assert options[0].name == "faraday-auto"
            for option in options:
                assert option.title and option.description
                if option.name == "faraday-runs":
                    (arg,) = option.arguments
                    assert arg.name == "run_id" and not arg.required
                else:
                    assert not option.arguments
                response = await client.get_prompt(option.name)
                (msg,) = response.messages
                assert msg.role == "user" and msg.content.type == "text"
                text = msg.content.text
                assert "next_step" in text and "read-only" in text
                assert f'"goal": "{option.name.removeprefix("faraday-")}"' in text
                assert '"expected_workspace": "home"' in text
                assert settings.token not in text and "list_compute_targets" not in text
            run_id = str(uuid4())
            prompt = await client.get_prompt("faraday-runs", {"run_id": run_id})
            assert run_id in prompt.messages[0].content.text
            for name, args in [
                ("faraday-auto", {"extra": "canary"}),
                ("canary", {}),
                ("faraday-runs", {"run_id": "canary"}),
                ("faraday-runs", {"run_id": run_id, "canary": "x"}),
                ("faraday-train", {"run_id": run_id}),
            ]:
                with pytest.raises(MCPError) as error:
                    await client.get_prompt(name, args)
                assert "canary" not in str(error.value)
            assert not (await tool(client, "workspace"))["items"]
            assert not (await tool(client, "list_runs", kind="training"))["items"]

    with operator(settings) as api:
        asyncio.run(exercise())


def test_prompt_without_connection_or_data_always_pins_workspace():
    workspace = "ws-0123456789abcdef"
    op = SimpleNamespace(workspace=workspace, targets=["one", "two"])
    _, get = prompts.handlers(op)
    response = asyncio.run(get(None, types.GetPromptRequestParams(name="faraday-train")))
    text = response.messages[0].content.text
    assert "list_compute_targets" in text and "ask me to choose" in text
    assert workspace in text and "compute_target" in text
