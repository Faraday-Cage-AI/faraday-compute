"""A lower inference count is only a suggestion until a separate preview and admission."""

import asyncio
from decimal import Decimal
from uuid import uuid4

import pytest
from test_managed_drafts import launch, saved_draft
from test_managed_sagemaker import aws_managed as aws_managed
from test_workspace_mcp import managed_operator_settings, operator, stdio, tool

from faraday_compute import workspace_budget as monthly
from faraday_compute.managed_compute_budget import stage_budget
from faraday_compute.managed_models import ManagedRunCreate, ManagedRunOptions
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


def test_stage_budget_uses_the_last_affordable_second_and_preserves_held_out_data(aws_managed):
    runs, _, cloud, source = aws_managed
    options = dict(dataset=source.source.id, name="short", method="sft", model="tiny")

    def quote(**extra):
        return runs.prepare(ManagedRunOptions(**options, **extra), include_blocked=True)

    target = quote(serving_requests=0, stage_limit_seconds=387)
    minimum = quote(serving_requests=0, stage_limit_seconds=60)
    cost = Decimal(target["compute_hold_usd"])
    limits(runs, str(cost + Decimal(".03")), project=str(cost + Decimal(".01")), storage=".03")
    before = monthly.read(runs.store)
    blocked = quote(serving_requests=5)
    assert "request_fit" not in blocked
    assert blocked["stage_budget"] == {
        "minimum_compute_usd": minimum["compute_hold_usd"],
        "minimum_shortfall_usd": "0.000000",
        "stage_limit_seconds": 387,
        "serving_requests": 0,
        "compute_hold_usd": target["compute_hold_usd"],
        "total_hold_usd": target["compute_hold_usd"],
    }
    assert "launch_blocked" in quote(serving_requests=0, stage_limit_seconds=388)
    adjusted = quote(serving_requests=0, stage_limit_seconds=387)
    assert "stage_budget" not in adjusted and "launch_blocked" not in adjusted
    assert adjusted["save_after_evaluation"] is True
    for k in ("recipe", "evaluation", "model", "source"):
        assert adjusted["request"][k] == blocked["request"][k]
    for k in ("data", "training", "evaluation"):
        assert adjusted["workflow"]["stages"][k] == blocked["workflow"]["stages"][k]
    assert before == monthly.read(runs.store)
    limits(runs, str(cost + Decimal(".029999")), storage=".03")
    assert quote(serving_requests=0)["stage_budget"]["stage_limit_seconds"] == 386
    with pytest.raises(Conflict, match="Monthly workspace"):
        runs.submit(
            ManagedRunCreate.model_validate(adjusted["request"]),
            "operator",
            reviewed_workflow=adjusted["workflow"]["version_sha256"],
        )
    assert not cloud.calls and not runs.list()["items"]


def test_minimum_shortfall_retains_cleanup_and_does_not_suggest_a_run(aws_managed):
    runs, _, cloud, source = aws_managed

    def review(n):
        return runs.prepare(
            ManagedRunOptions(
                dataset=source.source.id,
                name="short",
                model="tiny",
                method="sft",
                serving_requests=n,
            ),
            include_blocked=True,
        )

    minimum = sum(runs._amounts(60, 60).values())
    limits(runs, str(minimum - Decimal(".000001")), project=str(minimum - Decimal(".05")))
    for count in [0, 5]:
        result = review(count)
        assert result["stage_budget"] == {
            "minimum_compute_usd": format(minimum, ".6f"),
            "minimum_shortfall_usd": "0.050000",
        }
        assert result["reserved"] is False
    limits(runs, str(minimum))
    assert review(5)["stage_budget"]["stage_limit_seconds"] == 60
    assert not cloud.calls and not runs.list()["items"]


