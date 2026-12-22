"""No-spend customer operator checks using a local provider double."""

import asyncio
import json
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from datetime import UTC, datetime
from threading import Event

import pytest
from fastapi.testclient import TestClient
from test_customer_compute import connect
from test_managed_sagemaker import ACCOUNT
from test_managed_sagemaker import aws_managed as aws_managed
from test_workspace_mcp import operator, refused, stdio, tool
from typer.testing import CliRunner

from faraday_compute.api import create_app
from faraday_compute.managed_cli import managed

ROOT = "/v1/managed-runs"
VERIFY = ROOT + "/verify-connection"
PIN = "X-Faraday-Profile-SHA256"
READS = [
    "get_caller_identity",
    "get_public_access_block",
    "get_bucket_encryption",
    "get_bucket_location",
]


@pytest.fixture
def bound(aws_managed, monkeypatch, tmp_path):
    seed, _, cloud, request = aws_managed
    path, result = connect(seed, cloud, monkeypatch, tmp_path)
    assert result.exit_code == 0
    app = create_app(replace(seed.settings, managed_profile=path))
    runs = app.state.managed_runs
    monkeypatch.setattr(runs.controller, "accepting", lambda: True)
    api = TestClient(app, headers={"Authorization": "Bearer " + runs.settings.token})
    cloud.calls.clear()
    try:
        yield app, runs, api, cloud, request
    finally:
        runs.inference.close()


def test_operator_verification_is_pinned_and_reads_only(bound):
    _, runs, api, cloud, _ = bound
    backend = runs.controller.backend
    backend._guard_checks["existing-job"] = 1
    before = api.get(ROOT + "/catalog").json()
    digest = before["compute"]["profile_sha256"]
    headers = {PIN: digest}
    for invalid in ({}, {PIN: "a" * 64}, [(PIN, digest), (PIN, digest)]):
        assert api.post(VERIFY, headers=invalid).status_code == 409
    assert not cloud.calls
    response = api.post(VERIFY, headers=headers)
    assert response.status_code == 200, response.text
    assert response.headers["cache-control"] == "no-store"
    receipt = response.json()
    assert datetime.fromisoformat(receipt.pop("checked_at")).tzinfo == UTC
    assert receipt == dict(
        status="verified",
        customer_compute=before["customer_compute"],
        profile_sha256=digest,
        project=before["project"],
        checks=[
            "workload_identity",
            "bucket_owner",
            "bucket_region",
            "public_access_block",
            "encryption",
        ],
    )
    assert ACCOUNT not in response.text and runs.profile.compute.aws.bucket not in response.text
    assert [op for op, _ in cloud.calls] == READS
    assert all(payload["ExpectedBucketOwner"] == ACCOUNT for _, payload in cloud.calls[1:])
    assert backend._guard_checks == {"existing-job": 1}
    assert before == api.get(ROOT + "/catalog").json()
    assert not runs.list()["items"]

    profile = runs.settings.managed_profile
    untouched = profile.read_bytes()
    args = ["verify-connection", str(profile), "--workspace", "home", "--profile-sha256"]
    runner = CliRunner()
    for values in ([*args, "0" * 64], [*args[:3], "ws-" + "1" * 16, args[4], digest]):
        assert runner.invoke(managed, values).exit_code == 1
    assert [op for op, _ in cloud.calls] == READS
    cli = runner.invoke(managed, [*args, digest])
    assert cli.exit_code == 0, cli.output
    result = json.loads(cli.output)
    result.pop("checked_at")
    assert result == receipt
    assert profile.read_bytes() == untouched
    assert [op for op, _ in cloud.calls] == READS * 2


@pytest.mark.parametrize("failure", READS)
def test_operator_rechecks_drift_without_exposing_provider_errors(bound, monkeypatch, failure):
    _, runs, api, cloud, _ = bound
    headers = {PIN: runs.profile_sha256()}
    assert api.post(VERIFY, headers=headers).status_code == 200

    def changed(**kwargs):
        if failure == "get_caller_identity":
            return {"Account": "changed", "Arn": "do-not-display"}
        if failure == "get_bucket_location":
            return {"LocationConstraint": "different"}
        if failure == "get_public_access_block":
            return {"PublicAccessBlockConfiguration": {"BlockPublicAcls": False}}
        raise OSError("do-not-display")

    with monkeypatch.context() as m:
        m.setattr(cloud, failure, changed)
        bad = api.post(VERIFY, headers=headers)
        assert bad.status_code == 409
        assert "do-not-display" not in bad.text and ACCOUNT not in bad.text
    assert api.post(VERIFY, headers=headers).status_code == 200
    assert not runs.list()["items"]


