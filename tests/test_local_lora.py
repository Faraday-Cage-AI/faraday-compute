"""Run admission, local-only process boundary, exact grading, recovery and MCP approvals."""

import asyncio
import json
import subprocess
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient
from test_managed_runs import create_budget, profile
from test_workspace_mcp import approval, operator, refused, stdio, tool

from faraday_compute.api import create_app
from faraday_compute.config import Settings
from faraday_compute.local_lora import runs
from faraday_compute.local_lora.recipe import CASES, TRAIN, Report, compare, digest, examples

ROUTE = "/v1/local-lora"
WEIGHTS = b"test-only-weights"


class Process:
    def __init__(self, folder):
        self.folder = folder
        self.done = threading.Event()
        self.code = 0

    def wait(self, timeout):
        if not self.done.wait(timeout):
            raise subprocess.TimeoutExpired("test", timeout)
        return self.code

    def poll(self):
        return self.code if self.done.is_set() else None

    def terminate(self):
        self.code = -1
        self.done.set()

    def finish(self, *, valid=True):
        (self.folder / "adapter.safetensors").write_bytes(WEIGHTS if valid else b"wrong")
        (self.folder / "report.json").write_text(json.dumps(receipt()))
        self.done.set()


def receipt():
    return {
        "recipe_sha256": runs.PIN,
        "adapter_sha256": digest(WEIGHTS),
        "train_seconds": 4.0,
        "baseline": [{"label": "hold", "ms": i} for i in range(CASES)],
        "tuned": [
            {"label": label, "ms": i + 1} for i, (_, label) in enumerate(examples(audit=True))
        ],
    }


def request(previous=None):
    return dict(run_id=str(uuid4()), approved=True, recipe_sha256=runs.PIN, previous_id=previous)


def authorized(settings):
    api = TestClient(create_app(settings))
    api.headers["Authorization"] = "Bearer " + settings.token
    return api


@pytest.fixture
def lab(settings, monkeypatch):
    create_budget(settings).close()
    path = settings.data_dir / "local.json"
    path.write_text(profile(settings).model_dump_json())
    children = []

    def spawn(python, folder, lease):
        assert python == Path(sys.executable)
        worker = Process(folder)
        children.append(worker)
        return worker

    monkeypatch.setattr(runs, "start_worker", spawn)
    monkeypatch.setattr(runs.LocalRuns, "_ready", lambda self: not self.closed)
    return replace(settings, managed_profile=path, local_lora_python=Path(sys.executable)), children


def test_real_recipe_has_disjoint_prompts_and_grade_is_recomputed():
    training, audit = examples(), examples(audit=True)
    assert len(training) == TRAIN and len(audit) == CASES
    assert len({x.split()[1] for x, _ in training + audit}) == TRAIN + CASES
    assert not {s.split(" ", 2)[2] for s, _ in training} & {s.split(" ", 2)[2] for s, _ in audit}
    result = receipt()
    result["tuned"][0]["label"] = "release"
    result["tuned"][1]["label"] = "invalid"
    score = compare(Report.model_validate(result))
    assert score["tuned"] == {"correct": 46, "false_releases": 1, "p50_ms": 24.5, "p95_ms": 46}
    assert all(r["base"] == "hold" for r in score["rows"])
    result["tuned"].pop()
    with pytest.raises(ValueError):
        Report.model_validate(result)


def test_worker_isolated(monkeypatch, tmp_path):
    monkeypatch.setenv("FARADAY_LOCAL_LORA_PYTHON", sys.executable)
    monkeypatch.setenv("FARADAY_API_TOKEN", "private-canary")
    monkeypatch.setenv("AWS_ACCESS_KEY_ID", "private-canary")

    def spawn(args, **kwargs):
        assert args == [sys.executable, "-I", "-m", "faraday_compute.local_lora.worker"]
        assert kwargs["pass_fds"] == (int(kwargs["env"]["LOCAL_LORA_LEASE"]),)
        assert kwargs["cwd"] == tmp_path
        assert "private-canary" not in str(kwargs)
        assert kwargs["env"]["HF_HUB_OFFLINE"] == "1"
        assert kwargs["stderr"] == kwargs["stdin"] == subprocess.DEVNULL
        assert kwargs["umask"] == 0o077

    monkeypatch.setattr(runs.subprocess, "Popen", spawn)
    with runs.gpu_lease(tmp_path) as fd:
        runs.start_worker(Settings.from_env().local_lora_python, tmp_path, fd)


def test_not_exposed_without_explicit_local_profile_and_runtime(lab):
    settings, children = lab
    for config in [
        replace(settings, managed_profile=None),
        replace(settings, local_lora_python=None),
    ]:
        with authorized(config) as api:
            assert "local_lora" not in api.get("/v1/managed-runs/catalog").json()
            assert api.post(ROUTE, json=request()).status_code == 404
    assert not children