def test_mcp_inspection_accounts_for_client_limit_without_an_approval(
    settings, aws_managed, tmp_path, monkeypatch
):
    runs, _, cloud, source = aws_managed
    settings = managed_operator_settings(settings, aws_managed, tmp_path, monkeypatch)
    options = dict(dataset=source.source.id, name="fit", model="tiny", method="sft")
    cap = str(sum(runs._amounts(255, 255).values()))
    limits(runs, str(sum(runs._amounts(400, 400).values())))

    async def exercise(api):
        async with stdio(api, settings, max_hold=cap) as client:
            blocked = await tool(
                client, "quote_training", **options, serving_requests=5, inspect_only=True
            )
            assert blocked["stage_budget"]["stage_limit_seconds"] == 255
            assert "approval_digest" not in blocked
            plan = await tool(
                client, "quote_training", **options, serving_requests=0, stage_limit_seconds=255
            )
            assert plan["total_hold_usd"] == blocked["stage_budget"]["total_hold_usd"] == cap
            assert plan["approval_digest"] and "stage_budget" not in plan
            assert (
                plan["request"]["serving_requests"] == 0
                and plan["request"]["serving_seconds"] == 255
            )
            assert plan["request"]["evaluation"] == blocked["request"]["evaluation"]
            assert plan["reserved"] is False
        assert not cloud.calls and not runs.list()["items"]

    with operator(settings) as api:
        asyncio.run(exercise(api))


def test_finished_holds_and_cleanup_can_leave_no_supported_time_limit():
    # Two 15-minute stages and 30 minutes of cleanup for each.
    plan = {"engine": "text", "limits_usd": {"combined": "2.422500", "requests": "0.050000"}}
    args = dict(
        rate=Decimal("1.515"), overhead=Decimal(".1"), cleanup=1800, training=900, serving=900
    )
    blocks = [{"reason": "compute", "required_usd": "2.372500", "shortfall_usd": "1.226998"}]
    assert stage_budget(plan, blocks, **args) == {
        "minimum_compute_usd": "1.665500",
        "minimum_shortfall_usd": "0.519998",
    }
    assert stage_budget(plan, [*blocks, {"reason": "active_runs"}], **args) is None
    assert stage_budget({**plan, "engine": "harbor"}, blocks, **args) is None
    assert stage_budget(plan, [], **args) is None
    assert stage_budget(plan, blocks, **{**args, "overhead": Decimal("0")}) is None


def test_stage_budget_treats_archive_and_request_costs_separately():
    plan = {
        "engine": "text",
        "limits_usd": {"combined": "2.452500", "requests": "0.050000", "archive": "0.030000"},
    }
    args = dict(
        rate=Decimal("1.515"), overhead=Decimal(".1"), cleanup=1800, training=900, serving=900
    )
    # Exactly 360 seconds at $1.918 plus the host's 3 cent archive reserve.
    blocks = [
        {"reason": "requests", "required_usd": "0.050000", "shortfall_usd": "0.03"},
        {"reason": "project", "required_usd": "2.452501", "shortfall_usd": "0.504499"},
        {"reason": "workspace", "required_usd": "2.452500", "shortfall_usd": "0.504500"},
    ]
    for amount, seconds in [("1.948", 360), ("1.947999", 359)]:
        fit = stage_budget(plan, blocks, host_cap=Decimal(amount), **args)
        assert fit["stage_limit_seconds"] == seconds
        assert Decimal(fit["total_hold_usd"]) == Decimal(fit["compute_hold_usd"]) + Decimal(".03")
        assert fit["serving_requests"] == 0
    # The shortest plan still includes storage and the stricter cap.
    assert (
        stage_budget(plan, blocks, host_cap=Decimal("1.680000"), **args)["minimum_shortfall_usd"]
        == "0.015500"
    )


