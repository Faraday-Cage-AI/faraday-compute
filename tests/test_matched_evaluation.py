"""Matched private evaluations of two saved checkpoints, with simulated AWS."""

from decimal import Decimal
from uuid import uuid4

import pytest
from test_base_check import failed_endpoint
from test_managed_sagemaker import aws_managed as aws_managed
from test_managed_sagemaker import evaluating

from faraday_compute.checkpoint_comparison import compare_matched, compare_models
from faraday_compute.checkpoint_plan import plan_checks
from faraday_compute.managed_models import EvaluateSavedModel
from faraday_compute.managed_serving import SavedServing
from faraday_compute.model_inventory import ModelInventory
from faraday_compute.store import Conflict


@pytest.fixture
def pair(aws_managed):
    runs, backend, cloud, req = aws_managed
    runs.profile.max_reserved_usd = Decimal("12")
    ids = []
    for i, (tokens, threshold, count) in enumerate([(256, 0.9, 0), (32, 1.0, 2)]):
        evaluation = req.evaluation.model_copy(
            update={"max_tokens": tokens, "min_score": threshold}
        )
        job = req.model_copy(update={"id": uuid4(), "evaluation": evaluation})
        _, _, key = failed_endpoint(
            (runs, backend, cloud, job), requests=count, weights=f"weights{i}"
        )
        ids.append(key)
    return tuple(ids)


def submission(saved, run, other):
    q = saved.quote_evaluation(run, "checkpoint", 900, match_with=other)
    assert q["matched_test"]["settings"]["min_score"] == 1
    assert q["matched_test"]["settings"]["max_tokens"] == 32
    assert q["serving_requests"] == 0 and "first_evaluation" not in q
    return EvaluateSavedModel(
        target="checkpoint",
        id=uuid4(),
        match_with=other,
        quote_sha256=q["quote_sha256"],
        max_serving_usd=q["max_serving_usd"],
        serving_seconds=900,
    )


def grade(aws_managed, monkeypatch, child, passes):
    runs, _, cloud, _ = aws_managed
    _, endpoint = evaluating(
        aws_managed, monkeypatch, passes, prepared=(runs.journal.get(child), None)
    )
    for _ in range(2):
        runs.controller.tick(child)
    cloud.objects.pop(endpoint)
    for _ in range(5):
        runs.controller.tick(child)
    result = runs.get(child)
    assert result["phase"] == ("stopped" if passes else "evaluation_failed")
    assert "endpoint" not in result["progress"] and "training" not in result["progress"]
    assert not any(k == "create_training_job" for k, _ in cloud.calls)


def test_ungraded_failures_cannot_move_to_a_new_pool(aws_managed, pair):
    runs, _, cloud, _ = aws_managed
    a, b = pair
    runs.profile = runs.profile.model_copy(deep=True, update={"name": "replacement"})
    with pytest.raises(Conflict, match="recovered score"):
        SavedServing(runs).quote_evaluation(a, "checkpoint", 900, match_with=b)
    assert not cloud.calls and len(runs.list()["items"]) == 2


def test_two_saved_weights(aws_managed, pair, monkeypatch):
    runs, _, cloud, _ = aws_managed
    a, b = pair
    originals = [runs.journal.get(i) for i in pair]
    saved = SavedServing(runs)
    for i, j in (pair, pair[::-1]):
        req = submission(saved, i, j)
        prior = compare_matched(runs, i, j)
        assert prior.baseline.state == "ready" and prior.comparison is None
        quote = saved.quote_evaluation(i, "checkpoint", 900, match_with=j)
        assert quote["remaining_checks"] == (2 if i == a else 1)
        assert quote["pair_fits_budget"]
        assert not cloud.calls
        with pytest.raises(Conflict):
            saved.submit(i, req.model_copy(update={"match_with": None}), "operator")
        result = saved.submit(i, req, "operator")
        assert result["request"]["evaluation"]["max_tokens"] == 32
        assert result["request"]["serving_requests"] == 0
        assert result["evaluation_only"] == "checkpoint"
        assert saved.submit(i, req, "operator")["id"] == result["id"]
        with pytest.raises(Conflict, match="Wait for the private evaluation"):
            plan_checks(saved, pair, matched=True)
        grade(aws_managed, monkeypatch, result["id"], i == a)
        with pytest.raises(Conflict):
            saved.submit(i, req.model_copy(update={"id": uuid4()}), "operator")
        cloud.calls.clear()
    report = compare_matched(runs, a, b)
    assert report.comparison.difference.accuracy_points == -100
    finished = plan_checks(saved, pair, matched=True)
    assert finished["remaining_checks"] == 0
    assert finished["standard"] is None and finished["shorter"] is None
    assert finished["comparison"]["difference"]["accuracy_points"] == -100
    assert not cloud.calls
    assert compare_matched(runs, b, a).comparison.difference.accuracy_points == 100
    assert [runs.journal.get(i) for i in pair] == originals
    assert ModelInventory(runs).get(b)["capacity_retry"]["serving_requests"] == 2
    assert ModelInventory(runs).get(a)["first_evaluation"]["min_score"] == 0.9
    assert not compare_models(runs, a, b, latest=True)["baseline"]["has_recheck"]


