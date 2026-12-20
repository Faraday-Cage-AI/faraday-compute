"""An enrolled client shares Studio's live operator without obtaining its token."""

import asyncio
import json
import socket
import sys
import tempfile
from dataclasses import replace
from pathlib import Path

import pytest
from mcp import Client, StdioServerParameters
from test_cpu_trial import save
from test_local_order_balance import sheet
from test_mcp_guide import follow
from test_reviewed_lora import BASE, finish, wait
from test_reviewed_lora import enabled as enabled
from test_workspace_mcp import REVIEW, approval, operator, refused, tool

from faraday_compute.api import create_app
from faraday_compute.compute_policy import CLOUD_REQUIRED, cloud_only
from faraday_compute.mcp import private
from faraday_compute.mcp.server import LOCAL_TOOLS, PRIVATE_TOOLS


@pytest.fixture
def linked(enabled):
    settings, workers = enabled
    with tempfile.TemporaryDirectory() as d:
        yield replace(settings, data_dir=Path(d).resolve(), private_mcp=True), workers


def client(settings):
    return Client(
        StdioServerParameters(
            command=sys.executable,
            args=["-m", "faraday_compute.mcp.private", str(settings.data_dir)],
            env={
                "FARADAY_URL": "http://127.0.0.1:1",
                "FARADAY_API_TOKEN": "canary" + "q" * 42,
                "FARADAY_MCP_MAX_HOLD_USD": "9999",
            },
        )
    )


def test_private_session_has_no_workspace_budget_access(linked):
    settings, workers = linked

    async def exercise():
        async with client(settings) as session:
            await refused(session, "next_step", goal="budgets")
            await refused(session, "list_budgets")
            await refused(session, "list_request_holds")
            await refused(session, "list_compute_holds")

    with operator(settings):
        asyncio.run(exercise())
    assert not workers


def test_two_clients_share_ui_state_and_isolate_approvals(linked):
    settings, workers = linked
    address = settings.data_dir / private.SOCKET_NAME

    async def exercise():
        async with client(settings) as one, client(settings) as two:
            exposed = await one.list_tools()
            names = {t.name for t in exposed.tools}
            assert names == (PRIVATE_TOOLS - LOCAL_TOOLS if cloud_only() else PRIVATE_TOOLS)
            assert (
                not {"start_training", "start_inference", "capabilities", "transfer_checkpoint"}
                & PRIVATE_TOOLS
            )
            await refused(two, "start_inference")
            result = await tool(one, "list_compute_targets")
            assert settings.token not in json.dumps(result)
            assert str(settings.data_dir) not in str(await tool(one, "workspace"))
            assert result["targets"][0]["per_action_hold_usd"] == "0.00"
            if cloud_only():
                plan = await tool(one, "next_step")
                assert plan["detail"] == CLOUD_REQUIRED
                assert list(await follow(one, plan)) == ["check_dataset"]
                assert plan["calls"][0]["arguments"]["dataset_id"] == ds
                await refused(two, "quote_local_lora", dataset_id=ds)
                await refused(one, "start_local_lora")
                assert not workers
                return
            assert result["targets"][0]["local_training"]["saved_datasets"]
            assert (await tool(one, "next_step", goal="sample"))["calls"][0][
                "tool"
            ] == "preview_synthetic"
            plan = await tool(one, "next_step")
            actions = await follow(one, plan)
            assert actions["local_lora_status"]["dataset_id"] == ds
            q = await tool(one, "quote_local_lora", dataset_id=ds, order_balance=True)
            assert q["recipe"]["order_balance"] == "v1"
            await refused(two, "start_local_lora", **approval(q))
            await refused(one, "start_local_lora", **approval(q, approved=False))
            assert not workers
            await tool(one, "start_local_lora", **approval(q))
            await refused(one, "start_local_lora", **approval(q))
            followup = await tool(two, "next_step", goal="runs", dataset_id=ds)
            assert [c["tool"] for c in followup["calls"]] == ["local_lora_status"]
            assert api.get(BASE + ds).json()["attempt"]["run_id"] == q["run_id"]
            finish(workers[0])
            status = wait(api, BASE + ds, "completed")
            ready = await tool(two, "next_step", goal="infer")
            assert "predict_local_lora" in ready["detail"]
            assert "evaluate_local_lora" in (await tool(two, "next_step", goal="compare"))["detail"]
            receipt = (await follow(two, ready))["local_lora_status"]
            assert receipt["active_model"]["adapter_sha256"] == status["result"]["adapter_sha256"]
            assert not any(
                x in str(receipt)
                for x in [settings.token, "QA A | Stock", "canary", str(settings.data_dir)]
            )
        async with client(settings) as fresh:
            assert (await tool(fresh, "local_lora_status", dataset_id=ds))[
                "active_model"
            ] == receipt["active_model"]
            await refused(fresh, "start_local_lora", **approval(q))

    with operator(settings) as api:
        workspace = api.get("/v1/data/workspace").json()
        assert workspace["private_mcp_directory"] == str(settings.data_dir)
        assert address.is_socket() and not address.stat().st_mode & 0o077
        ds = save(api, sheet())["dataset_id"]
        asyncio.run(exercise())
    assert not address.exists()
    assert len(workers) == (0 if cloud_only() else 1)


