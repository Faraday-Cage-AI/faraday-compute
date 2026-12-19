"""Exercise workflow revisions on the synthetic AWS backend. Never rent hardware."""

import asyncio
import json
from dataclasses import replace
from uuid import uuid4

import pytest
from test_managed_orders import orders
from test_managed_sagemaker import (
    aws_managed as aws_managed,
)
from test_managed_sagemaker import (
    evaluating,
    review_session,
)
from test_managed_sagemaker import (
    stopped_model as stopped_model,
)
from test_workspace_mcp import approval, operator, refused, stdio, tool

from faraday_compute.managed_controller import ManagedController
from faraday_compute.managed_models import ManagedRunCreate
from faraday_compute.managed_serving import SavedServing
from faraday_compute.store import Conflict

PIN = "X-Faraday-Workflow-SHA256"
BASE = "/v1/managed-runs"


def test_change_only_invalidates_dependent_stages(settings, aws_managed):
    # Two approved datasets, with a common workspace, policy and registered model.
    runs, _, cloud, original = aws_managed
    *_, other = orders(settings, aws_managed)
    runs.profile.max_active_runs = 2
    preview = runs.prepare(original)
    assert preview["reserved"] is False
    assert preview["next_action"] == "approve_training_and_serving"
    plan = preview["workflow"]
    assert plan["limits_usd"] == {
        "training": "2.000000",
        "evaluation_and_serving": "2.000000",
        "requests": "1.000000",
        "combined": "5.000000",
    }
    assert plan["model_sha256"] == runs.profile.models[0].sha256
    assert plan["test_file_sha256"] and plan["harness_sha256"]
    assert "arn:" not in json.dumps(plan) and str(settings.data_dir) not in json.dumps(plan)
    run = runs.submit(original, "operator", reviewed_workflow=plan["version_sha256"])
    assert run["workflow"] == plan

    def check(changes, expected):
        request = ManagedRunCreate.model_validate(
            {**preview["request"], "id": uuid4(), "name": "another", **changes}
        )
        result = runs.prepare(request, compare_to=run["id"])
        comparison = result["workflow_changes"]
        assert comparison["changed"] == expected
        assert comparison["run_id"] == run["id"]
        assert comparison["profile_changed"] is False
        assert (plan == result["workflow"]) == (not expected)
        if expected:
            with pytest.raises(Conflict, match="workflow changed"):
                runs.submit(request, "operator", reviewed_workflow=plan["version_sha256"])

    check({}, [])
    check({"max_training_usd": "3"}, ["budget"])
    check({"serving_requests": 0}, ["deployment", "budget"])
    check({"evaluation": {"min_score": 0.99}}, ["evaluation", "deployment"])
    check({"recipe": {"lora_rank": 8}}, ["training", "evaluation", "deployment"])
    check({"source": other.source}, ["data", "training", "evaluation", "deployment"])
    assert len(runs.list()["items"]) == 1
    assert not cloud.calls


def test_workflow_checks_runtime_before_dispatch_and_keeps_old_receipt(aws_managed, monkeypatch):
    runs, _, cloud, request = aws_managed
    plan = runs.prepare(request)["workflow"]
    version = plan["version_sha256"]
    run = runs.submit(request, "operator", reviewed_workflow=version)
    monkeypatch.setattr("faraday_compute.managed_controller.harness", lambda *_: ("text", "f" * 64))
    runs.controller.tick(run["id"])
    current = runs.get(run["id"])
    assert current["phase"] == "stopping"
    assert "evaluation code changed" in current["progress"]["reason"]
    assert current["workflow"] == plan
    assert current["next_action"] == "wait_for_cleanup"
    assert runs.submit(request, "operator", reviewed_workflow=version) == current
    with pytest.raises(Conflict, match="workflow changed"):
        runs.submit(request, "operator", reviewed_workflow="f" * 64)
    assert not cloud.calls


