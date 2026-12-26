"""Exercise rechecks after an approved AWS pool change, with no provider calls."""

from decimal import Decimal
from uuid import uuid4

import pytest
from test_checkpoint_comparison import update_record
from test_managed_sagemaker import aws_managed as aws_managed
from test_managed_sagemaker import evaluating, exported
from test_matched_evaluation import grade

from faraday_compute.checkpoint_comparison import compare_matched, compare_models
from faraday_compute.checkpoint_plan import plan_checks
from faraday_compute.managed_models import EvaluateSavedModel
from faraday_compute.managed_serving import SavedServing
from faraday_compute.model_inventory import ModelInventory
from faraday_compute.store import Conflict


def checkpoint(fixture, monkeypatch, weights, *, legacy=True, **changes):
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
    if legacy:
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
    saved = SavedServing(runs)
    # A 5 USD pool cannot cover the default holds. A shorter plan fits.
    preview = plan_checks(saved, exports)
    assert Decimal(preview["standard"]["shortfall_usd"]) > 0
    assert preview["shorter"]["shortfall_usd"] == "0.000000"
    assert len(preview["checks"]) == 5
    assert not cloud.calls
    runs.profile.max_reserved_usd = Decimal("9")
    checks = {}
    total = Decimal("0")
    for i, key in enumerate(exports):
        q = saved.quote_evaluation(key, "checkpoint", 900)
        review = plan_checks(saved, exports)
        assert Decimal(review["standard"]["hold_usd"]) == (5 - i) * Decimal(q["max_serving_usd"])
        assert [c["state"] for c in review["checks"]] == ["graded"] * i + ["needs_check"] * (5 - i)
        total += Decimal(q["max_serving_usd"])
        checks[key] = saved.submit(key, request_for(q), "reviewer")["id"]
        with pytest.raises(Conflict, match="active session"):
            plan_checks(saved, exports)
        grade(aws_managed, monkeypatch, checks[key], i != 4)
    # A low score still counts. Never offer a paid reroll based on the grade.
    done = plan_checks(saved, exports)
    assert done["standard"] == {"hold_usd": "0.000000", "shortfall_usd": "0.000000"}
    assert done["shorter"] is None
    assert [c["evaluation_run_id"] for c in done["checks"]] == list(checks.values())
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
                before = runs.list()
                runs.serving_digest = "sha256:" + "c" * 64
                review = await tool(client, "compare_models", baseline=a, candidate=b, matched=True)
                assert review["baseline"]["refresh_reason"] == "execution_changed"
                assert review["baseline"]["evaluation_run_id"] == launch["id"]
                legacy = http.get(f"/v1/trained-models/{a}/compare/{b}/matched").json()
                assert legacy["baseline"]["state"] == "retry"
                assert "refresh_reason" not in legacy["baseline"]
                current = await tool(client, "quote_recheck", **args, match_with=b)
                assert current["remaining_checks"] == 2
                assert Decimal(current["remaining_hold_usd"]) == 2 * Decimal(
                    current["total_hold_usd"]
                )
                assert runs.list() == before

        asyncio.run(exercise())


