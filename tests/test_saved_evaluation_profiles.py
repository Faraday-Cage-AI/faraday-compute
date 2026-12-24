"""Exercise rechecks after an approved AWS pool change, with no provider calls."""

from decimal import Decimal
from uuid import uuid4

import pytest
from test_checkpoint_comparison import update_record
from test_managed_sagemaker import aws_managed as aws_managed
from test_managed_sagemaker import evaluating, exported
from test_matched_evaluation import grade

from faraday_compute.checkpoint_comparison import compare_matched, compare_models
from faraday_compute.managed_models import EvaluateSavedModel
from faraday_compute.managed_serving import SavedServing
from faraday_compute.model_inventory import ModelInventory
from faraday_compute.store import Conflict


def checkpoint(fixture, monkeypatch, weights, **changes):
    runs, backend, cloud, req = fixture
    settings = req.evaluation.model_copy(update={"max_samples": 10})
    job = req.model_copy(
        update={"id": uuid4(), "serving_requests": 0, "evaluation": settings, **changes}
    )
    chosen = (runs, backend, cloud, job)
    item, endpoint = evaluating(chosen, monkeypatch, prepared=exported(chosen, weights=weights))
    key = item["id"]
    runs.controller.tick(key)
    cloud.objects.pop(endpoint)
    for _ in range(5):
        runs.controller.tick(key)
    assert runs.get(key)["phase"] == "stopped"
    # Like exports from before workflow receipts were recorded.
    update_record(runs, key, lambda b: b.pop("workflow"))
    cloud.calls.clear()
    return key


def change_pool(runs):
    runs.profile = runs.profile.model_copy(deep=True)
    runs.profile.name = "current-pool"
    runs.profile.max_reserved_usd = Decimal("5")
    runs.profile.compute.aws.instance_types.append("ml.g5.2xlarge")
    runs.profile.compute.full_hourly_usd = Decimal("1.62")


@pytest.fixture
def old_pair(aws_managed, monkeypatch):
    runs, _, _, _ = aws_managed
    runs.profile.max_reserved_usd = Decimal("15")
    a, b = [checkpoint(aws_managed, monkeypatch, f"weights-{i}") for i in range(2)]
    change_pool(runs)
    return a, b


def request_for(quote, peer=None):
    return EvaluateSavedModel(
        target="checkpoint",
        id=uuid4(),
        match_with=peer,
        quote_sha256=quote["quote_sha256"],
        max_serving_usd=quote["max_serving_usd"],
        serving_seconds=900,
    )


def test_inventory_uses_approved_split_count_after_rotation(aws_managed, old_pair, monkeypatch):
    runs, _, cloud, _ = aws_managed
    a, _ = old_pair
    inventory = ModelInventory(runs)
    count = runs.journal.get(a)["source"]["counts"]["test"]
    assert inventory.get(a)["held_out_cases"] == count
    assert {item["held_out_cases"] for item in inventory.list()["items"]} == {count}

    def revoked(*args, **kwargs):
        raise Conflict("No longer available")

    monkeypatch.setattr(runs, "artifact_access", revoked)
    blocked = inventory.get(a)
    assert not blocked["access"]["allowed"] and "held_out_cases" not in blocked
    assert not cloud.calls


def test_individual_quote_is_admissible(aws_managed, old_pair, monkeypatch):
    runs, _, cloud, _ = aws_managed
    a, b = old_pair
    saved = SavedServing(runs)
    before = runs.journal.get(a)
    quote = saved.quote_evaluation(a, "checkpoint", 900)
    assert quote["serving_requests"] == 0
    assert not cloud.calls
    req = request_for(quote)
    child = saved.submit(a, req, "reviewer")
    record = runs.journal.get(child["id"])
    assert record["profile_digest"] == runs.profile_sha256() != before["profile_digest"]
    assert "evaluation_funding" not in record
    assert quote["profile_sha256"] == record["profile_digest"]
    assert quote["source_profile_sha256"] == before["profile_digest"]
    assert record["serving_from"]["source_profile_sha256"] == before["profile_digest"]
    assert saved.submit(a, req, "reviewer")["id"] == child["id"]
    assert not cloud.calls
    grade(aws_managed, monkeypatch, child["id"], True)
    check = compare_models(runs, a, b, latest=True)
    assert check["baseline"]["receipt_verified"]
    assert check["baseline"]["evaluation_run_id"] == child["id"]
    assert compare_matched(runs, a, b).baseline.state == "graded"
    assert saved.quote_evaluation(b, "checkpoint", 900, match_with=a)["remaining_checks"] == 1
    assert runs.journal.get(a) == before