def test_matched_mcp_to_api(aws_managed, pair, monkeypatch, settings):
    import asyncio

    from test_workspace_mcp import approval, operator, refused, stdio, tool

    from faraday_compute import api

    runs, _, cloud, _ = aws_managed
    a, b = pair
    monkeypatch.setattr(api, "ManagedRuns", lambda *args: runs)
    monkeypatch.setattr(api, "ManagedController", lambda *args: runs.controller)
    monkeypatch.setattr(runs.controller, "start", lambda: None)
    monkeypatch.setattr(runs.controller, "close", lambda: None)
    with operator(settings) as http:
        path = f"/v1/trained-models/{a}/compare/{b}/matched"
        before = runs.list()
        expected = http.get(path).json()

        async def exercise():
            async with stdio(http, settings, max_hold="0.1") as client:
                params = dict(baseline=a, candidate=b, matched=True)
                review = await tool(client, "compare_models", **params)
                assert review == dict(expected, workspace_id="home", compute_target="default")
                assert review["comparison"] is None
                await refused(client, "compare_models", **params, latest=True)
                await refused(client, "quote_recheck", run_id=a, match_with=b, target="base")
                low = await tool(
                    client, "quote_recheck", run_id=a, match_with=b, target="checkpoint"
                )
                assert low["inspect_only"] and "approval_digest" not in low
                assert low["matched_test"] == review["matched_test"]
            async with stdio(http, settings, max_hold="3") as client:
                for n, (i, j) in enumerate((pair, pair[::-1])):
                    opts = dict(run_id=i, match_with=j, target="checkpoint")
                    preview = await tool(client, "quote_recheck", **opts)
                    assert preview["remaining_checks"] == 2 - n
                    assert preview["matched_test"] == review["matched_test"]
                    assert Decimal(preview["remaining_hold_usd"]) == (2 - n) * Decimal(
                        preview["total_hold_usd"]
                    )
                    assert preview["pair_fits_budget"]
                    await refused(client, "start_recheck", **approval(preview, approved=False))
                    if not n:
                        assert not cloud.calls and runs.list() == before
                    launch = await tool(client, "start_recheck", **approval(preview))
                    await refused(client, "start_recheck", **approval(preview))
                    active = await tool(client, "compare_models", **params)
                    assert active["comparison"] is None
                    side = active["candidate" if n else "baseline"]
                    assert side["state"] == "active"
                    assert side["evaluation_run_id"] == launch["id"]
                    grade(aws_managed, monkeypatch, launch["id"], not n)
                done = await tool(client, "compare_models", **params)
                assert done["comparison"]["difference"]["accuracy_points"] == -100
                assert done["comparison"]["baseline"]["settings"]["max_tokens"] == 32
                assert (await tool(client, "compare_models", baseline=a, candidate=b, latest=True))[
                    "difference"
                ] is None

        asyncio.run(exercise())


def test_revalidate_peer_and_budget_under_lock(aws_managed, pair, monkeypatch):
    from test_base_check import cap
    from test_checkpoint_comparison import update_record

    runs, _, cloud, _ = aws_managed
    a, b = pair
    saved = SavedServing(runs)
    cap(runs, Decimal("1.25"))
    quote = saved.quote_evaluation(a, "checkpoint", 900, match_with=b)
    assert not quote["pair_fits_budget"] and quote["remaining_checks"] == 2
    request = submission(saved, a, b)
    before = runs.list()
    access = runs.artifact_access

    def revoke(run, **kwargs):
        if run["id"] == b:
            raise Conflict("Peer access revoked")
        return access(run, **kwargs)

    with monkeypatch.context() as patch:
        patch.setattr(runs, "artifact_access", revoke)
        with pytest.raises(Conflict, match="revoked"):
            saved.submit(a, request, "operator")
        with pytest.raises(Conflict, match="revoked"):
            compare_matched(runs, a, b)
    assert runs.list() == before
    update_record(runs, b, lambda r: r["request"]["evaluation"].update(max_tokens=16))
    with pytest.raises(Conflict):
        saved.submit(a, request, "operator")
    assert not cloud.calls and len(runs.list()) == len(before)


@pytest.mark.parametrize("change", ["metric", "test", "weights", "coverage", "source"])
def test_reject_cross_test_or_partial_comparisons(aws_managed, pair, change):
    from test_checkpoint_comparison import update_record

    runs, _, cloud, _ = aws_managed
    a, b = pair

    def change_peer(r):
        if change == "metric":
            r["request"]["evaluation"]["metric"] = "contains"
        if change == "test":
            r["workflow"]["test_file_sha256"] = "7" * 64
        if change == "weights":
            r["result"]["artifact"]["model_sha256"] = runs.journal.get(a)["result"]["artifact"][
                "model_sha256"
            ]
        if change == "coverage":
            r["request"]["evaluation"]["max_samples"] = 1
        if change == "source":
            r["source"]["id"] = "9" * 32

    update_record(runs, b, change_peer)
    with pytest.raises(Conflict):
        compare_matched(runs, a, b)
    with pytest.raises(Conflict):
        SavedServing(runs).quote_evaluation(a, "checkpoint", 900, match_with=b)
    assert not cloud.calls