def test_before_upload_mcp_and_api_show_same_minimum_as_real_quote(
    settings, aws_managed, tmp_path, monkeypatch
):
    runs, _, cloud, source = aws_managed
    settings = managed_operator_settings(settings, aws_managed, tmp_path, monkeypatch)
    options = dict(dataset=source.source.id, name="floor", model="tiny", method="sft")
    minimum = runs.prepare(
        ManagedRunOptions(**options, stage_limit_seconds=60, serving_requests=0),
        include_blocked=True,
    )["compute_hold_usd"]
    cap = str(Decimal(minimum) - Decimal(".000001"))

    async def exercise(api):
        catalog = api.get("/v1/managed-runs/catalog").json()
        assert catalog["minimum_text_compute_usd"] == minimum
        async with stdio(api, settings, max_hold=cap) as client:
            reported = await tool(client, "training_catalog")
            assert reported["minimum_text_compute_usd"] == minimum
            target = (await tool(client, "list_compute_targets"))["targets"][0]
            before = target["customer_preflight"]
            assert not before["ready_for_training_quote"]
            assert before["minimum_host_shortfall_usd"] == "0.000001"
            assert "insufficient_text_host_limit" in before["blockers"]
            assert "studio_path" not in before
            assert before["minimum_compute_shortfall_usd"] == "0.000000"
            assert not (await tool(client, "list_runs", kind="training"))["items"]
        assert (
            catalog["compute_allowance"]
            == api.get("/v1/managed-runs/catalog").json()["compute_allowance"]
        )

    with operator(settings) as api:
        asyncio.run(exercise(api))
    assert not runs.list()["items"] and not cloud.calls


def test_before_upload_monthly_minimum_matches_quote_across_clients(
    settings, aws_managed, tmp_path, monkeypatch
):
    import json

    from test_workspace_budget import change
    from typer.testing import CliRunner

    from faraday_compute.managed_cli import managed

    runs, _, cloud, source = aws_managed
    settings = managed_operator_settings(settings, aws_managed, tmp_path, monkeypatch)
    assert runs.catalog()["minimum_text_budget_blocks"] == []
    # Compute fits. The 1 MiB checkpoint puts the project one microdollar over.
    change(
        runs.store,
        "1.566500",
        storage_reserve_usd="0.10",
        archive_usd_per_gib_month="1.024",
        projects=[
            {"project": runs.profile.project, "limit_usd": "1.566499"},
            {"project": "other", "limit_usd": "0"},
        ],
    )
    before = monthly.read(runs.store)
    quote = runs.prepare(
        ManagedRunOptions(
            dataset=source.source.id,
            name="test",
            model="tiny",
            method="sft",
            stage_limit_seconds=60,
            serving_requests=0,
        ),
        include_blocked=True,
    )
    blocks = quote["launch_blockers"]
    assert [(b["reason"], b["required_usd"], b["shortfall_usd"]) for b in blocks] == [
        ("workspace", "1.566500", "0.100000"),
        ("project", "1.566500", "0.000001"),
    ]

    async def exercise(api):
        catalog = api.get("/v1/managed-runs/catalog").json()
        assert catalog["minimum_text_budget_blocks"] == blocks
        async with stdio(api, settings, max_hold="5") as client:
            assert (await tool(client, "training_catalog"))["minimum_text_budget_blocks"] == blocks
            target = (await tool(client, "list_compute_targets"))["targets"][0]
            preflight = target["customer_preflight"]
            assert not preflight["ready_for_training_quote"]
            assert preflight["minimum_text_budget_blocks"] == blocks
            assert preflight["studio_path"].startswith("/studio/budgets?")
            assert set(preflight["blockers"]) >= {
                "insufficient_text_workspace",
                "insufficient_text_project",
            }
            assert "insufficient_text_compute" not in preflight["blockers"]
            assert not (await tool(client, "list_runs", kind="training"))["items"]

    with operator(settings) as api:
        asyncio.run(exercise(api))
    monkeypatch.setattr("faraday_compute.config.Settings.from_env", lambda: settings)
    result = CliRunner().invoke(managed, ["training-minimum"])
    assert result.exit_code == 0, result.output
    report = json.loads(result.stdout)
    assert report["minimum_text_budget_blocks"] == blocks
    assert report["minimum_text_compute_usd"] == quote["compute_hold_usd"]
    assert report["project"] == runs.profile.project
    assert before == monthly.read(runs.store) and not runs.list()["items"] and not cloud.calls
    change(
        runs.store,
        "1.566500",
        expected_revision=1,
        archive_usd_per_gib_month="1.024",
        projects=[{"project": runs.profile.project, "limit_usd": "1.566500"}],
    )
    assert runs.catalog()["minimum_text_budget_blocks"] == []