def test_reuse_across_ten_pairs(aws_managed, monkeypatch):
    from itertools import combinations

    runs, _, cloud, _ = aws_managed
    runs.profile.max_reserved_usd = Decimal("30")
    exports = [checkpoint(aws_managed, monkeypatch, f"saved-{i}") for i in range(5)]
    old = runs.profile
    with runs.store.connection() as db:
        before = runs.journal.capacity(db, old)
    change_pool(runs)
    runs.profile.max_reserved_usd = Decimal("9")
    saved = SavedServing(runs)
    checks = {}
    total = Decimal("0")
    for i, key in enumerate(exports):
        q = saved.quote_evaluation(key, "checkpoint", 900)
        total += Decimal(q["max_serving_usd"])
        checks[key] = saved.submit(key, request_for(q), "reviewer")["id"]
        grade(aws_managed, monkeypatch, checks[key], i != 4)
    cloud.calls.clear()
    with runs.store.connection() as db:
        assert runs.journal.capacity(db, old) == before
        assert (
            Decimal(runs.journal.capacity(db, runs.profile)["available_usd"])
            == Decimal("9") - total
        )
    # Another pool change should not invalidate historical results.
    runs.profile = runs.profile.model_copy(deep=True, update={"name": "next-pool"})
    for a, b in combinations(exports, 2):
        pair = compare_matched(runs, a, b)
        assert pair.baseline.state == pair.candidate.state == "graded"
        assert pair.baseline.evaluation_run_id == checks[a]
        assert pair.candidate.evaluation_run_id == checks[b]
        assert pair.comparison.difference.accuracy_points == (-100 if b == exports[-1] else 0)
    assert not cloud.calls


def test_new_pool_cannot_reuse_old_approval_or_another_aws_boundary(aws_managed, old_pair):
    runs, _, cloud, _ = aws_managed
    a, b = old_pair
    saved = SavedServing(runs)
    original = runs.profile
    q = saved.quote_evaluation(a, "checkpoint", 900, match_with=b)
    runs.profile = original.model_copy(deep=True, update={"name": "another-pool"})
    with pytest.raises(Conflict, match="current serving limits"):
        saved.submit(a, request_for(q, b), "reviewer")
    for key in (
        "workload_role_arn",
        "execution_role_arn",
        "cleanup_role_arn",
        "bucket",
        "prefix",
        "region",
    ):
        runs.profile = original.model_copy(deep=True)
        aws = runs.profile.compute.aws
        setattr(aws, key, getattr(aws, key) + "other")
        for peer in (None, b):
            with pytest.raises(Conflict):
                saved.quote_evaluation(a, "checkpoint", 900, match_with=peer)
    runs.profile = original.model_copy(deep=True, update={"max_reserved_usd": Decimal("0.01")})
    blocked = saved.quote_evaluation(a, "checkpoint", 900, include_blocked=True)
    assert blocked["action"] == "blocked" and "quote_sha256" not in blocked
    assert not cloud.calls and len(runs.list()["items"]) == 2


@pytest.mark.parametrize("matched", [False, True])
def test_changed_source_pin_cannot_dispatch_or_score(aws_managed, old_pair, monkeypatch, matched):
    runs, _, cloud, _ = aws_managed
    a, b = old_pair
    saved = SavedServing(runs)
    q = saved.quote_evaluation(a, "checkpoint", 900, match_with=b if matched else None)
    child = saved.submit(a, request_for(q, b if matched else None), "reviewer")["id"]
    changed = runs.journal.get(child)
    changed["serving_from"]["source_profile_sha256"] = "7" * 64
    with pytest.raises(Conflict):
        saved.stage(changed)
    assert not cloud.calls
    grade(aws_managed, monkeypatch, child, False)
    assert compare_matched(runs, a, b).baseline.state == "graded"
    update_record(runs, child, lambda r: r["serving_from"].pop("source_profile_sha256"))
    with pytest.raises(Conflict):
        compare_matched(runs, a, b)


