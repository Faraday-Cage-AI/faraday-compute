"""Exercise workflow revisions on the synthetic AWS backend. Never rent hardware."""

import asyncio
import json
from decimal import Decimal
from uuid import UUID, uuid4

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
from test_workspace_mcp import approval, managed_operator_settings, operator, refused, stdio, tool

from faraday_compute import workspace_budget as monthly
from faraday_compute.managed_controller import ManagedController
from faraday_compute.managed_models import ManagedRunCreate, ManagedRunOptions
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
    settings = managed_operator_settings(settings, aws_managed, tmp_path, monkeypatch)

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
            assert "studio_path" not in inspected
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


def test_overlapping_limits_share_one_read_only_preview(
    settings, aws_managed, monkeypatch, tmp_path
):
    runs, _, cloud, request = aws_managed
    runs.profile.max_reserved_usd = Decimal("4.01")
    runs.submit(request, "operator")
    settings = managed_operator_settings(settings, aws_managed, tmp_path, monkeypatch)
    monthly.save(
        runs.store,
        monthly.Change(
            expected_revision=0,
            limit_usd="3",
            reset_day=1,
            storage_reserve_usd="0",
            projects=[{"project": runs.profile.project, "limit_usd": "2"}],
        ),
        "admin",
    )
    before = monthly.read(runs.store)
    next_run = request.model_copy(update={"id": uuid4(), "serving_requests": 1001})
    payload = next_run.model_dump(mode="json")
    legacy = {"reason": "requests", "available_usd": "10.000000", "required_usd": "10.010000"}
    expected = [
        {**legacy, "over_limit_usd": "0.000000", "shortfall_usd": "0.010000"},
        {
            "reason": "workspace",
            "available_usd": "0.000000",
            "required_usd": "14.010000",
            "over_limit_usd": "1.000000",
            "shortfall_usd": "15.010000",
        },
        {
            "reason": "project",
            "available_usd": "0.000000",
            "required_usd": "14.010000",
            "over_limit_usd": "2.000000",
            "shortfall_usd": "16.010000",
        },
        {"reason": "active_runs"},
        {
            "reason": "compute",
            "available_usd": "0.010000",
            "required_usd": "4.000000",
            "over_limit_usd": "0.000000",
            "shortfall_usd": "3.990000",
        },
    ]

    async def exercise(api):
        for _ in range(2):
            result = (
                api.post(BASE + "/prepare?include_blocked=true", json=payload)
                .raise_for_status()
                .json()
            )
            assert result["launch_blocked"] == legacy
            assert result["launch_blockers"] == expected
            assert not result["reserved"] and result["next_action"] == "recheck_capacity"
        assert api.post(BASE + "/prepare", json=payload).status_code == 409
        headers = {PIN: result["workflow"]["version_sha256"]}
        assert api.post(BASE, json=payload, headers=headers).status_code == 409
        opts = dict(
            dataset=request.source.id, name="new", model="tiny", method="sft", serving_requests=1001
        )
        async with stdio(api, settings, max_hold="20") as client:
            plan = await tool(client, "quote_training", inspect_only=True, **opts)
            assert plan["launch_blocked"] == legacy
            assert plan["studio_path"] == "/studio/budgets?workspace=home"
            assert [issue["reason"] for issue in plan["launch_blockers"]] == [
                issue["reason"] for issue in expected
            ]
            assert not plan["reserved"] and "approval_digest" not in plan
            await refused(client, "quote_training", **opts)

    with operator(settings) as api:
        asyncio.run(exercise(api))
    assert monthly.read(runs.store) == before
    assert len(runs.list()["items"]) == 1 and not cloud.calls


def test_preview_uses_the_same_balances_as_capacity_after_reconciliation(aws_managed):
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