def test_before_upload_accounting_failure_keeps_catalog_without_clearing_budget(
    aws_managed, monkeypatch
):
    runs, _, cloud, source = aws_managed
    limits(runs, "10")

    def incomplete(_):
        raise Conflict("Incomplete workspace budget accounting")

    monkeypatch.setattr(monthly, "snapshot", incomplete)
    catalog = runs.catalog()
    assert catalog["minimum_text_budget_blocks"] is None
    assert catalog["models"] and catalog["compute_allowance"]
    with pytest.raises(Conflict, match="Incomplete workspace"):
        runs.submit(source, "operator")
    assert not runs.list()["items"] and not cloud.calls


def test_before_upload_existing_hold_is_counted_once_after_cap_is_lowered(aws_managed):
    from test_workspace_budget import change

    runs, _, cloud, source = aws_managed
    runs.submit(source, "operator")
    change(
        runs.store,
        "4",
        archive_usd_per_gib_month="0.1005",
        projects=[{"project": runs.profile.project, "limit_usd": "3"}],
    )
    before = monthly.read(runs.store)
    blocks = runs.catalog()["minimum_text_budget_blocks"]
    # The second MiB costs 98 micros. Both scopes retain the prior $4 + 99 micros.
    assert [b["over_limit_usd"] for b in blocks] == ["0.000099", "1.000099"]
    assert [b["shortfall_usd"] for b in blocks] == ["1.565697", "2.565697"]
    assert all(b["available_usd"] == "0.000000" for b in blocks)
    assert before == monthly.read(runs.store) and not cloud.calls


def test_preflight_for_older_aws_operator_reports_both_limits_without_adding_them():
    from faraday_compute.mcp import compute, training
    from faraday_compute.mcp.operator import Problem

    class Older:
        async def request(self, path):
            assert path == "managed-runs/catalog"
            return catalog

    catalog = dict(
        execution="aws-sagemaker",
        project="orders",
        available=True,
        models=[],
        save_after_evaluation=True,
        synthetic_only=False,
        customer_uploads=True,
        compute_allowance=dict(
            active_runs=0, max_active_runs=1, history_full=False, available_usd="1.250000"
        ),
        training_options=[dict(method="sft", models=["tiny"])],
        compute_rate=dict(hourly_usd="1.515", cleanup_seconds=1800, run_overhead_usd="0.1"),
    )
    fresh = asyncio.run(training.training_catalog(Older(), None))
    assert fresh["minimum_text_compute_usd"] == "1.665500"
    assert "minimum_text_budget_blocks" not in fresh
    fresh["compute"] = dict(device="gpu", gpu_count=1)
    check = compute.customer_preflight(fresh, Decimal("1.5"))
    assert check["blockers"] == ["insufficient_text_compute", "insufficient_text_host_limit"]
    assert check["minimum_compute_shortfall_usd"] == "0.415500"
    assert check["minimum_host_shortfall_usd"] == "0.165500"
    fresh["compute_allowance"]["available_usd"] = "1.665500"
    assert compute.customer_preflight(fresh, Decimal("1.6655"))["ready_for_training_quote"]
    assert compute.customer_preflight(fresh, None)["blockers"] == ["starts_disabled"]
    catalog["minimum_text_budget_blocks"] = None
    unknown = asyncio.run(training.training_catalog(Older(), None))
    unknown["compute"] = fresh["compute"]
    assert (
        "monthly_budget_unavailable" in compute.customer_preflight(unknown, Decimal(5))["blockers"]
    )
    block = dict(
        reason="workspace",
        available_usd="0.000000",
        required_usd="1.665500",
        over_limit_usd="0.000000",
        shortfall_usd="1.665500",
    )
    for invalid in [
        [block, block],
        [dict(block, reason="compute")],
        [dict(block, shortfall_usd="1.665499")],
        [dict(block, required_usd="1.600000", shortfall_usd="1.600000")],
        [dict(block, other_project="secret")],
    ]:
        catalog["minimum_text_budget_blocks"] = invalid
        with pytest.raises((Problem, ValueError)):
            asyncio.run(training.training_catalog(Older(), None))
    catalog["minimum_text_compute_usd"] = "1.665499"
    with pytest.raises(Problem, match="rates changed"):
        asyncio.run(training.training_catalog(Older(), None))
    catalog["training_options"] = [dict(method="reward", models=["tiny"])]
    assert "minimum_text_compute_usd" not in asyncio.run(training.training_catalog(Older(), None))