def test_grpo_export_retains_the_original_reward_provenance(aws_managed, monkeypatch):
    from test_managed_sagemaker import finish_reward_fixture

    from faraday_compute.managed_models import ManagedRunCreate, ManagedRunOptions

    runs, _, cloud, req = aws_managed
    runs.profile.max_reserved_usd = Decimal("20")
    preferences = ManagedRunOptions(
        name="preferences",
        dataset=req.source.id,
        method="reward",
        feedback_origin="synthetic",
        feedback_ref="synthetic-fixture",
    )
    reward = runs.submit(
        ManagedRunCreate.model_validate(runs.prepare(preferences)["request"]), "test"
    )["id"]
    finish_reward_fixture(runs, reward)
    name = "reward-" + reward
    recipe = req.recipe.model_copy(update={"method": "grpo"})
    a = checkpoint(aws_managed, monkeypatch, "rl-weights", recipe=recipe, reward_model=name)
    b = checkpoint(aws_managed, monkeypatch, "sft-weights")
    change_pool(runs)
    saved = SavedServing(runs)
    q = saved.quote_evaluation(a, "checkpoint", 900, match_with=b)
    child = saved.submit(a, request_for(q, b), "reviewer")["id"]
    assert runs.journal.get(child)["reward_binding"] == runs.journal.get(a)["reward_binding"]
    grade(aws_managed, monkeypatch, child, True)
    assert compare_matched(runs, a, b).baseline.state == "graded"
    with pytest.raises(Conflict, match="exact compute profile"):
        runs.submit(
            req.model_copy(update={"id": uuid4(), "recipe": recipe, "reward_model": name}), "test"
        )
    update_record(
        runs, reward, lambda r: r["result"]["training"].update(reward_model_sha256="9" * 64)
    )
    with pytest.raises(Conflict, match="training reward"):
        saved.quote_evaluation(a, "checkpoint", 900)
    assert not any(k == "create_training_job" for k, _ in cloud.calls)


def test_approval_pins_the_synthetic_export_and_current_profile(
    aws_managed, old_pair, monkeypatch, settings
):
    import asyncio

    from test_workspace_mcp import approval, operator, refused, stdio, tool

    from faraday_compute import api

    runs, _, cloud, _ = aws_managed
    a, b = old_pair
    monkeypatch.setattr(api, "ManagedRuns", lambda *args: runs)
    monkeypatch.setattr(api, "ManagedController", lambda *args: runs.controller)
    monkeypatch.setattr(runs.controller, "start", lambda: None)
    monkeypatch.setattr(runs.controller, "close", lambda: None)
    with operator(settings) as http:

        async def exercise():
            async with stdio(http, settings, max_hold="3") as client:
                args = dict(run_id=a, target="checkpoint", serving_seconds=420)
                await refused(
                    client,
                    "quote_recheck",
                    **args,
                    expected_profile_sha256=runs.journal.get(a)["profile_digest"],
                )
                plan = await tool(
                    client, "quote_recheck", **args, expected_profile_sha256=runs.profile_sha256()
                )
                assert plan["source_profile_sha256"] == runs.journal.get(a)["profile_digest"]
                assert plan["profile_sha256"] == runs.profile_sha256()
                assert plan["serving_seconds"] == 420 and plan["evaluation_floor_seconds"] >= 60
                assert "matched_test" not in plan and not cloud.calls
                changed = await tool(client, "quote_recheck", **args, match_with=b)
                assert changed["approval_digest"] != plan["approval_digest"]
                assert changed["source_profile_sha256"] == plan["source_profile_sha256"]
                launch = await tool(client, "start_recheck", **approval(plan))
                await refused(client, "start_recheck", **approval(plan))
                assert not cloud.calls
                grade(aws_managed, monkeypatch, launch["id"], True)
                updated = await tool(
                    client, "compare_models", baseline=a, candidate=b, matched=True
                )
                assert updated["baseline"]["state"] == "graded"
                assert updated["baseline"]["evaluation_run_id"] == launch["id"]

        asyncio.run(exercise())
