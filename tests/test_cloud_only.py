"""Cloud-only discovery and denial checks. No model, accelerator or AWS calls."""

import asyncio
import sys
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient
from test_inference_offers import API, JOB
from test_inference_offers import plan as plan
from test_inference_study import study as study
from test_managed_runs import managed as managed
from test_managed_runs import profile

from faraday_compute import compute_policy, cpu_trial, training
from faraday_compute.api import create_app
from faraday_compute.compute_policy import CLOUD_REQUIRED, cloud_only
from faraday_compute.efficiency import runs as studies
from faraday_compute.local_lora import runs
from faraday_compute.managed_controller import ManagedController
from faraday_compute.managed_runs import ManagedRuns
from faraday_compute.store import Conflict


@pytest.fixture
def restricted(tmp_path, monkeypatch):
    marker = tmp_path / "cloud-only"
    marker.touch()
    monkeypatch.setattr(compute_policy, "_marker", lambda: marker)
    monkeypatch.setenv("FARADAY_CLOUD_ONLY", "false")
    return marker


def test_policy_is_additive(restricted, monkeypatch):
    assert cloud_only()
    restricted.unlink()
    assert not cloud_only()
    monkeypatch.setenv("FARADAY_CLOUD_ONLY", "true")
    assert cloud_only()


def test_unreadable_policy_fails_closed(monkeypatch):
    def denied():
        raise PermissionError

    monkeypatch.delenv("FARADAY_CLOUD_ONLY", raising=False)
    monkeypatch.setattr(compute_policy, "_marker", denied)
    assert cloud_only()


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX account home")
def test_temporary_home_cannot_disable_account_policy(tmp_path, monkeypatch):
    import pwd

    monkeypatch.setenv("HOME", str(tmp_path / "alternate"))
    monkeypatch.setattr(pwd, "getpwuid", lambda uid: SimpleNamespace(pw_dir=str(tmp_path)))
    monkeypatch.delenv("FARADAY_CLOUD_ONLY", raising=False)
    marker = tmp_path / ".config/faraday-compute/cloud-only"
    marker.parent.mkdir(parents=True)
    marker.touch()
    assert cloud_only()


@pytest.mark.parametrize("legacy_profile", [True, False])
def test_studio_has_no_local_routes_or_fallback(settings, restricted, legacy_profile):
    path = settings.data_dir / "local.json"
    path.write_text(profile(settings).model_dump_json())
    cfg = replace(
        settings,
        managed_profile=path if legacy_profile else None,
        local_lora_python=Path(sys.executable),
        local_dataset_lora=True,
    )
    with TestClient(create_app(cfg)) as api:
        api.headers["Authorization"] = "Bearer " + cfg.token
        assert api.get("/v1/managed-runs/catalog").json() == {
            "available": False,
            "reason": CLOUD_REQUIRED,
            "models": [],
        }
        assert api.post("/v1/local-lora", json={}).status_code == 404
        assert api.post("/v1/local-lora/datasets/" + "a" * 64, json={}).status_code == 404
        assert not cpu_trial.permitted({}, cfg, None, True)


def test_stale_starts_rejected_before_workers(restricted, tmp_path, monkeypatch):
    def forbidden(*args, **kwargs):
        pytest.fail("A worker should never be spawned")

    monkeypatch.setattr(runs.subprocess, "Popen", forbidden)
    with pytest.raises(Conflict, match="disabled"):
        runs.start_worker(Path(sys.executable), tmp_path, 0)
    with pytest.raises(Conflict, match="disabled"):
        training.train({})
    with pytest.raises(Conflict, match="disabled"):
        studies.start(tmp_path, "home", None)
    with pytest.raises(Conflict, match="disabled"):
        cpu_trial.run(tmp_path, {}, None)


def test_mcp_discovery_and_direct_calls(restricted):
    pytest.importorskip("mcp")
    from faraday_compute.mcp import guide, server

    op = SimpleNamespace(private_studio=False, max_hold=None)
    shown = server.exposed_tools(op)
    assert {"start_training", "training_catalog", "check_dataset", "preview_synthetic"} <= shown
    info = asyncio.run(server.capabilities(op, None))
    assert not server.LOCAL_TOOLS.intersection(info["requires_approval"])
    assert set().union(*info["workflows"].values()) <= shown
    for name in server.LOCAL_TOOLS:
        assert name not in shown
        response = asyncio.run(server.call(op, name, {}))
        assert response.is_error and response.content[0].text == CLOUD_REQUIRED
    op.private_studio = True
    assert "start_local_lora" not in server.exposed_tools(op)
    assert "check_dataset" in server.exposed_tools(op)
    assert asyncio.run(guide.private_plan(op, "train", None))[1] == CLOUD_REQUIRED


@pytest.mark.parametrize("backend", [None, "kubernetes", "local-qualification", "aws-sagemaker"])
def test_mcp_requires_explicit_aws_placement(restricted, backend):
    pytest.importorskip("mcp")
    from faraday_compute.mcp import training as remote

    stale = dict(available=True, execution=backend, local_dataset_lora=True, models=[])
    op = SimpleNamespace(request=AsyncMock(return_value=stale))
    catalog = asyncio.run(remote.training_catalog(op, None))
    assert catalog["available"] is (backend == "aws-sagemaker")
    assert not catalog.get("local_dataset_lora")
    op.request.assert_awaited_once_with("managed-runs/catalog")


@pytest.mark.parametrize("manual_stop", [True, False])
def test_restricted_restart_drains_old_runs_without_relaunch(managed, restricted, manual_stop):
    runs, request = managed
    # The fixture has no background dispatcher. Seed only a journal entry.
    restricted.unlink()
    old = runs.submit(request, "tester")
    restricted.touch()
    restored = ManagedRuns(runs.settings, runs.profile, runs.inference)
    controller = ManagedController(restored)
    assert not restored.catalog()["available"]
    with pytest.raises(Conflict, match="disabled"):
        restored.prepare(request)
    controller.accepting = lambda: True
    with pytest.raises(Conflict, match="disabled"):
        restored.submit(request.model_copy(update={"id": uuid4()}), "tester")
    if manual_stop:
        restored.stop(old["id"], "tester")
    controller.tick(old["id"])
    assert restored.get(old["id"])["phase"] == "stopped"
    assert not controller.backend.children


def test_aws_study_remains_quotable_without_local_studies(plan, restricted):
    pytest.importorskip("mcp")
    from faraday_compute.mcp import study as mcp_study
    from faraday_compute.mcp.operator import Problem

    _, cfg, target, _ = plan
    with TestClient(create_app(cfg)) as api:
        api.headers["Authorization"] = "Bearer " + cfg.token
        info = api.get(API).json()
    assert info["can_run"] is False
    assert info["can_approve_sagemaker"] is True
    op = SimpleNamespace(
        workspace="home", tenant=cfg.tenant, target="aws", request=AsyncMock(return_value=info)
    )
    assert asyncio.run(mcp_study.preview(op, JOB))["job"] == JOB
    info.update(can_run=True, can_approve_sagemaker=False)
    with pytest.raises(Problem, match="permission"):
        asyncio.run(mcp_study.preview(op, JOB))
    assert not (target / "approval").exists()


def test_mcp_discovery_without_restrictions(restricted):
    pytest.importorskip("mcp")
    from faraday_compute.mcp import server

    restricted.unlink()
    op = SimpleNamespace(private_studio=False, max_hold=None)
    info = asyncio.run(server.capabilities(op, None))
    assert set().union(*info["workflows"].values()) == set(server.TOOLS) - {"capabilities"}
    assert info["requires_approval"] == sorted(server.WRITES)