def test_plan_api_mcp(aws_managed, old_pair, monkeypatch, settings):
    import asyncio

    from test_workspace_mcp import operator, refused, stdio, tool

    from faraday_compute import api

    runs, _, cloud, _ = aws_managed
    a, b = old_pair
    monkeypatch.setattr(api, "ManagedRuns", lambda *args: runs)
    monkeypatch.setattr(api, "ManagedController", lambda *args: runs.controller)
    monkeypatch.setattr(runs.controller, "start", lambda: None)
    monkeypatch.setattr(runs.controller, "close", lambda: None)
    before = runs.list()
    with operator(settings) as http:
        path = f"/v1/managed-runs/{a}/recheck-plan?candidate="
        pin = {"X-Faraday-Profile-SHA256": runs.profile_sha256()}
        assert http.get(path + b).status_code == 409
        assert http.get(path + a, headers=pin).status_code == 409
        assert http.get(path + b, headers={"X-Faraday-Profile-SHA256": "1" * 64}).status_code == 409
        response = http.get(path + b, headers=pin)
        assert response.status_code == 200 and "no-store" in response.headers["Cache-Control"]
        expected = response.json()
        assert "settings_sha256" not in expected
        detailed = http.get(path + b + "&include_execution=true", headers=pin).json()
        expected["settings_sha256"] = detailed["settings_sha256"]
        assert detailed == expected
        assert not expected["reserved"] and not expected["serving_requests"]
        assert "quote_sha256" not in response.text and "approval_digest" not in response.text
        for row in expected["checks"]:
            assert row["state"] == "needs_check"
            for opt in ("standard", "shorter"):
                limit = row[opt]
                quote = SavedServing(runs).quote_evaluation(
                    row["run_id"], "checkpoint", limit["seconds"]
                )
                assert Decimal(limit["hold_usd"]) == Decimal(quote["max_serving_usd"])

        async def exercise():
            async with stdio(http, settings, max_hold="0.1") as client:
                params = dict(baseline=a, candidate=b, plan_checks=True)
                review = await tool(client, "compare_models", **params)
                assert review == dict(expected, workspace_id="home", compute_target="default")
                pair = await tool(client, "compare_models", **params, matched=True)
                assert pair["remaining_checks"] == 2
                assert pair["shorter"]["seconds"] < pair["standard"]["seconds"]
                for name in ("standard", "shorter"):
                    assert Decimal(pair[name]["remaining_hold_usd"]) == 2 * Decimal(
                        pair[name]["hold_usd"]
                    )
                    assert pair[name]["host_limit"]["status"] == "exceeds_limit"
                await refused(client, "compare_models", **params, additional_candidates=[a])

        asyncio.run(exercise())
    assert not cloud.calls and before == runs.list()


def test_changed_ordinary_grade_invalidates_an_open_quote(aws_managed, old_pair, monkeypatch):
    runs, _, cloud, _ = aws_managed
    a, b = old_pair
    saved = SavedServing(runs)
    q = saved.quote_evaluation(a, "checkpoint", 900)
    stale = request_for(q)
    check = saved.submit(a, request_for(q), "first-reviewer")
    grade(aws_managed, monkeypatch, check["id"], False)
    cloud.calls.clear()
    before = runs.list()
    with pytest.raises(Conflict, match="Review the current"):
        saved.submit(a, stale, "second-reviewer")
    assert plan_checks(saved, [a, b])["checks"][0]["state"] == "graded"
    assert saved.quote_evaluation(a, "checkpoint", 900)["previous_grade"] == check["id"]
    assert before == runs.list() and not cloud.calls


@pytest.mark.parametrize("change", ["limits", "partial", "access", "weights"])
def test_plan_requires_every_export_to_be_eligible(aws_managed, old_pair, monkeypatch, change):
    runs, _, cloud, _ = aws_managed
    a, b = old_pair
    if change == "limits":
        update_record(runs, b, lambda r: r["request"]["evaluation"].update(max_tokens=16))
    elif change == "partial":
        update_record(runs, b, lambda r: r["result"]["evaluation"].update(total=1, passed=1))
    elif change == "weights":
        digest = runs.journal.get(a)["result"]["artifact"]["model_sha256"]
        update_record(runs, b, lambda r: r["result"]["artifact"].update(model_sha256=digest))
    else:
        original = runs.artifact_access

        def deny(parent, **kwargs):
            if parent["id"] == b:
                raise Conflict("No longer available")
            return original(parent, **kwargs)

        monkeypatch.setattr(runs, "artifact_access", deny)
    with pytest.raises(Conflict):
        plan_checks(SavedServing(runs), [a, b])
    assert not cloud.calls