def test_preflight_points_to_the_right_compute_owner_without_inventing_a_balance():
    from faraday_compute.mcp import compute

    class Catalog:
        target = "default"
        max_hold = Decimal(3)
        checkpoint_stores = {}
        budget_path = "/studio/budgets?workspace=home"

        async def check_session(self):
            pass

        async def request(self, path):
            assert path == "managed-runs/catalog"
            return catalog

    allowance = dict(active_runs=0, max_active_runs=1, history_full=False)
    catalog = dict(
        available=True,
        models=[],
        execution="aws-sagemaker",
        project="orders",
        synthetic_only=False,
        customer_uploads=True,
        save_after_evaluation=True,
        compute=dict(
            profile_sha256="a" * 64,
            device="gpu",
            gpu_count=1,
            serve_saved=True,
            workflow_training=True,
        ),
        compute_allowance=allowance,
        time_limits={"serving_seconds": 900},
        training_options=[dict(method="sft", models=["tiny"])],
        compute_rate=dict(hourly_usd="1.515", cleanup_seconds=1800, run_overhead_usd="0.1"),
        minimum_text_budget_blocks=[],
    )

    def preflight():
        target = asyncio.run(compute.describe(Catalog()))
        assert target["connected"]
        return target["customer_preflight"]

    for value in (None, "NaN", "1e9", True, "0.0000001", "1000000001", "-1"):
        if value is not None:
            allowance["available_usd"] = value
        result = preflight()
        assert result["operator_blockers"] == ["compute_allowance_unverified"]
        assert result["compute_next_step"] == "recheck_allowance"
        assert not result["ready_for_studio_quote"]
        assert result["minimum_text_compute_usd"] == "1.665500"
        assert (
            not {"minimum_compute_shortfall_usd", "compute_available_usd", "studio_path"}
            & result.keys()
        )

    allowance["available_usd"] = "0"
    assert preflight()["operator_blockers"] == ["no_compute_allowance"]
    allowance["available_usd"] = "1.546250"
    check = preflight()
    assert check["minimum_compute_shortfall_usd"] == "0.119250"
    assert check["compute_next_step"] == "contact_operator"
    assert "studio_path" not in check
    catalog["compute_holds"] = dict(active_usd="0.30", finished=dict(run_count=1, total_usd="0"))
    assert preflight()["compute_next_step"] == "recheck_after_run"
    catalog["compute_holds"]["finished"]["total_usd"] = "1.00"
    review = preflight()
    assert review["compute_next_step"] == "review_finished_holds"
    assert review["studio_path"] == Catalog.budget_path + "&review=compute"
    catalog["minimum_text_budget_blocks"] = None
    assert preflight()["studio_path"] == Catalog.budget_path
    catalog["minimum_text_budget_blocks"] = []
    allowance["available_usd"] = "1.665500"
    assert preflight()["ready_for_training_quote"]
    assert "compute_next_step" not in preflight()