def test_review_offers_verified_weights_without_a_second_training_hold(stopped_model):
    runs, cloud, parent = stopped_model
    record = runs.journal.get(parent)
    request = ManagedRunCreate.model_validate(
        {**record["request"], "id": uuid4(), "name": "new", "serving_requests": 3}
    )
    before = runs.catalog()["compute_allowance"]
    preview = runs.prepare(request)
    reuse = preview["saved_model"]
    quote = SavedServing(runs).quote(parent, request.serving_seconds, 3)
    assert reuse == {
        "action": "start",
        "run_id": parent,
        "artifact_sha256": quote["artifact_sha256"],
        "serving_seconds": request.serving_seconds,
        "serving_requests": 3,
        "compute_hold_usd": quote["max_serving_usd"],
    }
    assert preview["reserved"] is False and "quote_sha256" not in reuse
    assert runs.catalog()["compute_allowance"] == before and not cloud.calls
    assert len(runs.list()["items"]) == 1
    for change in ({"evaluation": {"min_score": 0.99}}, {"recipe": {"lora_rank": 8}}):
        fresh = ManagedRunCreate.model_validate({**preview["request"], **change})
        assert "saved_model" not in runs.prepare(fresh)
    saved = runs.prepare(request.model_copy(update={"serving_requests": 0}))["saved_model"]
    assert saved["action"] == "saved" and saved["run_id"] == parent
    child = SavedServing(runs).submit(parent, review_session(runs, parent), "operator")
    busy = runs.prepare(request, include_blocked=True)
    assert busy["launch_blocked"]["reason"] == "active_runs"
    assert busy["saved_model"]["action"] == "wait"
    assert busy["saved_model"]["run_id"] == parent
    assert busy["saved_model"]["session_id"] == child["id"]
    assert busy["saved_model"]["compute_hold_usd"] == "0.000000"
    assert len(runs.list()["items"]) == 2 and not cloud.calls


def test_review_finds_active_model_instead_of_requesting_another_gpu(aws_managed, monkeypatch):
    runs, _, cloud, request = aws_managed
    parent, _ = evaluating(aws_managed, monkeypatch)
    runs.controller.tick(parent["id"])
    assert runs.get(parent["id"])["phase"] == "serving"
    cloud.calls.clear()
    request = request.model_copy(update={"id": uuid4()})
    preview = runs.prepare(request, include_blocked=True)
    assert preview["saved_model"]["action"] == "reuse"
    assert preview["saved_model"]["session_id"] == parent["id"]
    assert preview["saved_model"]["compute_hold_usd"] == "0.000000"
    assert not cloud.calls


@pytest.fixture
def saved_training_offer(aws_managed, settings, tmp_path, monkeypatch, request):
    runs, backend, cloud, template = aws_managed
    runs.profile.max_active_runs = request.param
    options = dict(
        dataset=template.source.id,
        model="tiny",
        method="sft",
        name="orders",
        max_steps=2,
        serving_requests=4,
    )
    expanded = runs._expand(ManagedRunOptions(**options))
    runs, cloud, parent = stopped_model.__wrapped__((runs, backend, cloud, expanded), monkeypatch)
    settings = managed_operator_settings(settings, aws_managed, tmp_path, monkeypatch)
    return runs, cloud, options, parent, settings


@pytest.mark.parametrize("saved_training_offer", [1], indirect=True)
def test_mcp_handoff_reuses_matching_weights_under_separate_approval(saved_training_offer):
    runs, cloud, options, parent, settings = saved_training_offer

    async def exercise(api):
        review = api.post(BASE + "/prepare", json=options).raise_for_status().json()
        async with stdio(api, settings, max_hold="10") as client:
            inspected = await tool(client, "quote_training", **options, inspect_only=True)
            assert "approval_digest" not in inspected
            match = inspected["saved_model"]
            assert match == review["saved_model"]
            assert match["run_id"] == parent and match["action"] == "start"
            retrain = await tool(client, "quote_training", **options)
            await refused(client, "start_serving", **approval(retrain))
            serving = await tool(
                client,
                "quote_serving",
                **{key: match[key] for key in ("run_id", "serving_seconds", "serving_requests")},
            )
            assert serving["artifact_sha256"] == match["artifact_sha256"]
            assert serving["compute_hold_usd"] == match["compute_hold_usd"]
            assert float(serving["total_hold_usd"]) < float(inspected["total_hold_usd"])
            assert len(runs.list()["items"]) == 1 and not cloud.calls
            session = await tool(client, "start_serving", **approval(serving))
            assert session["serving_from"] == parent
            await refused(client, "start_serving", **approval(serving))
        async with stdio(api, settings, max_hold="10") as client:
            preview = await tool(client, "quote_training", inspect_only=True, **options)
            assert preview["saved_model"]["action"] == "wait"
            assert preview["saved_model"]["session_id"] == session["id"]
            assert preview["launch_blocked"]["reason"] == "active_runs"
            assert len(runs.list()["items"]) == 2
            assert not cloud.calls

    with operator(settings) as api:
        asyncio.run(exercise(api))