@pytest.fixture
def recovered_pair(aws_managed, monkeypatch):
    """Same synthetic cases, different settings, and both kinds of capacity recovery."""
    from test_base_check import failed_endpoint, start
    from test_managed_sagemaker import review_session

    runs, backend, cloud, req = aws_managed
    runs.profile.max_reserved_usd = Decimal("30")
    originals = []
    for tokens, threshold, count in [(256, 0.9, 0), (32, 1.0, 4)]:
        settings = req.evaluation.model_copy(
            update={"max_tokens": tokens, "min_score": threshold, "max_samples": 10}
        )
        recipe = req.recipe.model_copy(update={"max_length": 512 if tokens == 32 else 2048})
        job = req.model_copy(update={"id": uuid4(), "evaluation": settings, "recipe": recipe})
        _, _, key = failed_endpoint(
            (runs, backend, cloud, job), requests=count, weights=f"recovered-{tokens}"
        )
        originals.append(key)
    a, b = originals
    private = start(runs, a, "checkpoint")
    grade(aws_managed, monkeypatch, private, True)
    session = SavedServing(runs).submit(b, review_session(runs, b, requests=4), "operator")
    _, endpoint = evaluating(aws_managed, monkeypatch, prepared=(session, None))
    child = session["id"]
    runs.controller.tick(child)
    assert runs.get(child)["phase"] == "serving"
    runs.stop(child, "operator")
    runs.controller.tick(child)
    cloud.objects.pop(endpoint)
    for _ in range(6):
        runs.controller.tick(child)
    assert runs.journal.get(child)["result"]["cleanup_complete"]
    cloud.calls.clear()
    return a, b, private, child


def test_mcp_recovers_the_first_scores_without_hiding_a_mismatch(
    aws_managed, recovered_pair, monkeypatch, settings
):
    import asyncio

    from test_workspace_mcp import operator, stdio, tool

    from faraday_compute import api

    runs, _, cloud, _ = aws_managed
    a, b, private, peer = recovered_pair
    monkeypatch.setattr(api, "ManagedRuns", lambda *args: runs)
    monkeypatch.setattr(api, "ManagedController", lambda *args: runs.controller)
    monkeypatch.setattr(runs.controller, "start", lambda: None)
    monkeypatch.setattr(runs.controller, "close", lambda: None)
    before = runs.list()
    with operator(settings) as http:

        async def exercise():
            async with stdio(http, settings, max_hold="3") as client:
                ids = dict(baseline=a, candidate=b)
                original = await tool(client, "compare_models", **ids, latest=False)
                assert not original["latest"] and "missing_scores" in original["reasons"]
                result = await tool(client, "compare_models", **ids)
                assert result["latest"] and result["difference"] is None
                assert result["reasons"] == ["different_settings"]
                for side, key in ((result["baseline"], private), (result["candidate"], peer)):
                    assert side["receipt_verified"] and side["evaluation_run_id"] == key
                    assert side["scores"]["total"] == 10
                review = await tool(client, "compare_models", **ids, matched=True)
                assert review["baseline"]["state"] == "ready"
                assert review["candidate"]["state"] == "graded"
                assert review["candidate"]["evaluation_run_id"] == peer
                quote = await tool(
                    client,
                    "quote_recheck",
                    run_id=a,
                    target="checkpoint",
                    match_with=b,
                    serving_seconds=900,
                )
                assert quote["remaining_checks"] == 1
                assert quote["max_input_tokens"] == review["max_input_tokens"] == 512
                assert quote["total_hold_usd"] == quote["remaining_hold_usd"]

        asyncio.run(exercise())
    assert not cloud.calls and runs.list() == before


def test_mcp_recovery_checks_both_reads(aws_managed, recovered_pair):
    import asyncio
    from types import SimpleNamespace
    from unittest.mock import AsyncMock

    from faraday_compute.mcp import serving

    runs, _, cloud, _ = aws_managed
    a, b, _, _ = recovered_pair
    args = serving.Compare(baseline=a, candidate=b)
    original = compare_models(runs, a, b)
    checked = compare_models(runs, a, b, latest=True)

    async def exercise():
        # A different export on the second read must never be presented as recovery.
        changed = {**checked, "candidate": {**checked["candidate"], "model_sha256": "0" * 64}}
        op = SimpleNamespace(request=AsyncMock(side_effect=[original, changed]))
        with pytest.raises(serving.Problem, match="verify the recovered scores"):
            await serving.compare_models(op, args)

        # One parent has a grade AND a later recheck. Keep that parent score
        # rather than silently switching the pair to the latest session.
        from faraday_compute.checkpoint_comparison import Observation, _compare

        graded = Observation.model_validate(checked["baseline"])
        previous = graded.model_copy(
            update={
                "evaluation_run_id": a,
                "scores": graded.scores.model_copy(
                    update={"serving_charge": None, "recorded_usd_per_correct": None}
                ),
            }
        )
        mixed = _compare(previous, Observation.model_validate(original["candidate"]), False)
        op.request = AsyncMock(return_value=mixed.model_dump(mode="json"))
        reply = await serving.compare_models(op, args)
        assert not reply["latest"] and reply["baseline"]["evaluation_run_id"] == a
        assert op.request.await_count == 1

    asyncio.run(exercise())
    assert not cloud.calls