def test_pair_cannot_overwrite_active_check_or_accept_swapped_receipt(
    aws_managed, pair, monkeypatch
):
    from test_checkpoint_comparison import update_record

    runs, _, cloud, _ = aws_managed
    a, b = pair
    saved = SavedServing(runs)
    request = submission(saved, a, b)
    child = saved.submit(a, request, "operator")["id"]
    with pytest.raises(Conflict, match="finish"):
        saved.submit(a, request.model_copy(update={"id": uuid4()}), "operator")
    grade(aws_managed, monkeypatch, child, True)
    cloud.calls.clear()
    update_record(runs, child, lambda r: r["serving_from"].update(match_sha256="a" * 64))
    for i, j in (pair, pair[::-1]):
        with pytest.raises(Conflict, match="reviewed pair"):
            compare_matched(runs, i, j)
        with pytest.raises(Conflict, match="reviewed pair"):
            saved.quote_evaluation(i, "checkpoint", 900, match_with=j)
    assert not cloud.calls


def test_reuse_compatible_original_without_reserving_two_holds(aws_managed, monkeypatch):
    runs, backend, cloud, req = aws_managed
    runs.profile.max_reserved_usd = Decimal("12")
    settings = req.evaluation.model_copy(update={"max_samples": 10})
    job = req.model_copy(update={"evaluation": settings})
    left, endpoint = evaluating((runs, backend, cloud, job), monkeypatch)
    a = left["id"]
    runs.controller.tick(a)
    runs.stop(a, "operator")
    runs.controller.tick(a)
    cloud.objects.pop(endpoint)
    for _ in range(5):
        runs.controller.tick(a)
    _, _, b = failed_endpoint(
        (runs, backend, cloud, req.model_copy(update={"id": uuid4()})),
        weights="second export",
    )
    review = compare_matched(runs, a, b)
    assert review.baseline.state == "graded" and review.baseline.evaluation_run_id == a
    assert review.candidate.state == "ready" and review.comparison is None
    saved = SavedServing(runs)
    with pytest.raises(Conflict, match="already been graded"):
        saved.quote_evaluation(a, "checkpoint", 900, match_with=b)
    q = saved.quote_evaluation(b, "checkpoint", 900, match_with=a)
    assert q["remaining_checks"] == 1 and q["remaining_hold_usd"] == q["max_serving_usd"]
    assert not cloud.calls


def test_match_preference_training_against_a_branched_sft_checkpoint(aws_managed, monkeypatch):
    from test_from_weights import launch, options
    from test_managed_sagemaker import exported

    from faraday_compute.managed_models import ManagedRunCreate

    runs, backend, cloud, original = aws_managed
    runs.profile.max_reserved_usd = Decimal("30")

    def checkpoint(req, weights):
        fixture = (runs, backend, cloud, req)
        run, endpoint = evaluating(
            fixture, monkeypatch, prepared=exported(fixture, weights=weights)
        )
        key = run["id"]
        runs.controller.tick(key)
        cloud.objects.pop(endpoint)
        for _ in range(5):
            runs.controller.tick(key)
        assert runs.get(key)["phase"] == "stopped"
        return key

    seed = checkpoint(original.model_copy(update={"serving_requests": 0}), "original sft")
    preview = runs.prepare(options(runs, seed))
    launch(runs, preview)
    a = checkpoint(ManagedRunCreate.model_validate(preview["request"]), "second sft")
    dpo = original.model_copy(
        update={
            "id": uuid4(),
            "serving_requests": 0,
            "recipe": original.recipe.model_copy(update={"method": "dpo"}),
            "evaluation": original.evaluation.model_copy(
                update={"max_tokens": 32, "min_score": 1.0}
            ),
        }
    )
    b = checkpoint(dpo, "preference model")
    cloud.calls.clear()
    left, right = [runs.journal.get(k) for k in (a, b)]
    assert left["source"]["file"] != right["source"]["file"]
    assert left["source"]["sha256"] != right["source"]["sha256"]
    assert left["source"]["id"] == right["source"]["id"]
    assert left["request"]["weights_from"]["run_id"] == seed
    review = compare_matched(runs, a, b)
    assert review.matched_test.settings.max_tokens == 32
    saved = SavedServing(runs)
    for key, peer in [(a, b), (b, a)]:
        if compare_matched(runs, key, peer).baseline.state == "graded":
            continue
        result = saved.submit(key, submission(saved, key, peer), "operator")
        assert result["request"]["evaluation"]["max_tokens"] == 32
        grade(aws_managed, monkeypatch, result["id"], True)
    assert compare_matched(runs, a, b).comparison.difference.accuracy_points == 0
    assert runs.journal.get(a)["request"] == left["request"]
    assert runs.journal.get(b)["request"] == right["request"]