def wait(api, status):
    for _ in range(80):
        state = api.get(ROUTE).json()
        if state["attempt"]["status"] == status:
            return state
        time.sleep(0.01)
    pytest.fail("Worker did not settle")


def test_one_launch_no_implicit_retries_and_preserve_last_verified_adapter(lab):
    settings, children = lab
    body = request()
    with authorized(settings) as api:
        assert api.get("/v1/managed-runs/catalog").json()["local_lora"] is True
        assert api.get(ROUTE).json()["attempt"] is None and not children
        assert api.post(ROUTE, headers={"Authorization": ""}, json=body).status_code == 401
        for extras, code in [
            ({"approved": False}, 409),
            ({"recipe_sha256": "0" * 64}, 409),
            ({"command": "no"}, 422),
            ({"customer_data": "no"}, 422),
        ]:
            assert api.post(ROUTE, json={**body, **extras}).status_code == code
        with ThreadPoolExecutor(2) as pool:
            replies = list(pool.map(lambda _: api.post(ROUTE, json=body), range(2)))
        assert sorted(r.status_code for r in replies) == [202, 409] and len(children) == 1
        first = body["run_id"]
        url = ROUTE + "/" + first + "/adapter"
        assert api.get(url).status_code == 404
        assert api.post(ROUTE, json=request(first)).status_code == 409
        (children[0].folder / "progress.json").write_text('{"phase":"training","completed":17}')
        assert api.get(ROUTE).json()["progress"] == {"phase": "training", "completed": 17}
        children[0].finish()
        state = wait(api, "completed")
        assert state["result_id"] == first and state["result"]["tuned"]["correct"] == CASES
        assert api.get(url).content == WEIGHTS
        assert api.post(ROUTE, json=body).status_code == 409
        again = request(first)
        assert api.post(ROUTE, json=again).status_code == 202
        assert api.post(ROUTE + "/" + first + "/stop").status_code == 409
        children[-1].finish(valid=False)
        assert wait(api, "failed")["result_id"] == first
        assert api.get(url).content == WEIGHTS
        assert api.post(ROUTE, json=request(again["run_id"])).status_code == 202
    assert children[-1].code == -1
    with authorized(settings) as api:
        assert api.get(ROUTE).json()["attempt"]["status"] == "stopped"
        assert api.get(url).content == WEIGHTS
        (children[0].folder / "adapter.safetensors").write_bytes(b"canary")
        reply = api.get(url)
        assert reply.status_code == 503 and "canary" not in reply.text


def test_restart_does_not_reap_a_live_child_or_forget_its_files(lab):
    settings, children = lab
    service = runs.LocalRuns(settings, SimpleNamespace(accepting=lambda: True))
    interrupted = uuid4()
    folder = service.root / interrupted.hex
    folder.mkdir(parents=True)
    (folder / "adapter.safetensors").write_bytes(WEIGHTS)
    service._save(
        runs.History(
            attempt=runs.Attempt(run_id=interrupted, started_at=datetime.now(UTC), status="running")
        )
    )
    with runs.gpu_lease(service.root) as lease:
        child = subprocess.Popen(
            [sys.executable, "-I", "-c", "import sys; sys.stdin.buffer.read()"],
            stdin=subprocess.PIPE,
            pass_fds=(lease,),
        )
    try:
        with authorized(settings) as api:
            assert api.get(ROUTE).json()["attempt"]["status"] == "interrupted"
            body = request(str(interrupted))
            assert api.post(ROUTE, json=body).status_code == 409
            assert folder.is_dir() and not children
            child.communicate(timeout=10)
            assert api.post(ROUTE, json=body).status_code == 202
            assert not folder.exists() and len(children) == 1
    finally:
        if child.poll() is None:
            child.kill()
            child.wait()


def test_stdio_approval_stop_and_no_duplicate_submission(lab):
    settings, children = lab

    async def exercise():
        async with stdio(api, settings) as client:
            assert (await tool(client, "training_catalog"))["local_lora"] is True
            preview = await tool(client, "quote_local_lora")
            assert not children and preview["total_hold_usd"] == "0.00"
            await refused(client, "start_local_lora", **approval(preview, approved=False))
            await refused(client, "start_local_lora", **approval(preview, approval_digest="a" * 64))
            state = await tool(client, "start_local_lora", **approval(preview))
            assert state["attempt"]["run_id"] == preview["run_id"]
            await refused(client, "start_local_lora", **approval(preview))
            assert len(children) == 1
            await refused(client, "quote_local_lora")
            args = dict(run_id=preview["run_id"], confirm_workspace="home", approved=True)
            await refused(client, "stop_local_lora", **{**args, "confirm_workspace": "elsewhere"})
            assert (await tool(client, "stop_local_lora", **args))["attempt"]["status"] == "stopped"
            assert "last_completed" not in await tool(client, "local_lora_status")

    with operator(settings) as api:
        asyncio.run(exercise())