def test_match_recovered_grades_after_pool_change(aws_managed, recovered_pair, monkeypatch):
    runs, _, cloud, _ = aws_managed
    a, b, private, peer = recovered_pair
    saved = SavedServing(runs)
    old = runs.profile
    originals = [runs.journal.get(i) for i in recovered_pair]
    with runs.store.connection() as db:
        previous = runs.journal.capacity(db, old)
    stale = request_for(saved.quote_evaluation(a, "checkpoint", 900, match_with=b), b)
    change_pool(runs)
    with pytest.raises(Conflict):
        saved.submit(a, stale, "reviewer")
    for key in (a, b):
        with pytest.raises(Conflict):
            saved.quote_evaluation(key, "checkpoint", 900)
        with pytest.raises(Conflict):
            saved.quote(key, 900, 1)
    q = saved.quote_evaluation(a, "checkpoint", 900, match_with=b)
    assert q["remaining_checks"] == 1 and q["serving_requests"] == 0
    assert q["remaining_hold_usd"] == q["max_serving_usd"]
    assert q["matched_test"]["settings"]["max_tokens"] == 32
    assert q["source_profile_sha256"] == originals[0]["profile_digest"]
    assert q["profile_sha256"] == runs.profile_sha256()
    body = request_for(q, b)
    new = saved.submit(a, body, "reviewer")["id"]
    assert saved.submit(a, body, "reviewer")["id"] == new
    run = runs.journal.get(new)
    assert "evaluation_funding" not in run and not run["request"]["serving_requests"]
    assert run["serving_from"]["source_profile_sha256"] == originals[0]["profile_digest"]
    assert run["profile_digest"] == runs.profile_sha256()
    assert not cloud.calls
    grade(aws_managed, monkeypatch, new, True)
    report = compare_matched(runs, a, b)
    assert report.comparison.difference.accuracy_points == 0
    assert report.candidate.evaluation_run_id == peer
    assert report.baseline.evaluation_run_id == new != private
    with runs.store.connection() as db:
        assert runs.journal.capacity(db, old) == previous
        assert Decimal(runs.journal.capacity(db, runs.profile)["held_usd"]) == Decimal(
            q["max_serving_usd"]
        )
    assert [runs.journal.get(i) for i in recovered_pair] == originals
    assert not ModelInventory(runs).get(a)["serving"]["available"]


def test_recovered_pair_requires_both_receipts_and_an_approved_destination(
    aws_managed, recovered_pair, monkeypatch
):
    runs, _, cloud, _ = aws_managed
    a, b, private, peer = recovered_pair
    saved = SavedServing(runs)
    change_pool(runs)
    active = runs.profile

    def quote():
        return saved.quote_evaluation(a, "checkpoint", 900, match_with=b, include_blocked=True)

    before = runs.list()
    runs.profile = active.model_copy(deep=True, update={"max_reserved_usd": Decimal("0.01")})
    blocked = quote()
    assert blocked["action"] == "blocked" and "quote_sha256" not in blocked
    for key in ("account_id", "region", "execution_role_arn", "bucket", "prefix"):
        runs.profile = active.model_copy(deep=True)
        aws = runs.profile.compute.aws
        setattr(aws, key, getattr(aws, key) + "1")
        with pytest.raises(Conflict):
            quote()
    runs.profile = active
    body = request_for(quote(), b)
    lookup = runs.journal.operation
    for key in (private, peer):

        def missing(db, identifier, stage, key=key):
            return (
                None
                if (identifier, stage) == (key, "evaluation")
                else lookup(db, identifier, stage)
            )

        monkeypatch.setattr(runs.journal, "operation", missing)
        with pytest.raises(Conflict, match="recovered score"):
            quote()
        with pytest.raises(Conflict, match="recovered score"):
            saved.submit(a, body, "reviewer")
    assert not cloud.calls and before == runs.list()


