"""Storage estimates go through the same transaction as managed AWS compute."""

from datetime import date

import pytest
from pydantic import ValidationError
from test_checkpoint_comparison import update_record
from test_managed_sagemaker import (
    aws_managed as aws_managed,
)
from test_managed_sagemaker import (
    direct_output,
    evaluating,
    review_session,
)
from test_managed_sagemaker import (
    stopped_model as stopped_model,
)
from test_workspace_budget import change, policy

from faraday_compute import archive_budget
from faraday_compute import workspace_budget as monthly
from faraday_compute.managed_serving import SavedServing
from faraday_compute.managed_store import ManagedStore
from faraday_compute.store import Conflict

RATE = "1.024"  # The AWS fixture's 1 MiB publication bound reserves exactly $0.001.
SIZE = 1 << 20


@pytest.mark.parametrize("project", [False, True])
def test_storage_blocks_the_whole_plan_before_dispatch(aws_managed, project):
    runs, _, cloud, request = aws_managed
    limits = [{"project": runs.profile.project, "limit_usd": "5"}] if project else []
    change(runs.store, "10" if project else "5", archive_usd_per_gib_month=RATE, projects=limits)
    before = monthly.read(runs.store)
    quote = runs.prepare(request, include_blocked=True)
    assert quote["launch_blocked"] == {
        "reason": "project" if project else "workspace",
        "available_usd": "5.000000",
        "required_usd": "5.001000",
    }
    with pytest.raises(Conflict, match="Monthly"):
        runs.submit(request, "blocked")
    assert monthly.read(runs.store) == before and not cloud.calls
    assert not runs.list()["items"]


def test_retries_reset_repricing_and_cancel_before_any_upload(aws_managed):
    runs, _, cloud, request = aws_managed
    change(
        runs.store,
        "5.501",
        storage_reserve_usd=".50",
        archive_usd_per_gib_month=RATE,
        projects=[{"project": runs.profile.project, "limit_usd": "5.001"}],
    )
    run = runs.submit(request, "initial")
    assert runs.submit(request, "retry") == run
    summary = monthly.read(runs.store)
    assert summary["held_usd"] == "4.000000"
    assert summary["archive_bytes"] == summary["archive_pending_bytes"] == SIZE
    scoped = monthly.read(runs.store, include_projects=True)
    usage = scoped["project_usage"][0]
    assert usage["archive_reserve_usd"] == "0.001000"
    assert usage["archive_bytes"] == SIZE
    assert usage["held_usd"] == "4.000000"
    assert usage["project"] == runs.profile.project
    assert summary["pending_archives"] == 1 and not summary["verified_archives"]
    assert summary["archive_reserve_usd"] == "0.001000"
    assert summary["storage_reserve_usd"] == "0.500000"
    assert summary["available_usd"] == summary["projects"][0]["available_usd"] == "1.000000"
    with runs.store.connection() as db:
        db.execute("BEGIN")
        later = monthly.snapshot(db, at=date(2090, 2, 1))
        assert later["archive_reserve_usd"] == "0.001000"
    with pytest.raises(Conflict, match="archive rate"):
        change(runs.store, "6", expected_revision=1)
    cheaper = change(runs.store, "6", expected_revision=1, archive_usd_per_gib_month="0.512")
    assert cheaper["archive_reserve_usd"] == "0.000500"
    assert cheaper["history"][1]["policy"]["archive_usd_per_gib_month"] == RATE
    runs.stop(run["id"], "operator")
    runs.controller.tick(run["id"])
    stopped = monthly.read(runs.store)
    assert stopped["archive_bytes"] == 0 and stopped["held_usd"] == "4.000000"
    assert not cloud.calls