def test_missing_or_invalid_evidence_never_suggests_a_session(stopped_model):
    runs, cloud, parent = stopped_model
    previous = runs.journal.get(parent)
    request = ManagedRunCreate.model_validate({**previous["request"], "id": uuid4()})
    assert "saved_model" in runs.prepare(request)
    with runs.store.connection() as db:
        db.execute(
            "DELETE FROM managed_operations WHERE run_id=? AND name='candidate/Archive'", (parent,)
        )
    assert "saved_model" not in runs.prepare(request)
    with runs.store.connection() as db:
        db.execute("UPDATE managed_runs SET body='bad' WHERE id=?", (parent,))
    assert "saved_model" not in runs.prepare(request)
    assert not cloud.calls


def test_match_survives_pagination_but_not_source_or_runtime_changes(
    settings, aws_managed, stopped_model, monkeypatch
):
    runs, cloud, parent = stopped_model
    original = runs.journal.get(parent)
    request = ManagedRunCreate.model_validate({**original["request"], "id": uuid4()})
    # A long run list should not hide an older passing model.
    for _ in range(101):
        queued = runs.submit(request.model_copy(update={"id": uuid4()}), "operator")
        runs.stop(queued["id"], "operator")
        runs.controller.tick(queued["id"])
        assert not cloud.calls
        for hold in queued["compute"]:
            runs.journal.reconcile(
                queued["id"],
                hold["stage"],
                Decimal(0),
                "fixture canceled before dispatch",
                0,
                "test",
            )
    assert parent not in {r["id"] for r in runs.list()["items"]}
    assert runs.prepare(request)["saved_model"]["run_id"] == parent
    with monkeypatch.context() as change:
        change.setattr("faraday_compute.managed_workflow.harness", lambda *_: ("text", "f" * 64))
        assert "saved_model" not in runs.prepare(request)
    *_, changed = orders(settings, aws_managed)
    assert "saved_model" not in runs.prepare(changed.model_copy(update={"id": uuid4()}))
    assert not cloud.calls


@pytest.mark.parametrize("saved_training_offer", [2], indirect=True)
def test_session_traffic_does_not_change_an_explicit_training_approval(saved_training_offer):
    runs, cloud, options, parent, settings = saved_training_offer

    async def exercise(api):
        async with stdio(api, settings, max_hold="10") as client:
            quote = await tool(client, "quote_training", **options)
            assert quote["saved_model"]["action"] == "start"
            session = SavedServing(runs).submit(parent, review_session(runs, parent), "other")
            updated = await tool(client, "quote_training", **options, inspect_only=True)
            assert updated["saved_model"]["action"] == "wait"
            assert updated["saved_model"]["session_id"] == session["id"]
            assert updated["total_hold_usd"] == quote["total_hold_usd"]
            run = await tool(client, "start_training", **approval(quote))
            assert run["id"] == UUID(quote["run_id"]).hex
            assert run.get("serving_from") is None
            await refused(client, "start_training", **approval(quote))
            assert len(runs.list()["items"]) == 3 and not cloud.calls

    with operator(settings) as api:
        asyncio.run(exercise(api))
