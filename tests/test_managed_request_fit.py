"""A lower inference count is only a suggestion until a separate preview and admission."""

import asyncio
from decimal import Decimal
from uuid import uuid4

import pytest
from test_managed_drafts import launch, saved_draft
from test_managed_sagemaker import aws_managed as aws_managed
from test_workspace_mcp import managed_operator_settings, operator, stdio, tool

from faraday_compute import workspace_budget as monthly
from faraday_compute.managed_models import ManagedRunOptions
from faraday_compute.managed_request_fit import request_fit
from faraday_compute.store import Conflict


def limits(runs, cap, *, project=None, storage="0"):
    monthly.save(
        runs.store,
        monthly.Change(
            expected_revision=monthly.read(runs.store)["revision"],
            limit_usd=cap,
            reset_day=1,
            storage_reserve_usd=storage,
            projects=[{"project": runs.profile.project, "limit_usd": project}] if project else [],
        ),
        "admin",
    )


def test_tightest_cap_wins_without_shortening_evaluation_or_reserving(aws_managed):
    runs, _, cloud, original = aws_managed
    limits(runs, "4.059999", project="4.03", storage=".03")
    before = monthly.read(runs.store)
    request = original.model_copy(update={"serving_requests": 1001})
    preview = runs.prepare(request, include_blocked=True)
    assert {x["reason"] for x in preview["launch_blockers"]} == {"requests", "workspace", "project"}
    assert preview["request_fit"] == {
        "serving_requests": 2,
        "inference_hold_usd": "0.020000",
        "total_hold_usd": "4.020000",
    }
    assert preview["request"]["serving_requests"] == 1001
    assert preview["reserved"] is False and preview["next_action"] == "recheck_capacity"
    with pytest.raises(Conflict):
        runs.prepare(request.model_copy(update={"serving_requests": 3}))
    smaller = request.model_copy(update={"serving_requests": 2})
    reviewed = runs.prepare(smaller, include_blocked=True)
    assert "request_fit" not in reviewed and "launch_blocked" not in reviewed
    assert reviewed["request"] == {**preview["request"], "serving_requests": 2}
    for stage in ["training", "evaluation"]:
        assert reviewed["workflow"]["stages"][stage] == preview["workflow"]["stages"][stage]
    assert reviewed["workflow"]["version_sha256"] != preview["workflow"]["version_sha256"]
    assert (
        reviewed["workflow"]["limits_usd"]["combined"] == preview["request_fit"]["total_hold_usd"]
    )
    assert before == monthly.read(runs.store) and not cloud.calls
    # A balance change between check and launch must still stop the same run.
    limits(runs, "4.01")
    with pytest.raises(Conflict, match="Monthly workspace"):
        runs.submit(smaller, "operator", reviewed_workflow=reviewed["workflow"]["version_sha256"])
    assert not runs.list()["items"] and not cloud.calls


def test_save_only_draft_preserves_steps_and_never_bypasses_compute(aws_managed):
    runs, _, cloud, source = aws_managed
    draft = saved_draft(runs, source)
    request = launch(
        draft,
        max_training_usd="2",
        max_serving_usd="2",
        training_timeout_seconds=600,
        serving_seconds=900,
        serving_requests=12,
    )

    def preview(value):
        return runs.prepare(value, include_blocked=True, draft_id=draft["id"])

    limits(runs, "4.009999")
    blocked = preview(request)
    assert blocked["request_fit"] == {
        "serving_requests": 0,
        "inference_hold_usd": "0.000000",
        "total_hold_usd": "4.000000",
    }
    saved = preview(request.model_copy(update={"serving_requests": 0}))
    assert "launch_blocked" not in saved and saved["save_after_evaluation"] is True
    assert saved["learning_draft"] == blocked["learning_draft"]
    assert saved["request"] == {**blocked["request"], "serving_requests": 0}
    assert saved["request"]["recipe"]["max_steps"] == 42
    assert saved["workflow"]["stages"]["evaluation"] == blocked["workflow"]["stages"]["evaluation"]
    limits(runs, "3.999999")
    assert "request_fit" not in preview(request)
    assert not runs.list()["items"] and not cloud.calls


def test_stdio_requotes_at_the_tighter_host_ceiling(settings, aws_managed, tmp_path, monkeypatch):
    runs, _, cloud, source = aws_managed
    settings = managed_operator_settings(settings, aws_managed, tmp_path, monkeypatch)
    options = dict(dataset=source.source.id, name="fit", model="tiny", method="sft")
    initial = runs.prepare(ManagedRunOptions(**options, serving_requests=5, id=uuid4()))
    compute = Decimal(initial["compute_hold_usd"])
    host_cap = str(compute + Decimal("0.029999"))

    async def exercise(api):
        async with stdio(api, settings, max_hold=host_cap) as client:
            host_only = await tool(client, "quote_training", serving_requests=5, **options)
            assert host_only["host_limit"]["status"] == "exceeds_limit"
            assert "approval_digest" not in host_only
            fit = host_only["request_fit"]
            assert fit["serving_requests"] == 2
            assert Decimal(fit["total_hold_usd"]) == compute + Decimal("0.02")
            limits(runs, str(compute + Decimal(".04")))
            quote = await tool(
                client, "quote_training", serving_requests=5, inspect_only=True, **options
            )
            assert quote["request_fit"] == fit
            assert quote["request"]["serving_requests"] == 5
            assert quote["launch_blocked"]["reason"] == "workspace"
            assert "approval_digest" not in quote
            reviewed = await tool(client, "quote_training", serving_requests=2, **options)
            assert reviewed["approval_digest"] and "request_fit" not in reviewed
            assert reviewed["run_id"] != quote["run_id"]
            assert reviewed["total_hold_usd"] == fit["total_hold_usd"]
            assert reviewed["request"]["evaluation"] == quote["request"]["evaluation"]
        assert not runs.list()["items"] and not cloud.calls

    with operator(settings) as api:
        asyncio.run(exercise(api))


def test_archive_and_scope_rounding_stay_in_the_plan():
    plan = {
        "serving_requests": 9,
        "limits_usd": {"requests": "0.000027", "combined": "4.000036", "archive": "0.000009"},
    }
    # Project storage rounding can differ by one microdollar from the whole workspace.
    blocks = [
        {"reason": "project", "required_usd": "4.000037", "available_usd": "4.000015"},
        {"reason": "workspace", "required_usd": "4.000036", "available_usd": "4.000023"},
    ]
    assert request_fit(plan, blocks) == {
        "serving_requests": 1,
        "total_hold_usd": "4.000012",
        "inference_hold_usd": "0.000003",
    }
    for reason in ["active_runs", "compute"]:
        assert request_fit(plan, [*blocks, {"reason": reason}]) is None
    assert request_fit(plan, blocks, host_cap=Decimal("4.000008")) is None
    assert request_fit(plan, []) is None
    assert request_fit({**plan, "serving_requests": 8}, blocks) is None