def test_desktop_launcher_is_opt_in_and_checked_before_copy(linked):
    settings, _ = linked
    folder = settings.data_dir / "workspace"
    folder.mkdir(mode=0o700)
    settings = replace(settings, data_dir=folder)
    command = folder.parent / "faraday-private-mcp"
    command.touch(mode=0o700)

    def advertised(api):
        return api.get("/v1/data/workspace").json().get("private_mcp_desktop", False)

    with operator(settings) as api:
        assert not advertised(api)
    with operator(replace(settings, private_mcp_desktop=True)) as api:
        assert advertised(api)
        command.chmod(0o600)
        assert not advertised(api)
        command.chmod(0o777)
        assert not advertised(api)
        command.unlink()
        assert not advertised(api)
        command.symlink_to(sys.executable)
        assert not advertised(api)


def test_private_link_is_explicit_and_rejects_unsafe_directories(linked):
    settings, _ = linked
    with pytest.raises(ValueError, match="standalone"):
        create_app(replace(settings, local_dataset_lora=False))
    with pytest.raises(ValueError, match="standalone"):
        create_app(replace(settings, access_team="tenant", access_audience="audience"))
    with operator(replace(settings, private_mcp=False)) as api:
        assert "private_mcp_directory" not in api.get("/v1/data/workspace").json()
        assert not (settings.data_dir / private.SOCKET_NAME).exists()
    settings.data_dir.chmod(0o755)
    with pytest.raises(ValueError):
        private.address(settings.data_dir)
    settings.data_dir.chmod(0o700)
    path = settings.data_dir / private.SOCKET_NAME
    path.write_text("untouched")
    with pytest.raises(ValueError):
        private.address(settings.data_dir)
    assert path.read_text() == "untouched"
    path.unlink()
    path.symlink_to(settings.data_dir / "elsewhere")
    with pytest.raises(ValueError):
        private.address(settings.data_dir)
    path.unlink()
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as s:
        s.bind(str(path))
        path.chmod(0o600)
    with operator(settings):
        assert path.is_socket()
    assert not path.exists()


def test_long_private_directory_supports_reconnect_and_cleans_up(linked):
    settings, _ = linked
    folder = settings.data_dir / ("台" * 48)
    folder.mkdir(mode=0o700)
    settings = replace(settings, data_dir=folder)
    path = folder / private.SOCKET_NAME
    assert len(bytes(path)) > 108

    stale, actual, _ = private.bind(folder)
    with stale:
        alias = Path(stale.getsockname())
        assert not alias.parent.exists()
    assert actual == path and actual.is_socket()

    async def discover():
        async with client(settings) as c:
            result = await tool(c, "list_compute_targets")
            assert result["targets"][0]["per_action_hold_usd"] == "0.00"

    with operator(settings):
        assert path.is_socket() and not path.stat().st_mode & 0o077
        with pytest.raises(ValueError, match="in use"):
            private.bind(folder)
        asyncio.run(discover())
        asyncio.run(discover())
    assert not path.exists()


