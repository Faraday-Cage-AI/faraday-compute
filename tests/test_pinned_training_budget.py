"""Operator-approved single GPU ceilings, through admission, AWS contracts and stdio."""

import asyncio
import json
from decimal import Decimal

import pytest
from test_base_check import automatic_run, failed_endpoint
from test_managed_request_fit import limits
from test_managed_sagemaker import aws_managed as aws_managed
from test_managed_sagemaker import exported
from test_workspace_mcp import approval, managed_operator_settings, operator, stdio, tool

from faraday_compute.managed_models import ManagedRunCreate, ManagedRunOptions
from faraday_compute.managed_sagemaker_models import reviewed_rates
from faraday_compute.store import Conflict

L4, A10 = "ml.g6.xlarge", "ml.g5.xlarge"


@pytest.fixture
def priced(aws_managed, monkeypatch, tmp_path):
    runs, _, _, _ = aws_managed
    runs.profile.compute.per_run_overhead_usd = Decimal("0.1")
    path = tmp_path / "rates.json"
    monkeypatch.setenv("FARADAY_SAGEMAKER_RATES", str(path))

    def install(**changes):
        path.write_text(
            json.dumps(
                {
                    "region": "us-east-1",
                    "reviewed_on": "2026-12-22",
                    "training": {L4: "1.127", A10: "1.408"},
                    "serving": {L4: "1.1267", A10: "1.408"},
                    "pinned_training_hourly_usd": {L4: "1.127"},
                    **changes,
                }
            )
        )
        runs.rates = reviewed_rates(runs.profile.compute)

    install()
    return install


def test_caps_are_opt_in_bounded_and_do_not_reprice_other_lanes(aws_managed, priced):
    runs, _, cloud, source = aws_managed
    options = ManagedRunOptions(
        dataset=source.source.id,
        method="sft",
        name="check",
        serving_requests=0,
        stage_limit_seconds=60,
        instance_type=L4,
    )
    for cap in ({}, {A10: "1.407999"}, {L4: "1.126999"}, {L4: "1.515001"}, {"unknown": "1.2"}):
        with pytest.raises(ValueError):
            priced(pinned_training_hourly_usd=cap)
    with pytest.raises(ValueError):
        priced(serving={L4: "1.127001", A10: "1.408"})
    priced(pinned_training_hourly_usd=None)
    assert "pinned_training_hourly_usd" not in runs.rates
    assert "pinned_text_minimum" not in runs.catalog()
    assert runs.prepare(options)["compute_hold_usd"] == "1.665500"
    priced()
    for instance in (A10, None):
        other = options.model_copy(update={"instance_type": instance})
        assert runs.prepare(other)["compute_hold_usd"] == "1.665500"
    assert runs.prepare(options)["compute_hold_usd"] == "1.264568"
    assert runs._amounts(0, 60, serving_from=True, instance=L4)["serving"] == Decimal("0.882750")
    assert not runs.list()["items"] and not cloud.calls


def test_pinned_training_keeps_approval_and_both_placement_contracts(aws_managed, priced):
    runs, backend, cloud, source = aws_managed
    plan = runs.prepare(
        ManagedRunOptions(
            dataset=source.source.id, method="sft", name="pin", instance_type=L4, serving_requests=2
        )
    )
    request = ManagedRunCreate.model_validate(plan["request"])
    version = plan["workflow"]["version_sha256"]
    with pytest.raises(Conflict, match="workflow version"):
        runs.submit(request, "test")
    for change in (
        {"instance_type": None},
        {"instance_type": A10},
        {"max_serving_usd": request.max_serving_usd - Decimal(".000001")},
    ):
        with pytest.raises(Conflict, match="allowance"):
            runs.submit(request.model_copy(update=change), "test", reviewed_workflow=version)
    priced(pinned_training_hourly_usd={L4: "1.127", A10: "1.41"})
    with pytest.raises(Conflict, match="workflow changed"):
        runs.submit(request, "test", reviewed_workflow=version)
    assert not runs.list()["items"] and not cloud.calls
    priced()
    runs.submit(request, "test", reviewed_workflow=version)
    run, job = exported((runs, backend, cloud, request))
    assert job["ResourceConfig"]["InstancePreferences"] == [{"InstanceType": L4}]
    # exported() defaults to a simulated A10G result, which a pinned L4 run rejects.
    job["ResourceConfig"]["SelectedInstanceType"] = L4
    assert runs.catalog()["compute_allowance"]["held_usd"] == plan["compute_hold_usd"]
    for _ in range(6):
        runs.controller.tick(run["id"])
        if any(name == "create_endpoint" for name, _ in cloud.calls):
            break
    config = next(payload for name, payload in cloud.calls if name == "create_endpoint_config")
    assert config["ProductionVariants"][0]["InstancePools"] == [{"InstanceType": L4, "Priority": 1}]