def test_failed_release_cannot_publish_or_approve_a_restart(aws_managed, monkeypatch):
    runs, backend, cloud, request = aws_managed
    runs.profile.max_active_runs = 2
    # Preserve the currently deployed endpoint when its replacement fails.
    initial, old_key = evaluating(aws_managed, monkeypatch)
    runs.controller.tick(initial["id"])
    current = runs.get(initial["id"])
    assert current["phase"] == "serving"
    second = request.model_copy(update={"id": uuid4()})
    plan = runs.prepare(second)["workflow"]
    run, key = evaluating((runs, backend, cloud, second), monkeypatch, pass_gate=False)
    ident = run["id"]
    for _ in range(3):
        runs.controller.tick(ident)
    cloud.objects.pop(key)
    for _ in range(5):
        runs.controller.tick(ident)
    result = runs.get(ident)
    assert result["workflow"] == plan and result["next_action"] == "review_failed_check"
    assert "endpoint" not in result["progress"]
    assert runs.get(current["id"]) == current
    assert cloud.objects[old_key]["EndpointStatus"] == "InService"
    with runs.store.connection() as db:
        active = db.execute("SELECT name FROM inference_endpoints WHERE enabled=1").fetchall()
        assert [r["name"] for r in active] == [current["progress"]["endpoint"]["model"]]
    with pytest.raises(Conflict, match="passing evaluation"):
        SavedServing(runs).quote(ident, 900, 3)


def test_restart_reuses_training_but_checks_release_again(stopped_model):
    runs, cloud, parent = stopped_model
    original = runs.get(parent)
    assert original["next_action"] == "review_serving_quote"
    body = review_session(runs, parent)
    session = SavedServing(runs).submit(parent, body, "operator")
    status = runs.get(session["id"], compare_to=parent)
    assert status["workflow_changes"]["changed"] == ["deployment", "budget"]
    assert status["workflow"]["limits_usd"]["training"] == "0.000000"
    assert "evaluation" not in status["progress"]
    assert original == runs.get(parent) and not cloud.calls


def test_workflow_through_api_and_stdio(settings, aws_managed, monkeypatch, tmp_path):
    runs, backend, cloud, request = aws_managed
    path = tmp_path / "managed.json"
    path.write_text(runs.profile.model_dump_json())
    settings = replace(settings, managed_profile=path)

    # Serve the real authenticated API with an inert worker and the fake cloud.
    def controller(managed):
        worker = ManagedController(managed, backend)
        worker.accepting = lambda: True
        worker.start = lambda: None
        return worker

    monkeypatch.setattr("faraday_compute.api.ManagedController", controller)

    async def exercise(api):
        payload = request.model_dump(mode="json")
        preview = api.post(BASE + "/prepare", json=payload).raise_for_status().json()
        version = preview["workflow"]["version_sha256"]
        for pin in ({PIN: "a" * 64}, {PIN: ""}, [(PIN, version), (PIN, version)]):
            assert api.post(BASE, json=payload, headers=pin).status_code == 409
        assert not runs.list()["items"]
        headers = {PIN: version}
        saved = api.post(BASE, json=payload, headers=headers).raise_for_status().json()
        assert api.post(BASE, json=payload, headers=headers).json() == saved
        opts = {
            "dataset": request.source.id,
            "name": "new",
            "model": "tiny",
            "method": "sft",
            "lora_rank": 8,
            "serving_requests": 0,
            "compare_to": saved["id"],
        }
        async with stdio(api, settings, max_hold="10") as client:
            await refused(client, "quote_training", **{**opts, "compare_to": "../other"})
            inspected = await tool(client, "quote_training", inspect_only=True, **opts)
            assert inspected["launch_blocked"] == {"reason": "active_runs"}
            assert inspected["next_action"] == "recheck_capacity"
            assert "approval_digest" not in inspected
            await refused(client, "quote_training", **opts)
            runs.stop(saved["id"], "test")
            runs.controller.tick(saved["id"])
            assert runs.get(saved["id"])["phase"] == "stopped"
            quote = await tool(client, "quote_training", **opts)
            assert inspected["workflow"] == quote["workflow"]
            assert quote["workflow_changes"]["changed"] == [
                "training",
                "evaluation",
                "deployment",
                "budget",
            ]
            assert quote["workflow"]["limits_usd"]["combined"] == quote["total_hold_usd"]
            assert quote["next_action"] == "approve_training"
            assert len(runs.list()["items"]) == 1
            started = await tool(client, "start_training", **approval(quote))
            await refused(client, "start_training", **approval(quote))
            identifier = started["id"]
        # A fresh MCP process can inspect the saved version without the approval cache.
        async with stdio(api, settings) as second:
            state = await tool(second, "training_status", run_id=identifier, compare_to=saved["id"])
            assert state["workflow"] == started["workflow"] == quote["workflow"]
            assert state["workflow_changes"] == quote["workflow_changes"]
            assert state["next_action"] == "monitor_run"
            await refused(second, "training_status", run_id=identifier, compare_to=str(uuid4()))
        assert len(runs.list()["items"]) == 2 and not cloud.calls

    with operator(settings) as api:
        asyncio.run(exercise(api))