def test_verified_size_replaces_ceiling_and_reuse_never_counts_twice(stopped_model):
    runs, cloud, identifier = stopped_model
    with runs.store.connection() as db:
        size = runs.journal.operation(db, identifier, "candidate/Archive")["receipt"]["bytes"]
    unpriced = monthly.read(runs.store)
    assert unpriced["archive_bytes"] == size and unpriced["archive_usd_per_gib_month"] is None
    assert 0 < size < SIZE
    current = change(runs.store, "50", archive_usd_per_gib_month=RATE)
    assert current["archive_bytes"] == size and current["verified_archives"] == 1
    assert current["archive_pending_bytes"] == 0
    assert current["archive_reserve_usd"] == monthly.dollars((1000 * size + SIZE - 1) // SIZE)
    SavedServing(runs).submit(identifier, review_session(runs, identifier), "operator")
    assert monthly.read(runs.store)["archive_bytes"] == size
    with runs.store.connection() as db:
        db.execute("DELETE FROM managed_archive_holds")
    ManagedStore(runs.store, runs.settings.tenant)
    assert monthly.read(runs.store)["archive_bytes"] == size
    assert not cloud.calls


def test_training_archive_is_measured_only_after_receipt(aws_managed, monkeypatch):
    runs, _, cloud, _ = aws_managed
    change(runs.store, "20", archive_usd_per_gib_month=RATE)
    run, job, key = direct_output(aws_managed, monkeypatch)
    assert monthly.read(runs.store)["archive_pending_bytes"] == SIZE
    evaluating(aws_managed, monkeypatch, prepared=(run, job))
    shown = monthly.read(runs.store)
    assert shown["archive_bytes"] == cloud.data[key]["ContentLength"]
    assert shown["verified_archives"] == 1 and shown["pending_archives"] == 0


def test_legacy_untrusted_receipt_keeps_full_ceiling_and_missing_state_blocks(stopped_model):
    runs, cloud, identifier = stopped_model
    update_record(runs, identifier, lambda r: r["result"].pop("candidate_operations"))
    with runs.store.connection() as db:
        db.execute("DELETE FROM managed_archive_holds")
    ManagedStore(runs.store, runs.settings.tenant)
    info = change(runs.store, "20", archive_usd_per_gib_month=RATE)
    assert info["archive_pending_bytes"] == SIZE and info["verified_archives"] == 0
    with runs.store.connection() as db:
        db.execute("DELETE FROM managed_archive_holds")
    with runs.store.connection() as db, pytest.raises(Conflict, match="Incomplete archive"):
        monthly.require_funds(db, {runs.profile.project: 1})
    # An explicit admin opt-out keeps the original storage allowance independent.
    unpriced = change(
        runs.store,
        "20",
        expected_revision=1,
        storage_reserve_usd="1",
        archive_usd_per_gib_month=None,
    )
    assert unpriced["archive_accounting_unavailable"] and unpriced["available_usd"] == "15.000000"
    assert not cloud.calls


@pytest.mark.parametrize("rate", ["", "0", "0.00", "1e5", "01", "10000", "1.000000001", 1, True])
def test_invalid_archive_rate_never_applies(rate):
    with pytest.raises(ValidationError):
        monthly.Change(**policy(archive_usd_per_gib_month=rate))


def test_round_once_per_scope_without_under_reserving():
    assert archive_budget.price(1, "0.00000001") == 1
    assert archive_budget.price(100 * (1 << 30), "0.00000001") == 1
    assert archive_budget.price(100 * (1 << 30) + 1, "0.00000001") == 2
    assert archive_budget.price(64 * (1 << 30), "9999.99999999") == 640000000000


def test_rate_increase_invalidates_a_reviewed_training_workflow(aws_managed):
    runs, _, cloud, request = aws_managed
    change(runs.store, "20", archive_usd_per_gib_month=RATE)
    plan = runs.prepare(request)["workflow"]
    assert plan["limits_usd"]["archive"] == "0.001000"
    assert plan["limits_usd"]["combined"] == "5.001000"
    change(runs.store, "20", archive_usd_per_gib_month="2.048", expected_revision=1)
    with pytest.raises(Conflict, match="workflow changed"):
        runs.submit(request, "test", reviewed_workflow=plan["version_sha256"])
    assert not runs.list()["items"] and not cloud.calls


def test_archive_reserve_binds_mcp_approval_and_host_limit(
    settings, aws_managed, monkeypatch, tmp_path
):
    import asyncio
    from decimal import Decimal

    from test_workspace_mcp import managed_operator_settings, operator, stdio, tool

    runs, _, cloud, request = aws_managed
    settings = managed_operator_settings(settings, aws_managed, tmp_path, monkeypatch)
    change(runs.store, "20", archive_usd_per_gib_month=RATE)
    opts = dict(
        dataset=request.source.id,
        name="storage",
        model="tiny",
        method="sft",
        lora_rank=8,
        serving_requests=0,
    )

    async def exercise(api):
        async with stdio(api, settings, max_hold="10") as client:
            summary = (await tool(client, "list_budgets"))["workspace"]
            assert summary["archive_usd_per_gib_month"] == RATE
            quote = await tool(client, "quote_training", **opts)
            assert quote["workflow"]["limits_usd"]["archive"] == "0.001000"
            assert Decimal(quote["total_hold_usd"]) == Decimal(quote["compute_hold_usd"]) + Decimal(
                ".001"
            )
            assert "approval_digest" in quote
        async with stdio(api, settings, max_hold=quote["compute_hold_usd"]) as client:
            limited = await tool(client, "quote_training", **opts)
            assert limited["inspect_only"] and "approval_digest" not in limited

    with operator(settings) as api:
        asyncio.run(exercise(api))
    assert not runs.list()["items"] and not cloud.calls


def test_training_with_storage_races_inference_for_the_last_cent(aws_managed):
    import threading
    from concurrent.futures import ThreadPoolExecutor
    from uuid import uuid4

    from test_inference_budget import endpoint

    from faraday_compute.inference_models import InferenceError

    runs, _, cloud, request = aws_managed
    cfg = endpoint("fixture", "managed-inference")
    runs.inference.register(cfg)
    change(runs.store, "4.01", archive_usd_per_gib_month=RATE)
    without_requests = request.model_copy(update={"serving_requests": 0})
    # $4 of compute + $0.001 for the archive leaves only $0.009. A competing
    # full cent must not be admitted on an earlier balance.
    barrier = threading.Barrier(2)

    def race(kind):
        barrier.wait(timeout=10)
        try:
            if kind == "training":
                runs.submit(without_requests, kind)
            else:
                runs.inference._reserve(cfg, str(uuid4()), 1)
            return kind
        except (Conflict, InferenceError) as exc:
            assert "Monthly workspace" in str(exc)
            return "blocked"

    with ThreadPoolExecutor(2) as pool:
        result = list(pool.map(race, ("training", "other")))
    assert result.count("blocked") == 1
    info = monthly.read(runs.store)
    assert info["archive_bytes"] == (SIZE if "training" in result else 0)
    assert info["available_usd"] == ("0.009000" if "training" in result else "4.000000")
    assert not cloud.calls