def test_only_one_live_check_and_no_stale_success(bound, monkeypatch):
    _, runs, api, cloud, _ = bound
    pin = runs.profile_sha256()
    headers = {PIN: pin}
    entered, release = Event(), Event()
    original = cloud.get_bucket_location

    def pause(**kwargs):
        entered.set()
        assert release.wait(5)
        return original(**kwargs)

    monkeypatch.setattr(cloud, "get_bucket_location", pause)
    with ThreadPoolExecutor(max_workers=1) as pool:
        future = pool.submit(api.post, VERIFY, headers=headers)
        try:
            assert entered.wait(5)
            assert api.post(VERIFY, headers=headers).status_code == 409
            runs.profile.project = "different"
        finally:
            release.set()
        assert future.result(timeout=5).status_code == 409
    assert [op for op, _ in cloud.calls] == READS


def test_mcp_verification_reuses_selected_workspace_without_gpu(bound):
    app, runs, _, cloud, _ = bound

    async def exercise(remote):
        async with stdio(remote, runs.settings) as client:
            catalog = await tool(client, "training_catalog")
            digest = catalog["compute"]["profile_sha256"]
            await refused(client, "verify_compute_connection", profile_sha256="b" * 64)
            assert not cloud.calls
            result = await tool(client, "verify_compute_connection", profile_sha256=digest)
            assert result["customer_compute"] == catalog["customer_compute"]
            assert result["profile_sha256"] == digest and result["status"] == "verified"
            assert result["workspace_id"] == "home" and result["compute_target"] == "default"
            assert ACCOUNT not in str(result)

    with operator(runs.settings, active_app=app) as remote:
        asyncio.run(exercise(remote))
    assert [op for op, _ in cloud.calls] == READS
    assert not runs.list()["items"]


@pytest.mark.parametrize("stage", ["before_upload", "before_training"])
def test_verified_destination_drift_stops_dispatch(bound, monkeypatch, stage):
    _, runs, api, cloud, request = bound
    headers = {PIN: runs.profile_sha256()}
    assert api.post(VERIFY, headers=headers).status_code == 200
    response = api.post(ROOT, headers=headers, json=request.model_dump(mode="json"))
    assert response.status_code == 202, response.text
    run = response.json()["id"]
    changed = []
    original = cloud.get_bucket_location

    def check_location(**kwargs):
        if stage == "before_upload" or cloud.data:
            changed.append(True)
            return {"LocationConstraint": "changed"}
        return original(**kwargs)

    monkeypatch.setattr(cloud, "get_bucket_location", check_location)
    for _ in range(5):
        runs.controller.tick(run)
    assert changed
    assert bool(cloud.data) == (stage == "before_training")
    assert not any(op in {"create_training_job", "create_endpoint"} for op, _ in cloud.calls)
    end = runs.journal.get(run)
    assert end["phase"] == "failed" and end["result"]["cleanup_complete"]
    with runs.store.connection() as db:
        assert runs.journal.operation(db, run, "training/Job") is None


def test_stale_storage_rejects_new_work_before_budget_but_existing_receipts_replay(
    bound, monkeypatch
):
    _, runs, api, cloud, request = bound
    headers = {PIN: runs.profile_sha256()}
    before = api.get(ROOT + "/catalog").json()
    body = request.model_dump(mode="json")

    def stale(**kwargs):
        return {"LocationConstraint": "changed"}

    with monkeypatch.context() as m:
        m.setattr(cloud, "get_bucket_location", stale)
        assert api.post(ROOT, headers=headers, json=body).status_code == 409
    assert before == api.get(ROOT + "/catalog").json()
    assert not runs.list()["items"]
    created = api.post(ROOT, headers=headers, json=body)
    assert created.status_code == 202, created.text
    cloud.calls.clear()
    monkeypatch.setattr(cloud, "get_bucket_location", stale)
    assert api.post(ROOT, headers=headers, json=body).json()["id"] == created.json()["id"]
    assert api.post(ROOT, headers=headers, json={**body, "name": "different"}).status_code == 409
    assert not cloud.calls and len(runs.list()["items"]) == 1


def test_unknown_customer_job_is_recovered_without_duplicate_creation(bound, monkeypatch):
    _, runs, api, cloud, request = bound
    headers = {PIN: runs.profile_sha256()}
    response = api.post(ROOT, headers=headers, json=request.model_dump(mode="json"))
    assert response.status_code == 202
    run = response.json()["id"]
    cloud.accept_then_timeout = cloud.hidden = True
    for _ in range(3):
        runs.controller.tick(run)
    assert sum(op == "create_training_job" for op, _ in cloud.calls) == 1

    def forbidden(**kwargs):
        pytest.fail("Resolve the existing job before authorizing anything new")

    monkeypatch.setattr(cloud, "get_bucket_location", forbidden)
    cloud.hidden = False
    runs.controller.tick(run)
    assert runs.get(run)["phase"] == "training"
    assert sum(op == "create_training_job" for op, _ in cloud.calls) == 1