def test_matched_review_after_serving_worker_changes(aws_managed, monkeypatch):
    runs, _, cloud, req = aws_managed
    runs.profile.max_reserved_usd = Decimal("15")
    strict = req.evaluation.model_copy(update={"max_samples": 10, "max_tokens": 32})
    a = checkpoint(aws_managed, monkeypatch, "strict", legacy=False, evaluation=strict)
    b = checkpoint(aws_managed, monkeypatch, "long", legacy=False)
    saved = SavedServing(runs)
    stale = saved.quote_evaluation(b, "checkpoint", 900, match_with=a)
    assert stale["remaining_checks"] == 1
    before = runs.list()
    runs.serving_digest = "sha256:" + "c" * 64
    review = compare_matched(runs, a, b)
    assert review.baseline.state == "retry" and review.baseline.evaluation_run_id == a
    assert review.baseline.refresh_reason == "execution_changed"
    assert review.candidate.state == "ready" and review.comparison is None
    q = saved.quote_evaluation(b, "checkpoint", 900, match_with=a)
    assert q["remaining_checks"] == 2
    assert Decimal(q["remaining_hold_usd"]) == 2 * Decimal(q["max_serving_usd"])
    with pytest.raises(Conflict, match="current serving limits"):
        saved.submit(b, request_for(stale, a), "operator")
    assert not cloud.calls and runs.list() == before
    # A failed gate still counts. Only the older worker needs another check.
    right = saved.submit(b, request_for(q, a), "operator")["id"]
    with pytest.raises(Conflict, match="finish"):
        saved.quote_evaluation(a, "checkpoint", 900, match_with=b)
    grade(aws_managed, monkeypatch, right, False)
    with pytest.raises(Conflict, match="already been graded"):
        saved.quote_evaluation(b, "checkpoint", 900, match_with=a)
    q = saved.quote_evaluation(a, "checkpoint", 900, match_with=b)
    assert q["remaining_checks"] == 1 and q["previous_attempt"] == a
    left = saved.submit(a, request_for(q, b), "operator")["id"]
    grade(aws_managed, monkeypatch, left, True)
    done = compare_matched(runs, a, b)
    assert done.comparison.difference.accuracy_points == -100
    assert [done.baseline.evaluation_run_id, done.candidate.evaluation_run_id] == [left, right]
    assert compare_models(runs, a, b)["reasons"] == ["different_settings"]


def test_plan_counts_only_incompatible_workers_and_preserves_complete_history(
    aws_managed, monkeypatch
):
    runs, _, cloud, _ = aws_managed
    runs.profile.max_reserved_usd = Decimal("18")
    a = checkpoint(aws_managed, monkeypatch, "older", legacy=False)
    runs.serving_digest = "sha256:" + "c" * 64
    b = checkpoint(aws_managed, monkeypatch, "current", legacy=False)
    saved = SavedServing(runs)
    before = runs.list()
    assert compare_models(runs, a, b)["reasons"] == ["different_settings"]
    for ids, states in [([a, b], ["needs_check", "graded"]), ([b, a], ["graded", "needs_check"])]:
        plan = plan_checks(saved, ids)
        assert [row["state"] for row in plan["checks"]] == states
        assert plan["settings_sha256"] == compare_models(runs, a, b)["candidate"]["settings_sha256"]
        assert [row["run_id"] for row in plan["checks"]] == ids
    quote = saved.quote_evaluation(a, "checkpoint", 900)
    assert Decimal(plan["standard"]["hold_usd"]) == Decimal(quote["max_serving_usd"])
    assert not cloud.calls and before == runs.list()
    child = saved.submit(a, request_for(quote), "operator")["id"]
    grade(aws_managed, monkeypatch, child, False)
    cloud.calls.clear()
    runs.serving_digest = "sha256:" + "d" * 64
    done = plan_checks(saved, [a, b])
    assert done["standard"]["hold_usd"] == "0.000000"
    assert done["settings_sha256"] == plan["settings_sha256"]
    assert compare_matched(runs, a, b).comparison.difference.accuracy_points == 100
    with pytest.raises(Conflict, match="already been graded"):
        saved.quote_evaluation(a, "checkpoint", 900, match_with=b)
    assert not cloud.calls


