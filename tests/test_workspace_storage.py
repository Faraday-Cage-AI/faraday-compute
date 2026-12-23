"""Retained files are measured only by an administrator on explicit request."""

import asyncio
import json
import os
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient
from test_access import access as access
from test_inference_budget import chat
from test_inference_budget import setup as setup
from test_workspace_mcp import operator, stdio, tool
from test_workspaces import login
from typer.testing import CliRunner

from faraday_compute import workspace_storage
from faraday_compute.api import create_app
from faraday_compute.cli import app
from faraday_compute.inference_models import InferenceError
from faraday_compute.store import Conflict

BUDGET = "/v1/workspace-budget"
PATH = BUDGET + "/storage"
GIB = 1 << 30


def put(path, size):
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("wb") as f:
        f.truncate(size)


def test_admin_storage_is_scoped_and_does_not_change_the_budget(access):
    settings = access[0]
    owner, guest = login(access), login(access, "guest@example.com")
    with TestClient(create_app(settings)) as api:
        assert api.get(PATH).status_code == 401
        space = api.post("/v1/workspaces", json={"name": "Second"}, headers=owner).json()["id"]
        base = f"/v1/workspaces/{space}/invitations"
        ticket = api.post(
            base, headers=owner, json={"email": "guest@example.com", "role": "operator"}
        ).json()["id"]
        assert api.post(f"{base}/{ticket}/accept", headers=guest).is_success
        path = f"/w/{space}" + PATH
        assert api.get(path, headers=guest).status_code == 403
        assert api.get(path, headers=owner).json()["bytes"] == 0
        root = settings.data_dir / "workspaces" / space / space
        put(root / "sources/datasets/secret/train.jsonl", GIB // 2)
        put(root / "sources/datasets/secret/manifest.json", 1)
        put(root / "training-state/ns/a/weights", GIB // 2)
        put(root / "sources/datasets/.pending-a/unsaved", GIB)
        put(root / "training-state/ns/.partial-b/unsaved", GIB)
        put(root / "model-archives/object", GIB)
        put(settings.data_dir / settings.tenant / "sources/datasets/other/dev.jsonl", 7)
        assert api.get(PATH, headers=owner).json()["bytes"] == 7
        before = api.get(f"/w/{space}" + BUDGET, headers=owner).json()
        res = api.get(path, headers=owner, params={"usd_per_gib_month": "0.08"})
        assert res.status_code == 200
        report = res.json()
        assert report["bytes"] == GIB + 1 and report["files"] == 3
        assert report["datasets"] == {"bytes": GIB // 2 + 1, "files": 2}
        assert report["checkpoints"] == {"bytes": GIB // 2, "files": 1}
        assert report["estimate_usd"] == "0.080001"
        assert "secret" not in res.text and "train.jsonl" not in res.text
        assert api.get(f"/w/{space}" + BUDGET, headers=owner).json() == before
        for rate in ("-1", "0", "0.000000001", "$5", "1e5", "10000"):
            assert (
                api.get(path, headers=owner, params={"usd_per_gib_month": rate}).status_code == 422
            )


def test_cli_and_stdio_budget_measure_on_request(settings, monkeypatch):
    root = settings.data_dir / settings.tenant
    put(root / "sources/snapshots/source/records.jsonl", 1)
    put(root / "sources/environments/env/test.jsonl", 2)
    put(root / "training-receipts/ns/step-1/step.json", 3)
    monkeypatch.setenv("FARADAY_DATA_DIR", str(settings.data_dir))
    monkeypatch.setenv("FARADAY_TENANT", settings.tenant)
    args = ["managed", "workspace-storage", "--usd-per-gib-month", "0.00000001"]
    result = CliRunner().invoke(app, args)
    assert result.exit_code == 0, result.output
    local = json.loads(result.output)
    assert local.pop("measured_at")
    assert local["bytes"] == 6 and local["files"] == 3
    assert local["estimate_usd"] == "0.000001"

    async def exercise(api):
        async with stdio(api, settings) as client:
            plain = await tool(client, "list_budgets")
            assert "retained_storage" not in plain
            page = await tool(client, "list_budgets", measure_storage=True)
            assert page["retained_storage"]["bytes"] == 6
            assert page["retained_storage"].get("estimate_usd") is None
            page = await tool(client, "list_budgets", storage_usd_per_gib_month="0.00000001")
            measured = page["retained_storage"]
            assert measured.pop("measured_at")
            assert measured == local
            assert page["workspace"] == plain["workspace"]

    with operator(settings) as api:
        asyncio.run(exercise(api))


@pytest.mark.parametrize("kind", ["workspace", "sources", "folder", "file", "hardlink", "pipe"])
def test_cannot_measure_untrusted_or_incomplete_trees(settings, kind):
    root = settings.data_dir / settings.tenant
    target = settings.data_dir / "outside"
    target.mkdir()
    put(target / "confidential", 27)
    folder = root / "sources/snapshots"
    if kind in ("workspace", "sources", "folder"):
        link = {"workspace": root, "sources": root / "sources", "folder": folder / "secret"}[kind]
        link.parent.mkdir(parents=True, exist_ok=True)
        link.symlink_to(target, target_is_directory=True)
    else:
        folder.mkdir(parents=True)
        link = folder / "confidential"
        if kind == "file":
            link.symlink_to(target / "confidential")
        elif kind == "hardlink":
            link.hardlink_to(target / "confidential")
        else:
            os.mkfifo(link)
    with TestClient(create_app(settings)) as api:
        api.headers["Authorization"] = f"Bearer {settings.token}"
        response = api.get(PATH)
        assert response.status_code == 409
        assert "confidential" not in response.text and str(root) not in response.text
        assert "bytes" not in response.json()
        assert api.get(BUDGET).status_code == 200


def test_reserve_blocks_dispatch_only_after_approval(settings, setup, monkeypatch):
    service, calls, _ = setup
    root = settings.data_dir / settings.tenant
    put(root / "sources/datasets/content/dev.jsonl", GIB + 1)
    with TestClient(create_app(settings)) as api:
        api.headers["Authorization"] = f"Bearer {settings.token}"
        measured = api.get(PATH, params={"usd_per_gib_month": "0.10"}).json()
        assert measured["estimate_usd"] == "0.100001"
        assert api.get(BUDGET).json()["revision"] == 0
        service.complete(chat())
        policy = {
            "expected_revision": 0,
            "limit_usd": "0.30",
            "projects": [],
            "reset_day": 1,
            "storage_reserve_usd": measured["estimate_usd"],
        }
        saved = api.post(BUDGET, json=policy)
        assert saved.status_code == 200
        assert saved.json()["available_usd"] == "0.099999"

        # No filesystem scan on budget reads, reservations or inference.
        def never(*a, **kw):
            pytest.fail("Storage must only be measured on demand")

        monkeypatch.setattr(workspace_storage, "measure", never)
        with pytest.raises(InferenceError, match="Monthly workspace") as error:
            service.complete(chat("two"))
        assert error.value.status == 429
        assert len(calls) == len(service.requests()) == 1
        assert api.get(BUDGET).json()["available_usd"] == "0.099999"


def test_an_interrupted_scan_never_returns_a_partial_amount(settings, monkeypatch):
    folder = settings.data_dir / settings.tenant / "sources/snapshots"
    put(folder / "saved/manifest.json", 12)
    query = workspace_storage.Query(usd_per_gib_month="0.15")
    with monkeypatch.context() as m:
        m.setattr(workspace_storage, "MAX_ENTRIES", 1)
        with pytest.raises(Conflict, match="scan limit"):
            workspace_storage.measure(settings, query)
    with monkeypatch.context() as m:
        m.setattr(workspace_storage, "MAX_SECONDS", 0)
        with pytest.raises(Conflict, match="scan limit"):
            workspace_storage.measure(settings, query)

    visit = workspace_storage._Scan._visit

    def change(*a, **k):
        visit(*a, **k)
        put(folder / "concurrent/second", 8)

    with monkeypatch.context() as m:
        m.setattr(workspace_storage._Scan, "_visit", change)
        with pytest.raises(Conflict, match="changed"):
            workspace_storage.measure(settings, query)
    assert workspace_storage.measure(settings, query).bytes == 20


def test_file_growth_with_unchanged_directory_times_requires_a_new_measurement(
    settings, monkeypatch
):
    path = settings.data_dir / settings.tenant / "sources/snapshots/one/data"
    put(path, 12)
    original = path.parent.stat().st_mtime_ns
    query = workspace_storage.Query(usd_per_gib_month="0.15")
    visit = workspace_storage._Scan._visit

    def resize(scan, folder, size, depth, staging):
        visit(scan, folder, size, depth, staging)
        if depth == 0 and size.bytes == 12:
            put(path, 44)
            assert path.parent.stat().st_mtime_ns == original

    with monkeypatch.context() as m:
        m.setattr(workspace_storage._Scan, "_visit", resize)
        with pytest.raises(Conflict, match="changed"):
            workspace_storage.measure(settings, query)
    assert workspace_storage.measure(settings, query).bytes == 44


def test_verification_shares_one_deadline_and_keeps_the_entry_limit(settings, monkeypatch):
    put(settings.data_dir / settings.tenant / "sources/snapshots/one/data", 9)
    monkeypatch.setattr(workspace_storage, "MAX_ENTRIES", 2)
    query = workspace_storage.Query()
    assert workspace_storage.measure(settings, query).bytes == 9

    clock = iter([0, 1, 2, 6, 7, 8])
    monkeypatch.setattr(workspace_storage, "time", SimpleNamespace(monotonic=clock.__next__))
    with pytest.raises(Conflict, match="scan limit"):
        workspace_storage.measure(settings, query)