def test_stdio_pinned_stage_suggestion_and_exact_hold(
    settings, aws_managed, priced, tmp_path, monkeypatch
):
    runs, _, cloud, original = aws_managed
    runs.profile.max_reserved_usd = Decimal("1.54625")
    settings = managed_operator_settings(settings, aws_managed, tmp_path, monkeypatch)
    options = dict(name="checked", dataset=original.source.id, method="sft", serving_requests=0)
    limits(runs, "1.54625", project="1.50")

    async def exercise(api):
        async with stdio(api, settings, max_hold="1.40") as client:
            catalog = await tool(client, "training_catalog")
            assert catalog["minimum_text_compute_usd"] == "1.665500"
            assert catalog["minimum_text_budget_blocks"]
            assert catalog["pinned_text_minimum"] == {
                "instance_type": L4,
                "minimum_text_compute_usd": "1.264568",
                "minimum_text_budget_blocks": [],
            }
            target = (await tool(client, "list_compute_targets"))["targets"][0]
            assert target["customer_preflight"]["minimum_text_instance_type"] == L4
            assert target["customer_preflight"]["minimum_compute_shortfall_usd"] == "0.000000"
            auto = await tool(client, "quote_training", **options, inspect_only=True)
            assert "stage_limit_seconds" not in auto["stage_budget"]
            blocked = await tool(
                client, "quote_training", **options, instance_type=L4, inspect_only=True
            )
            timing = blocked["stage_budget"]
            assert timing["minimum_compute_usd"] == "1.264568"
            assert timing["stage_limit_seconds"] == 276
            assert "approval_digest" not in blocked
            plan = await tool(
                client,
                "quote_training",
                **options,
                instance_type=L4,
                stage_limit_seconds=timing["stage_limit_seconds"],
            )
            assert plan["total_hold_usd"] == timing["total_hold_usd"]
            assert Decimal(plan["total_hold_usd"]) <= Decimal("1.4")
            assert plan["request"]["instance_type"] == L4
            assert not plan["reserved"] and not runs.list()["items"]
            await tool(client, "start_training", **approval(plan))
            assert len(runs.list()["items"]) == 1 and not cloud.calls
            assert runs.catalog()["compute_allowance"]["held_usd"] == plan["total_hold_usd"]

    with operator(settings) as api:
        asyncio.run(exercise(api))


@pytest.mark.parametrize("change", ["add", "remove", "edit", "serving", "training"])
def test_saved_capacity_retry_ignores_only_training_ceilings(aws_managed, priced, change):
    # A retry was approved before the operator restarted with a new rate file.
    if change == "add":
        priced(pinned_training_hourly_usd=None)
    fixture = automatic_run(aws_managed)

    def restart(runs, key):
        if change == "remove":
            priced(pinned_training_hourly_usd=None)
        elif change == "edit":
            priced(pinned_training_hourly_usd={L4: "1.20"})
        elif change in ("training", "serving"):
            priced(**{change: {L4: "1.12", A10: "1.408"}})
        else:
            priced()

    runs, cloud, key = failed_endpoint(fixture, requests=4, before_cleanup=restart)
    parent = runs.get(key)
    retry = parent["progress"]["capacity_retry"]
    if change in ("training", "serving"):
        assert retry == {"blocked": "review"}
        assert len(runs.journal.list()) == 1
    else:
        assert "run_id" in retry, retry
        child = runs.get(retry["run_id"])
        assert child["phase"] == "queued" and child["serving_from"] == key
        assert child["compute"][0]["held_usd"] == parent["workflow"]["limits_usd"]["capacity_retry"]
        assert len(runs.journal.list()) == 2
    assert not cloud.calls