@pytest.mark.parametrize("restrict_compute", [False, True])
def test_preview_and_save_follow_the_same_studio_permissions(linked, monkeypatch, restrict_compute):
    settings, workers = linked
    if restrict_compute:
        monkeypatch.setenv("FARADAY_CLOUD_ONLY", "1")

    async def exercise():
        async with client(settings) as c:
            plan = await tool(c, "next_step")
            trial = (await follow(c, plan))["preview_synthetic"]
            assert trial["count"] == 60 and not workers
            body = {**REVIEW, "preview_id": trial["preview_id"]}
            await refused(c, "save_data", **{**body, "approved_for_training_and_evaluation": False})
            saved = await tool(c, "save_data", **body)
            ds = saved["dataset"]["id"]
            assert ds in {r["id"] for r in api.get("/v1/data/workspace").json()["artifacts"]}
            goal = "auto" if cloud_only() else "train"
            assert (await tool(c, "next_step", goal=goal))["calls"][0]["arguments"][
                "dataset_id"
            ] == ds
            save(api, sheet(), name="other")
            p = await tool(c, "next_step", goal=goal)
            assert [r["tool"] for r in p["calls"]] == ["workspace"]
            assert (await tool(c, "next_step", goal="train", dataset_id=ds))["calls"][0][
                "arguments"
            ]["dataset_id"] == ds
            assert not workers

    with operator(settings) as api:
        asyncio.run(exercise())


def test_clean_paste_reports_exclusions_and_never_selects_a_conflicting_label(linked):
    settings, workers = linked
    body = {
        "content": "group,prompt,answer,note\n"
        "A,First,ok,hidden\nA,First,ok,hidden\n"
        "B,,ok,hidden\nC,Third,ok,hidden\nD,Fourth,no,hidden\n"
        "E,Mixed,one,hidden\nE,mixed,two,hidden\n"
        "X,Group mismatch,ok,hidden\nY,Group mismatch,ok,hidden\n",
        "group_column": "group",
        "format": "csv",
        "evidence_kind": "synthetic",
    }

    async def exercise():
        async with client(settings) as c:
            await refused(c, "preview_paste", **body)
            for extra in ["A,contact,user@example.com,N\n", "A,broken\n"]:
                await refused(
                    c, "preview_paste", **{**body, "content": body["content"] + extra}, clean=True
                )
            p = await tool(c, "preview_paste", **body, clean=True)
            assert p["count"] == 3
            assert p["excluded_records"] == {
                "incomplete": [3],
                "duplicate": [2],
                "conflicting": [6, 7, 8, 9],
            }
            assert [r["row"] for r in p["rows"]] == [1, 4, 5]
            assert all(
                t not in str(p) for t in ("hidden", "Mixed", "Group mismatch", "example.com")
            )
            assert (await tool(c, "review_data", preview_id=p["preview_id"]))[
                "excluded_records"
            ] == p["excluded_records"]
            assert (await tool(c, "workspace"))["items"] == []
            assert not workers

    with operator(settings):
        asyncio.run(exercise())


def test_close_terminates_idle_links_before_reopen(linked):
    settings, _ = linked
    with socket.socket(socket.AF_UNIX) as idle:
        idle.settimeout(2)
        with operator(settings):
            idle.connect(str(settings.data_dir / private.SOCKET_NAME))
            idle.sendall(b'{"jsonrpc":"2.0"')
        assert not (settings.data_dir / private.SOCKET_NAME).exists()
        try:
            assert idle.recv(1) == b""
        except ConnectionResetError:
            pass
    with operator(settings):
        assert (settings.data_dir / private.SOCKET_NAME).is_socket()