def test_interrupted_release_is_never_replayed(aws_managed, monkeypatch):
    runs, backend, _, _ = aws_managed
    run, _ = evaluating(aws_managed, monkeypatch)
    ident = run["id"]
    stored = runs.journal.get(ident)
    with runs.store.connection() as db:
        db.execute("BEGIN IMMEDIATE")
        runs.journal.intent(
            db,
            stored,
            "evaluation",
            {
                "dataset_sha256": stored["workflow"]["test_file_sha256"],
                "artifact_sha256": stored["result"]["artifact"]["sha256"],
                **stored["request"]["evaluation"],
            },
        )
    monkeypatch.setattr(backend, "completion", lambda *_: pytest.fail("Repeated evaluation"))
    replacement = ManagedController(runs, backend)
    replacement.tick(ident)
    recovered = runs.get(ident)
    assert recovered["phase"] == "stopping"
    assert "interrupted" in recovered["progress"]["reason"]
    assert recovered["workflow"] == stored["workflow"]
    assert "endpoint" not in recovered["progress"]


@pytest.mark.parametrize("reason", ["compute", "requests"])
def test_inspect_without_capacity_never_relaxes_admission(aws_managed, reason):
    runs, _, cloud, request = aws_managed
    if reason == "compute":
        runs.profile.max_reserved_usd = request.max_training_usd
    else:
        request = request.model_copy(update={"serving_requests": 1001})
    preview = runs.prepare(request, include_blocked=True)
    assert preview["reserved"] is False
    assert preview["launch_blocked"] == {
        "reason": reason,
        "available_usd": "2.000000" if reason == "compute" else "10.000000",
        "required_usd": "4.000000" if reason == "compute" else "10.010000",
    }
    assert preview["next_action"] == "recheck_capacity"
    with pytest.raises(Conflict, match="budget"):
        runs.prepare(request)
    with pytest.raises(Conflict, match="budget"):
        runs.submit(request, "operator", reviewed_workflow=preview["workflow"]["version_sha256"])
    assert not runs.list()["items"] and not cloud.calls


def test_preview_uses_the_same_balances_as_capacity_after_reconciliation(aws_managed):
    from decimal import Decimal

    runs, _, cloud, request = aws_managed
    prior = runs.submit(request, "operator")
    runs.stop(prior["id"], "test")
    runs.controller.tick(prior["id"])
    candidate = request.model_copy(update={"id": uuid4(), "max_training_usd": Decimal("5")})

    def inspect():
        plan = runs.prepare(candidate, include_blocked=True)
        catalog = runs.catalog()
        assert plan["allowances"] == {
            name: catalog[name]
            for name in ("compute_allowance", "compute_holds", "inference_allowance")
        }
        assert plan["reserved"] is False
        return plan

    blocked = inspect()
    assert blocked["launch_blocked"]["available_usd"] == "6.000000"
    runs.journal.reconcile(prior["id"], "training", Decimal(0), "test-no-work", 0, "tester")
    refreshed = inspect()
    assert "launch_blocked" not in refreshed
    assert refreshed["allowances"]["compute_allowance"]["available_usd"] == "8.000000"
    assert refreshed["workflow"] == blocked["workflow"]
    assert "allowances" not in runs.prepare(candidate)
    assert len(runs.list()["items"]) == 1 and not cloud.calls