def test_different_input_limits_require_pair_instead_of_ordinary_checks(aws_managed, monkeypatch):
    runs, _, cloud, req = aws_managed
    runs.profile.max_reserved_usd = Decimal("12")
    a = checkpoint(aws_managed, monkeypatch, "first", legacy=False)
    recipe = req.recipe.model_copy(update={"max_length": req.recipe.max_length * 2})
    b = checkpoint(aws_managed, monkeypatch, "second", legacy=False, recipe=recipe)
    saved = SavedServing(runs)
    before = runs.list()
    with pytest.raises(Conflict, match="different input limits"):
        plan_checks(saved, [a, b])
    q = saved.quote_evaluation(b, "checkpoint", 900, match_with=a)
    assert q["remaining_checks"] == 1 and q["max_input_tokens"] == req.recipe.max_length
    assert not cloud.calls and runs.list() == before


def test_shared_input_limit_applies_only_to_the_approved_pair(aws_managed, monkeypatch):
    from copy import deepcopy

    from faraday_compute import matched_evaluation
    from faraday_compute.inference_capacity import input_limit

    runs, _, cloud, req = aws_managed
    runs.profile.max_reserved_usd = Decimal("15")
    short = req.recipe.model_copy(update={"max_length": 512})
    strict = req.evaluation.model_copy(
        update={"max_samples": 10, "max_tokens": 32, "min_score": 1.0}
    )
    a = checkpoint(aws_managed, monkeypatch, "short", legacy=False, recipe=short, evaluation=strict)
    b = checkpoint(aws_managed, monkeypatch, "long", legacy=False)
    originals = [runs.journal.get(k) for k in (a, b)]
    saved = SavedServing(runs)
    review = compare_matched(runs, a, b)
    assert review.max_input_tokens == 512
    assert review.baseline.state == "graded" and review.candidate.state == "ready"
    quote = saved.quote_evaluation(b, "checkpoint", 900, match_with=a)
    assert quote["remaining_checks"] == 1 and quote["max_input_tokens"] == 512
    assert quote["matched_test"]["settings"]["max_tokens"] == 32
    assert not cloud.calls
    key = saved.submit(b, request_for(quote, a), "operator")["id"]
    child = runs.journal.get(key)
    assert child["request"]["recipe"] == originals[1]["request"]["recipe"]
    assert input_limit(child) == 512 and input_limit(originals[1]) == 2048
    altered = deepcopy(child)
    altered["serving_from"]["matched_input_tokens"] = 1024
    with pytest.raises(Conflict, match="reviewed pair"):
        matched_evaluation.verify(altered, originals[1], originals[0], review.matched_test)
    del altered["serving_from"]["matched_input_tokens"]
    with pytest.raises(Conflict, match="reviewed pair"):
        matched_evaluation.verify(altered, originals[1], originals[0], review.matched_test)
    grade(aws_managed, monkeypatch, key, True)
    done = compare_matched(runs, b, a)
    assert done.comparison.difference.accuracy_points == 0
    assert done.comparison.baseline.scores.total == 10
    assert done.comparison.baseline.evaluation_run_id == key
    assert [runs.journal.get(k) for k in (a, b)] == originals
    assert "max_input_tokens" not in saved.quote_evaluation(b, "checkpoint", 900)


def test_pair_specific_grade_after_grader_update(aws_managed, old_pair, monkeypatch):
    from faraday_compute import managed_workflow

    runs, _, cloud, _ = aws_managed
    a, b = old_pair
    saved = SavedServing(runs)
    prior = saved.quote_evaluation(a, "checkpoint", 900, match_with=b)
    key = saved.submit(a, request_for(prior, b), "operator")["id"]
    grade(aws_managed, monkeypatch, key, False)
    cloud.calls.clear()
    assert compare_matched(runs, a, b).baseline.state == "graded"
    code = managed_workflow._code
    monkeypatch.setattr(managed_workflow, "_code", lambda *args: {**code(*args), "version": 2})
    review = compare_matched(runs, a, b)
    assert review.baseline.refresh_reason == "grader_changed"
    assert review.baseline.evaluation_run_id == key
    current = saved.quote_evaluation(a, "checkpoint", 900, match_with=b)
    assert current["remaining_checks"] == 2 and current["previous_attempt"] == key
    assert not cloud.calls
