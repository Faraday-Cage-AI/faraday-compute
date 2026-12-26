"""Check the full managed lifecycle without provider calls or customer data."""

from decimal import Decimal
from uuid import uuid4

import pytest
from test_checkpoint_comparison import second, update_record
from test_managed_sagemaker import aws_managed as aws_managed
from test_managed_sagemaker import evaluating, exported
from test_managed_sagemaker import stopped_model as stopped_model

from faraday_compute import workspace_budget
from faraday_compute.checkpoint_comparison import compare_base, compare_models
from faraday_compute.managed_models import EvaluateSavedModel
from faraday_compute.managed_serving import SavedServing
from faraday_compute.mcp.serving import model_info
from faraday_compute.model_inventory import ModelFilters, ModelInventory
from faraday_compute.store import Conflict


@pytest.fixture
def capacity_failure(aws_managed):
    return failed_endpoint(aws_managed)


def failed_endpoint(
    aws_managed, *, requests=0, before_cleanup=None, weights="synthetic artifact contract fixture"
):
    runs, backend, cloud, request = aws_managed
    request = request.model_copy(update={"serving_requests": requests})
    run, _ = exported((runs, backend, cloud, request), weights=weights)
    key = run["id"]
    for _ in range(5):
        runs.controller.tick(key)
        if runs.get(key)["phase"] == "candidate":
            break
    runs.controller.tick(key)
    endpoint = next(k for k in cloud.objects if isinstance(k, tuple) and k[0] == "endpoint")
    cloud.objects[endpoint].update(
        EndpointStatus="Failed", FailureReason="InsufficientInstanceCapacity"
    )
    for _ in range(2):
        runs.controller.tick(key)
    if before_cleanup:
        before_cleanup(runs, key)
    cloud.objects.pop(endpoint)
    for _ in range(5):
        runs.controller.tick(key)
    current = runs.journal.get(key)
    assert current["phase"] == "failed" and current["result"]["cleanup_complete"]
    assert current["result"]["provider_status"] == "capacity_unavailable"
    cloud.calls.clear()
    return runs, cloud, key


@pytest.mark.parametrize("passes", [True, False])
def test_capacity_failure_only_allows_private_checkpoint_check(
    capacity_failure, aws_managed, monkeypatch, passes
):
    runs, cloud, parent = capacity_failure
    if passes:
        # The grading code may have changed since the ungraded parent.
        update_record(runs, parent, lambda r: r["workflow"].update(harness_sha256="b" * 64))
    original = runs.get(parent)
    saved = SavedServing(runs)
    with pytest.raises(Conflict):
        saved.quote(parent, 900, 1)
    with pytest.raises(Conflict):
        review(runs, parent, "base")
    quote = saved.quote_evaluation(parent, "checkpoint", 900, include_blocked=True)
    assert quote["test_sha256"] == original["workflow"]["test_file_sha256"]
    assert quote["serving_requests"] == 0
    inventory = ModelInventory(runs)
    model = inventory.get(parent)
    assert quote["first_evaluation"] is True
    assert runs.get(parent, include_recovery=True)["checkpoint_recovery"] == {
        "parent_run_id": parent,
        "state": "review_evaluation",
    }
    assert model["evaluation"] is None and "capacity_retry" not in model
    assert model["first_evaluation"] == {
        **{key: quote[key] for key in ("metric", "test_sha256", "max_samples")},
        "min_score": original["request"]["evaluation"]["min_score"],
        "held_out": runs.journal.get(parent)["source"]["counts"]["test"],
    }
    earlier = review(runs, parent, "checkpoint")
    assert not cloud.calls and runs.get(parent) == original
    child = start(runs, parent, "checkpoint")
    assert "first_evaluation" not in inventory.get(parent)
    assert runs.get(child)["request"]["evaluation"] == original["request"]["evaluation"]
    _, endpoint = evaluating(
        aws_managed, monkeypatch, passes, prepared=(runs.journal.get(child), None)
    )
    runs.controller.tick(child)
    assert runs.get(child)["phase"] == "stopping"
    closing = inventory.get(parent)
    assert closing["serving_session"] == child and "session_id" not in closing["serving"]
    assert "checkpoint_recovery" not in runs.get(parent, include_recovery=True)
    assert "first_evaluation" not in closing
    runs.controller.tick(child)
    cloud.objects.pop(endpoint)
    for _ in range(5):
        runs.controller.tick(child)
    result = runs.get(child)
    assert result["phase"] == ("stopped" if passes else "evaluation_failed")
    assert result["progress"]["evaluation"]["dataset_sha256"] == quote["test_sha256"]
    assert "evaluation_cases" not in result
    cases = runs.get(child, include_cases=True)["evaluation_cases"]
    assert len(cases) == result["progress"]["evaluation"]["total"]
    assert "synthetic_batches" not in result["progress"]["evaluation"]
    assert "evaluation_cases" not in runs.get(parent, include_cases=True)
    assert "endpoint" not in result["progress"] and "training" not in result["progress"]
    assert not any(name == "create_training_job" for name, _ in cloud.calls)
    assert runs.get(parent) == original
    for run_id in (parent, child):
        with pytest.raises(Conflict):
            saved.quote(run_id, 900, 1)

    model = inventory.get(parent)
    assert model["evaluation"] is None and model["evaluation_run_id"] == child
    assert "recheck_score" not in model

    def from_dataset():
        return inventory.list(
            filters=ModelFilters(dataset_id=original["request"]["source"]["id"], kind="causal-lm")
        )["items"]

    item = next(m for m in from_dataset() if m["id"] == parent)
    evaluation = result["progress"]["evaluation"]
    assert item["evaluation"] is None and item["recheck_score"] == {
        "run_id": child,
        "gate_passed": passes,
        "passed": evaluation["passed"],
        "total": evaluation["total"],
        "max_tokens": original["request"]["evaluation"]["max_tokens"],
    }
    detail = runs.get(parent, include_recovery=True)
    assert detail.pop("checkpoint_recovery") == {
        "state": "graded",
        "parent_run_id": parent,
        "evaluation_run_id": child,
        "recheck_score": item["recheck_score"],
    }
    assert detail == {
        **original,
        "progress": {
            **original["progress"],
            "reason": "AWS had no GPU for the original evaluation.",
        },
        "next_action": "view_recheck",
    }
    assert runs.get(parent) == original
    assert "checkpoint_recovery" not in runs.get(child, include_recovery=True)
    assert model_info(item)["recheck_score"] == item["recheck_score"]
    assert "recheck_score" not in model_info({**item, "evaluation_run_id": parent})
    assert "first_evaluation" not in model
    with pytest.raises(Conflict, match="Review the current"):
        saved.submit(parent, earlier, "test")
    assert "first_evaluation" not in saved.quote_evaluation(parent, "checkpoint", 900)
    # The original stays ungraded. Only an explicit latest selection may
    # display the new score, even if the child did not pass the gate.
    assert compare_base(runs, parent)["comparison"] is None
    assert compare_base(runs, parent, latest=True)["test_sha256"] == quote["test_sha256"]
    other = second(aws_managed, monkeypatch)
    first = compare_models(runs, parent, other)["baseline"]
    assert first["has_recheck"] and first["scores"] is None
    assert first["evaluation_run_id"] == parent and first["test_sha256"] is None
    latest = compare_models(runs, parent, other, latest=True)["baseline"]
    assert latest["evaluation_run_id"] == child and latest["receipt_verified"]
    assert latest["gate_passed"] is passes
    assert latest["test_sha256"] == quote["test_sha256"]
    assert latest["grader_sha256"] == result["workflow"]["harness_sha256"]
    if passes:
        assert latest["grader_sha256"] != first["grader_sha256"]
    update_record(runs, child, lambda r: r["result"]["evaluation"].update(dataset_sha256="a" * 64))
    with pytest.raises(Conflict, match="Recheck does not match"):
        compare_models(runs, parent, other, latest=True)
    with pytest.raises(Conflict, match="Recheck does not match"):
        inventory.get(parent)
    assert all(m["id"] != parent for m in from_dataset())
    assert runs.get(parent, include_recovery=True) == original


def test_capacity_recheck_quote_expires_on_grader_change(capacity_failure, monkeypatch):
    runs, cloud, parent = capacity_failure
    body = review(runs, parent, "checkpoint")
    monkeypatch.setattr("faraday_compute.managed_serving.harness", lambda *args: ("text", "c" * 64))
    with pytest.raises(Conflict, match="Review the current serving limits"):
        SavedServing(runs).submit(parent, body, "operator")
    assert len(runs.list()["items"]) == 1 and not cloud.calls


@pytest.mark.parametrize(
    "change",
    [
        lambda p: p.update(stop_requested=True),
        lambda p: p["source"].update(evidence_kind="customer"),
        lambda p: p["result"].update(cleanup_complete=False),
        lambda p: p["result"].update(provider_status="health_check_failed"),
        lambda p: p["result"].update(evaluation={"gate_passed": False}),
        lambda p: p["workflow"].update(test_file_sha256="a" * 64),
    ],
)
def test_capacity_check_revalidates_parent_before_admission(capacity_failure, change):
    runs, cloud, parent = capacity_failure
    body = review(runs, parent, "checkpoint")
    update_record(runs, parent, change)
    with pytest.raises(Conflict):
        SavedServing(runs).submit(parent, body, "operator")
    assert not cloud.calls


def test_capacity_recheck_requires_fresh_mcp_approval(capacity_failure, settings, monkeypatch):
    import asyncio

    from test_workspace_mcp import approval, operator, refused, stdio, tool

    from faraday_compute import api

    runs, cloud, parent = capacity_failure
    monkeypatch.setattr(api, "ManagedRuns", lambda *args: runs)
    monkeypatch.setattr(api, "ManagedController", lambda *args: runs.controller)
    monkeypatch.setattr(runs.controller, "start", lambda: None)
    monkeypatch.setattr(runs.controller, "close", lambda: None)
    with operator(settings) as http:

        async def exercise():
            from faraday_compute.source_data import encode, sha

            opts = dict(
                run_id=parent,
                target="checkpoint",
                expected_profile_sha256=runs.profile_sha256(),
            )
            async with stdio(http, settings, max_hold=None) as client:
                status = await tool(client, "training_status", run_id=parent)
                recovery = status["checkpoint_recovery"]
                assert recovery["state"] == "review_evaluation"
                call = recovery["review_model"]
                assert call["tool"] == "model_status" and call["arguments"]["run_id"] == parent
                info = await tool(client, call["tool"], **call["arguments"])
                assert (
                    info["first_evaluation"]["test_sha256"]
                    == runs.get(parent)["workflow"]["test_file_sha256"]
                )
                offer = await tool(client, "quote_recheck", **opts)
                digest = SavedServing(runs).quote_evaluation(parent, "checkpoint", 900)[
                    "quote_sha256"
                ]
                fingerprint = sha(
                    encode([runs.journal.get(parent)["tenant"], "home", parent, digest])
                )
                assert offer["next_action"] == "review_in_studio"
                assert (
                    offer["studio_path"]
                    == f"/studio/models?workspace=home#review=checkpoint.{parent}.900.{fingerprint}"
                )
                assert offer["inspect_only"] and not offer["reserved"]
                assert "approval_digest" not in offer and "quote_sha256" not in offer
                assert len(runs.list()["items"]) == 1 and not cloud.calls
            async with stdio(http, settings, max_hold="0.01") as client:
                limited = await tool(client, "quote_recheck", **opts)
                assert (
                    limited["next_action"] == "review_host_limit" and "studio_path" not in limited
                )
            async with stdio(http, settings, max_hold="3") as client:
                await refused(client, "quote_serving", run_id=parent)
                await refused(client, "quote_recheck", run_id=parent, target="base")
                plan = await tool(client, "quote_recheck", **opts)
                assert plan["action"] == "evaluate_only" and plan["serving_requests"] == 0
                assert plan["test_sha256"] == runs.get(parent)["workflow"]["test_file_sha256"]
                await refused(client, "start_recheck", **approval(plan, approved=False))
                cap(runs, Decimal("0.01"))
                blocked = await tool(client, "quote_recheck", **opts)
                assert blocked["action"] == "blocked" and "approval_digest" not in blocked
                await refused(client, "start_recheck", **approval(plan))
                assert len(runs.list()["items"]) == 1 and not cloud.calls

        asyncio.run(exercise())


@pytest.fixture
def approved(stopped_model, monkeypatch):
    runs, cloud, parent = stopped_model
    worker = runs.profile.compute.aws.serving_image.split("@")[1]
    monkeypatch.setenv("FARADAY_SAGEMAKER_BASE_EVAL_DIGEST", worker)
    return runs, cloud, parent


def review(runs, parent, target):
    quote = SavedServing(runs).quote_evaluation(parent, target, 900)
    assert quote["target"] == target
    assert quote["serving_requests"] == 0 and quote["max_concurrency"] == 0
    assert quote["base_sha256"] != quote["checkpoint_sha256"]
    return EvaluateSavedModel(
        id=uuid4(),
        **{k: quote[k] for k in ("target", "quote_sha256", "serving_seconds", "max_serving_usd")},
    )


def start(runs, parent, target):
    saved = SavedServing(runs)
    body = review(runs, parent, target)
    submitted = saved.submit(parent, body, "test")
    child = submitted["id"]
    assert saved.submit(parent, body, "test") == submitted
    assert submitted["evaluation_only"] == target
    assert {c["stage"] for c in submitted["compute"]} == {"serving"}
    assert submitted["request"]["serving_requests"] == 0
    assert ModelInventory(runs).get(parent)["serving"]["evaluation_only"] == target
    with pytest.raises(Conflict):
        saved.quote(parent, 60, 2, prefer_warm=True)
    with pytest.raises(Conflict):
        review(runs, parent, target)
    return child


def finish(runs, cloud, child, *, passes=True):
    for _ in range(3):
        runs.controller.tick(child)
    record = runs.journal.get(child)
    assert record["phase"] == "candidate", record["result"].get("reason")
    ops = {op["kind"]: op for op in record["result"]["candidate_operations"]}
    assert "Schedule" in ops and "Job" in ops
    model = ops["Model"]["request"]
    assert model["EnableNetworkIsolation"] is True
    c = model["PrimaryContainer"]
    if record["serving_from"]["evaluation_only"] == "base":
        digest = record["model"]["sha256"]
        assert c["Environment"]["FARADAY_EVALUATION_BASE_SHA256"] == digest
        assert "ModelDataUrl" not in c
        source = c["ModelDataSource"]["S3DataSource"]
        assert source["CompressionType"] == "None"
        assert source["S3DataType"] == "S3Prefix"
        prefix = (
            f"/runs/{child}/data/weights/{digest}/"
            if record["request"].get("weights_from")
            else f"/models/{digest}/"
        )
        assert source["S3Uri"].endswith(prefix)
        assert all(prefix in f["key"] for f in ops["Inputs"]["files"])
        assert "Archive" not in ops
    else:
        assert "FARADAY_EVALUATION_BASE_SHA256" not in c["Environment"]
        assert "Archive" in ops and "Inputs" not in ops
    endpoint = next(k for k in cloud.objects if isinstance(k, tuple) and k[0] == "endpoint")
    cloud.objects[endpoint].update(
        EndpointStatus="InService",
        ProductionVariants=[
            {"InstancePools": [{"InstanceType": "ml.g6.xlarge", "CurrentInstanceCount": 1}]}
        ],
    )
    for _ in range(3):
        runs.controller.tick(child)
    assert runs.get(child)["phase"] == "stopping"
    cloud.objects.pop(endpoint)
    for _ in range(5):
        runs.controller.tick(child)
    result = runs.get(child)
    assert result["phase"] == ("stopped" if passes else "evaluation_failed")
    assert "endpoint" not in result["progress"]
    assert "training" not in result["progress"]
    assert not any(name == "create_training_job" for name, _ in cloud.calls)


@pytest.mark.parametrize("target", ["base", "checkpoint"])
def test_monthly_budget_distinguishes_evaluation_holds_and_charges_from_serving(approved, target):
    runs, cloud, parent = approved
    before = workspace_budget.read(runs.store)
    child = start(runs, parent, target)
    pending = workspace_budget.read(runs.store)
    assert pending["usage"]["serving"] == before["usage"]["serving"]
    held = Decimal(pending["usage"]["evaluation"]["held_usd"])
    assert held == Decimal(pending["held_usd"]) - Decimal(before["held_usd"]) > 0
    finish(runs, cloud, child)
    runs.journal.reconcile(child, "serving", Decimal("0.05"), "synthetic", 0, "admin")
    settled = workspace_budget.read(runs.store)
    assert settled["usage"]["evaluation"] == {"held_usd": "0.000000", "recorded_usd": "0.050000"}
    assert settled["usage"]["serving"] == before["usage"]["serving"]


def test_separate_base_and_checkpoint_receipts(approved):
    runs, cloud, parent = approved
    assert compare_base(runs, parent)["comparison"] is None
    original = runs.get(parent)
    base = start(runs, parent, "base")
    assert not cloud.calls
    finish(runs, cloud, base)
    cloud.calls.clear()
    legacy = compare_base(runs, parent, include_compute=False)
    assert legacy["comparison"] and "with_startup" not in str(legacy)
    assert "customer_compute" not in str(legacy)
    report = compare_base(runs, parent)["comparison"]
    assert report["baseline"]["run_id"] == base
    assert not report["candidate"]["has_recheck"]
    assert report["difference"]["accuracy_points"] == 0
    assert report["candidate"]["evaluation_run_id"] == parent
    with pytest.raises(Conflict):
        runs.export(base)
    with pytest.raises(KeyError):
        ModelInventory(runs).get(base)
    with pytest.raises(Conflict):
        compare_base(runs, base)
    with pytest.raises(Conflict):
        SavedServing(runs).quote(base, 900, 1)
    assert not cloud.calls
    child = start(runs, parent, "checkpoint")
    finish(runs, cloud, child)
    latest = compare_base(runs, parent, True)["comparison"]
    assert latest["candidate"]["evaluation_run_id"] == child
    assert latest["baseline"] == report["baseline"]
    assert compare_base(runs, parent)["comparison"]["candidate"]["evaluation_run_id"] == parent
    assert runs.get(parent) == original
    assert [m["id"] for m in ModelInventory(runs).list()["items"]] == [parent]


def test_new_base_is_never_used_as_latest_checkpoint(approved, aws_managed, monkeypatch):
    runs, cloud, parent = approved
    child = start(runs, parent, "base")
    finish(runs, cloud, child)
    other = second(aws_managed, monkeypatch)
    assert compare_models(runs, parent, other, True)["baseline"]["evaluation_run_id"] == parent


def test_only_approved_base_images_and_fresh_quotes(stopped_model, monkeypatch):
    runs, cloud, parent = stopped_model
    monkeypatch.delenv("FARADAY_SAGEMAKER_BASE_EVAL_DIGEST", raising=False)
    with pytest.raises(Conflict, match="worker approved"):
        review(runs, parent, "base")
    monkeypatch.setenv(
        "FARADAY_SAGEMAKER_BASE_EVAL_DIGEST", runs.profile.compute.aws.serving_image.split("@")[1]
    )
    body = review(runs, parent, "base")
    for change in ({"target": "checkpoint"}, {"serving_seconds": 901}, {"max_serving_usd": 0}):
        with pytest.raises(Conflict):
            SavedServing(runs).submit(parent, body.model_copy(update=change), "ops")
    runs.serving_digest = "sha256:" + "a" * 64
    with pytest.raises(Conflict):
        SavedServing(runs).submit(parent, body, "ops")
    assert not cloud.calls and len(runs.list()["items"]) == 1


def test_changed_model_before_allocation(approved):
    runs, cloud, parent = approved
    child = start(runs, parent, "base")
    path = runs.files.model_folder(runs.journal.get(parent)["model"])
    (path / "config.json").write_text("changed")
    for _ in range(5):
        runs.controller.tick(child)
    assert runs.get(child)["phase"] in {"failed", "attention"}
    assert not any(name.startswith("create") for name, _ in cloud.calls)


def test_wrong_base_identity_cannot_be_scored(approved):
    runs, cloud, parent = approved
    child = start(runs, parent, "base")
    finish(runs, cloud, child)
    update_record(runs, child, lambda r: r["model"].update(sha256="f" * 64))
    with pytest.raises(Conflict):
        compare_base(runs, parent)


def test_recheck_mcp_approval_to_recorded_comparison(approved, settings, monkeypatch):
    import asyncio

    from test_workspace_mcp import approval, operator, refused, stdio, tool

    from faraday_compute import api

    runs, cloud, parent = approved
    # Serve the real API against a manually driven controller. Only AWS and
    # model completions are substituted. No background controller can race this test.
    monkeypatch.setattr(api, "ManagedRuns", lambda *args: runs)
    monkeypatch.setattr(api, "ManagedController", lambda *args: runs.controller)
    monkeypatch.setattr(runs.controller, "start", lambda: None)
    monkeypatch.setattr(runs.controller, "close", lambda: None)
    with operator(settings) as http:
        path = f"/v1/managed-runs/{parent}/recheck"
        assert http.get(path).status_code == 422
        assert http.get(path + "?target=typo").status_code == 422
        runs.rates = {
            "region": "us-east-1",
            "reviewed_on": "2026-12-12",
            "training": {"ml.g5.xlarge": "1.2", "ml.g6.xlarge": "1.3"},
            "serving": {"ml.g5.xlarge": "1.4", "ml.g6.xlarge": "1.1"},
        }
        pin = runs.profile_sha256()
        header = "X-Faraday-Profile-SHA256"
        for headers in ({header: "0" * 64}, [(header, pin), (header, pin)]):
            assert http.get(path + "?target=base", headers=headers).status_code == 409
        terms = http.get(path + "?target=base", headers={header: pin}).json()
        assert terms["profile_sha256"] == pin

        async def exercise():
            async with stdio(http, settings, max_hold="0.01") as tiny:
                low = await tool(tiny, "quote_recheck", run_id=parent, target="base")
                assert low["inspect_only"] and "approval_digest" not in low
            async with stdio(http, settings, max_hold="3") as client:
                empty = await tool(client, "compare_base", run_id=parent)
                assert empty["comparison"] is None
                opts = dict(run_id=parent, target="base")
                await refused(client, "quote_recheck", **opts, expected_profile_sha256="0" * 64)
                plan = await tool(client, "quote_recheck", **opts, expected_profile_sha256=pin)
                assert plan["session_pricing"] == terms["session_pricing"]
                assert plan["session_pricing"]["options"][0]["full_session_usd"] == "0.825000"
                assert plan["profile_sha256"] == pin
                session = await tool(client, "quote_serving", run_id=parent, l4_only=True)
                assert (
                    session["session_pricing"]["options"] == plan["session_pricing"]["options"][:1]
                )
                await refused(client, "start_recheck", **approval(plan, approved=False))
                await refused(client, "start_recheck", **approval(plan, max_hold_usd="0"))
                await refused(client, "start_serving", **approval(plan))
                assert len(runs.list()["items"]) == 1
                status = await tool(client, "start_recheck", **approval(plan))
                child = status["id"]
                assert status["evaluation_only"] == "base" and status["phase"] == "queued"
                await refused(client, "start_recheck", **approval(plan))
                assert not cloud.calls and len(runs.list()["items"]) == 2
                finish(runs, cloud, child)
                cloud.calls.clear()
                score = await tool(client, "compare_base", run_id=parent)
                assert score["comparison"]["baseline"]["run_id"] == child
                assert score["comparison"]["difference"]["accuracy_points"] == 0
                assert not cloud.calls

        asyncio.run(exercise())


def test_failed_base_is_scored_and_keeps_original_checkpoint(approved, monkeypatch):
    runs, cloud, parent = approved
    child = start(runs, parent, "base")

    def wrong(body):
        return {
            "choices": [
                {"finish_reason": "stop", "message": {"role": "assistant", "content": "wrong"}}
            ],
            "usage": {"prompt_tokens": 10, "completion_tokens": 3},
        }

    monkeypatch.setattr(runs.controller.backend, "completion", lambda _: wrong)
    finish(runs, cloud, child, passes=False)
    result = compare_base(runs, parent)["comparison"]
    assert result["baseline"]["gate_passed"] is False
    assert result["baseline"]["scores"]["estimated_usd_per_correct"] is None
    assert result["difference"]["accuracy_points"] == 100
    assert result["candidate"]["gate_passed"] is True
    assert result["difference"]["estimated_usd_per_correct"] is None


def test_worker_removed_between_staging_and_start(approved, monkeypatch):
    runs, cloud, parent = approved
    assert runs.catalog()["evaluation_only"] == {"base": True, "checkpoint": True}
    child = start(runs, parent, "base")
    for _ in range(2):
        runs.controller.tick(child)
    assert runs.get(child)["phase"] == "candidate"
    monkeypatch.delenv("FARADAY_SAGEMAKER_BASE_EVAL_DIGEST")
    assert runs.catalog()["evaluation_only"] == {"base": False, "checkpoint": True}
    for _ in range(5):
        runs.controller.tick(child)
    assert not any(name.startswith("create") for name, _ in cloud.calls)
    assert runs.get(child)["phase"] in {"failed", "attention"}
    assert compare_base(runs, parent)["comparison"] is None


def cap(runs, workspace, project=None):
    from test_managed_request_fit import limits
    from test_saved_session_budget import committed

    # The parent already has an outstanding GPU hold in both scopes.
    spent = committed(runs)
    limits(
        runs, str(spent + workspace), project=str(spent + project) if project is not None else None
    )


@pytest.mark.parametrize("target", ["base", "checkpoint"])
def test_evaluation_deadline_keeps_the_target_and_gates_the_exact_hold(approved, target):
    runs, cloud, parent = approved
    saved = SavedServing(runs)

    def cost(seconds):
        return runs._amounts(0, seconds, serving_from=True)["serving"]

    cap(runs, cost(601), cost(451) - Decimal("0.000001"))
    before = workspace_budget.read(runs.store)
    with pytest.raises(Conflict, match="Monthly workspace"):
        saved.quote_evaluation(parent, target, 900)
    blocked = saved.quote_evaluation(parent, target, 900, include_blocked=True)
    assert blocked["action"] == "blocked" and not blocked["reserved"]
    assert "quote_sha256" not in blocked and blocked["target"] == target
    assert [x["reason"] for x in blocked["launch_blockers"]] == ["workspace", "project"]
    assert blocked["inference_hold_usd"] == "0.000000"
    suggestion = blocked["evaluation_budget"]
    assert suggestion["serving_seconds"] == 450
    assert suggestion["max_serving_usd"] == "0.946875"
    assert 60 <= suggestion["minimum_seconds"] <= 450
    assert suggestion["minimum_shortfall_usd"] == "0.000000"
    shorter = saved.quote_evaluation(parent, target, 450, include_blocked=True)
    assert shorter["test_sha256"] == blocked["test_sha256"]
    assert shorter["max_samples"] == blocked["max_samples"]
    assert shorter["max_serving_usd"] == suggestion["max_serving_usd"]
    assert "launch_blocked" not in shorter
    assert workspace_budget.read(runs.store) == before
    assert len(runs.list()["items"]) == 1 and not cloud.calls
    request = EvaluateSavedModel(
        id=uuid4(),
        target=target,
        serving_seconds=450,
        max_serving_usd=cost(450),
        quote_sha256=shorter["quote_sha256"],
    )
    cap(runs, cost(450) - Decimal("0.000001"))
    with pytest.raises(Conflict, match="Monthly workspace"):
        saved.submit(parent, request, "test")
    cap(runs, cost(450))
    with pytest.raises(Conflict):
        saved.submit(parent, request.model_copy(update={"serving_seconds": 449}), "test")
    child = saved.submit(parent, request, "test")
    assert child == saved.submit(parent, request, "test")
    assert len(runs.list()["items"]) == 2 and not cloud.calls
    assert child["request"]["serving_requests"] == 0
    assert child["request"]["serving_seconds"] == 450
    assert workspace_budget.read(runs.store)["available_usd"] == "0.000000"
    finish(runs, cloud, child["id"])


def test_no_traffic_capacity_is_needed_for_a_check_but_the_budget_must_be_enabled(
    approved, monkeypatch
):
    runs, cloud, parent = approved
    saved = SavedServing(runs)
    original = runs.inference.budgets.summary

    def busy(*args, **kwargs):
        budget = original(*args, **kwargs)
        return {
            **budget,
            "pending": budget["config"]["max_concurrency"],
            "can_dispatch": False,
            "available_usd": "0.000000",
        }

    monkeypatch.setattr(runs.inference.budgets, "summary", busy)
    with pytest.raises(Conflict, match="free request slots"):
        saved.quote(parent, 900, 1)
    quote = review(runs, parent, "checkpoint")
    monkeypatch.setattr(
        runs.inference.budgets, "summary", lambda *a, **kw: {**busy(*a, **kw), "enabled": False}
    )
    with pytest.raises(Conflict, match="paused"):
        saved.submit(parent, quote, "test")
    assert not cloud.calls and len(runs.list()["items"]) == 1
    monkeypatch.setattr(runs.inference.budgets, "summary", busy)
    child = saved.submit(parent, quote, "test")
    finish(runs, cloud, child["id"])
    assert not runs.inference.requests()


def test_recheck_mcp_respects_the_tighter_limit_and_rechecks_before_admission(
    approved, settings, monkeypatch
):
    import asyncio

    from test_workspace_mcp import approval, operator, refused, stdio, tool

    from faraday_compute import api

    runs, cloud, parent = approved
    monkeypatch.setattr(api, "ManagedRuns", lambda *args: runs)
    monkeypatch.setattr(api, "ManagedController", lambda *args: runs.controller)
    monkeypatch.setattr(runs.controller, "start", lambda: None)
    monkeypatch.setattr(runs.controller, "close", lambda: None)
    cap(runs, Decimal("1"))
    with operator(settings) as http:
        path = f"/v1/managed-runs/{parent}/recheck?target=checkpoint"
        assert http.get(path).status_code == 409
        response = http.get(path + "&include_blocked=true")
        assert response.status_code == 200
        body = response.json()
        assert body["evaluation_budget"]["serving_seconds"] == 576
        assert "quote_sha256" not in body
        pin = runs.profile_sha256()
        headers = {"X-Faraday-Profile-SHA256": "0" * 64}
        assert http.get(path + "&include_blocked=true", headers=headers).status_code == 409

        async def exercise():
            opts = dict(run_id=parent, target="checkpoint", expected_profile_sha256=pin)
            async with stdio(http, settings, max_hold="0.946875") as client:
                blocked = await tool(client, "quote_recheck", **opts)
                assert (
                    blocked["action"] == "blocked"
                    and blocked["inspect_only"]
                    and blocked["run_id"] is None
                )
                assert blocked["launch_blocked"]["reason"] == "workspace"
                assert blocked["evaluation_budget"]["serving_seconds"] == 450
                assert blocked["host_limit"]["status"] == "exceeds_limit"
                assert "quote_sha256" not in blocked and "approval_digest" not in blocked
                assert not blocked["reserved"]
                cap(runs, Decimal("2"))
                only_host = await tool(client, "quote_recheck", **opts)
                assert only_host["next_action"] == "review_host_limit"
                assert "approval_digest" not in only_host and "quote_sha256" not in only_host
                assert only_host["evaluation_budget"] == blocked["evaluation_budget"]
                opts["serving_seconds"] = 450
                preview = await tool(client, "quote_recheck", **opts)
                assert preview["total_hold_usd"] == "0.946875"
                cap(runs, Decimal("0.946874"))
                await refused(client, "start_recheck", **approval(preview))
                assert len(runs.list()["items"]) == 1 and not cloud.calls
                cap(runs, Decimal("0.946875"))
                final = await tool(client, "quote_recheck", **opts)
                assert final["test_sha256"] == blocked["test_sha256"]
                result = await tool(client, "start_recheck", **approval(final))
                assert result["phase"] == "queued" and result["evaluation_only"] == "checkpoint"
                assert len(runs.list()["items"]) == 2 and not cloud.calls
                finish(runs, cloud, result["id"])

        asyncio.run(exercise())


def test_shortening_never_discards_measured_startup_or_grading(approved, monkeypatch):
    runs, cloud, parent = approved
    journal_get = runs.journal.get

    def observed(*args, **kwargs):
        row = journal_get(*args, **kwargs)
        if row["id"] == parent:
            row["result"]["endpoint_startup_ms"] = 440000
            row["result"]["evaluation"]["evaluation_elapsed_ms"] = 10000.01
        return row

    monkeypatch.setattr(runs.journal, "get", observed)
    cap(runs, Decimal("0.946875"))
    blocked = SavedServing(runs).quote_evaluation(parent, "checkpoint", 900, include_blocked=True)
    assert blocked["evaluation_budget"] == {
        "minimum_seconds": 451,
        "minimum_hold_usd": "0.947296",
        "minimum_shortfall_usd": "0.000421",
    }
    assert not cloud.calls


def test_evaluation_limits_include_overhead_overage_and_busy_workers():
    from faraday_compute.managed_compute_budget import evaluation_budget

    def estimate(*blocks, host_cap=None):
        return evaluation_budget(
            900,
            blocks,
            minimum=60,
            rate=Decimal("2"),
            overhead=Decimal("0.10"),
            cleanup=0,
            host_cap=host_cap,
        )

    def limit(reason, gap):
        return {"reason": reason, "shortfall_usd": gap, "required_usd": "0.600000"}

    compute = limit("compute", "0.25")
    assert estimate(compute, limit("project", "0.10"))["serving_seconds"] == 450
    assert estimate(compute, host_cap=Decimal("0.349999"))["serving_seconds"] == 449
    assert estimate(compute, {"reason": "active_runs"}) is None
    assert estimate(limit("workspace", "0.700000")) == {
        "minimum_seconds": 60,
        "minimum_hold_usd": "0.133334",
        "minimum_shortfall_usd": "0.233334",
    }


def test_comparison_uses_only_the_approved_evaluation_ledger(approved, settings):
    import asyncio

    from test_workspace_mcp import operator, stdio, tool

    from faraday_compute.checkpoint_comparison import BaseCheck

    runs, cloud, parent = approved
    base = start(runs, parent, "base")
    finish(runs, cloud, base)
    checkpoint = start(runs, parent, "checkpoint")
    finish(runs, cloud, checkpoint)
    cloud.calls.clear()

    def latest():
        return compare_base(runs, parent, True)["comparison"]

    original = latest()
    s = original["candidate"]["scores"]
    assert s["recorded_usd_per_correct"] is None
    pending = s["serving_charge"]
    assert pending["scope"] == "evaluation" and pending["status"] == "needs_evidence"
    assert Decimal(pending["held_usd"]) > 0 and pending["recorded_charge_usd"] is None
    assert original["difference"]["recorded_usd_per_correct"] is None
    with operator(settings) as api:
        path = f"/v1/trained-models/{parent}/compare/base?latest=true"
        for version in ("", "&include_compute=true"):
            legacy = api.get(path + version)
            assert legacy.status_code == 200
            assert (
                "serving_charge" not in legacy.text
                and "recorded_usd_per_correct" not in legacy.text
            )
        # A mixed session includes inference. Never allocate that spend to grading.
        reconcile = runs.journal.reconcile
        for identifier, stage, usd in (
            (parent, "training", "0.75"),
            (parent, "serving", "0.51"),
            (base, "serving", "0.01"),
            (checkpoint, "serving", "0"),
        ):
            reconcile(identifier, stage, Decimal(usd), "synthetic-billing-canary", 0, "reviewer")
        mixed = compare_base(runs, parent)["comparison"]["candidate"]["scores"]
        assert mixed["serving_charge"]["scope"] == "session"
        assert mixed["serving_charge"]["recorded_charge_usd"] == "0.510000"
        assert mixed["recorded_usd_per_correct"] is None
        zero = latest()
        assert Decimal(zero["candidate"]["scores"]["recorded_usd_per_correct"]) == 0
        assert Decimal(zero["difference"]["recorded_usd_per_correct"]) < 0
        before = runs.get(checkpoint)
        reconcile(
            checkpoint, "serving", Decimal("0.020001"), "synthetic-billing-canary", 1, "reviewer"
        )
        balance = workspace_budget.read(runs.store)
        response = api.get(
            path + "&include_compute=true&include_charges=true&include_settings=true"
        )
        assert response.status_code == 200 and "canary" not in response.text
        new = response.json()["comparison"]
        row = new["candidate"]["scores"]
        assert new["candidate"]["evaluation_run_id"] == checkpoint
        assert row["serving_charge"] == dict(
            run_id=checkpoint,
            scope="evaluation",
            status="recorded",
            held_usd="0.000000",
            recorded_charge_usd="0.020001",
            revision=2,
        )
        assert Decimal(row["recorded_usd_per_correct"]) == Decimal("0.020001") / row["passed"]
        assert Decimal(new["difference"]["recorded_usd_per_correct"]) > 0
        assert new["baseline"] == zero["baseline"]
        assert before["compute"] != runs.get(checkpoint)["compute"]
        assert row["estimated_usd_per_correct"] == s["estimated_usd_per_correct"]

        async def check():
            async with stdio(api, settings) as client:
                reply = await tool(client, "compare_base", run_id=parent, latest=True)
                assert reply["comparison"]["candidate"]["scores"] == row
                assert "canary" not in str(reply)

        asyncio.run(check())
        assert workspace_budget.read(runs.store) == balance
        for field, value in (
            ("run_id", parent),
            ("revision", 0),
            ("scope", "session"),
            ("held_usd", "0.100000"),
            ("status", "active"),
        ):
            damaged = response.json()
            damaged["comparison"]["candidate"]["scores"]["serving_charge"][field] = value
            with pytest.raises(ValueError):
                BaseCheck.model_validate(damaged)
        assert not cloud.calls


def test_automatic_retry_needs_separate_review_with_full_exposure(
    aws_managed, settings, monkeypatch
):
    from test_workspace_mcp import operator

    from faraday_compute import api

    runs, _, cloud, req = aws_managed
    monkeypatch.setattr(api, "ManagedRuns", lambda *args: runs)
    monkeypatch.setattr(api, "ManagedController", lambda *args: runs.controller)
    monkeypatch.setattr(runs.controller, "start", lambda: None)
    monkeypatch.setattr(runs.controller, "close", lambda: None)
    path = "/v1/managed-runs"
    with operator(settings) as client:
        compact = dict(name="automatic", method="sft", dataset=req.source.id, serving_requests=4)
        prepare = path + "/prepare?include_blocked=true&include_capacity_retry=true"
        assert "capacity_retry" not in client.post(path + "/prepare", json=compact).json()
        preview = client.post(prepare, json=compact | {"method": "dpo"})
        assert preview.status_code == 200 and "capacity_retry" not in preview.json()
        private = client.post(prepare, json=compact | {"serving_requests": 0}).json()
        assert private["capacity_retry"]["workflow"]["serving_requests"] == 0
        quote = client.post(prepare, json=compact).json()
        offer = quote["capacity_retry"]
        base, plan = quote["workflow"], offer["workflow"]
        amount = offer["max_serving_usd"]
        assert Decimal(amount) == runs._amounts(0, 900, serving_from=True)["serving"] > 0
        assert plan["limits_usd"]["capacity_retry"] == amount
        assert Decimal(plan["limits_usd"]["combined"]) == (
            Decimal(base["limits_usd"]["combined"]) + Decimal(amount)
        )
        assert base["version_sha256"] != plan["version_sha256"]
        assert base["stages"]["evaluation"] == plan["stages"]["evaluation"]
        selected = quote["request"] | {"capacity_retry_usd": amount}
        assert client.post(prepare, json=selected).json()["workflow"] == plan
        header = "X-Faraday-Workflow-SHA256"
        for headers in ({}, {header: base["version_sha256"]}):
            assert client.post(path, json=selected, headers=headers).status_code == 409
        headers = {header: plan["version_sha256"]}
        for changed in (quote["request"], selected | {"capacity_retry_usd": "0.001"}):
            assert client.post(path, json=changed, headers=headers).status_code == 409
        assert not runs.journal.list() and not cloud.calls
        created = client.post(path, json=selected, headers=headers)
        assert created.status_code == 202
        initial = sum(Decimal(h["held_usd"]) for h in created.json()["compute"])
        assert initial == Decimal(quote["compute_hold_usd"])
        assert not cloud.calls


def test_automatic_retry_requires_room_for_both_sessions(aws_managed):
    runs, _, _, request = aws_managed
    offer = runs.prepare(request, include_capacity_retry=True)["capacity_retry"]
    runs.profile.max_reserved_usd = Decimal(4)
    assert "capacity_retry" not in runs.prepare(request, include_capacity_retry=True)
    retry = request.model_copy(update={"capacity_retry_usd": Decimal(offer["max_serving_usd"])})
    blocked = runs.prepare(retry, include_blocked=True)
    assert [b["reason"] for b in blocked["launch_blockers"]] == ["compute"]
    with pytest.raises(Conflict, match="insufficient"):
        runs.submit(retry, "operator", reviewed_workflow=blocked["workflow"]["version_sha256"])
    assert not runs.journal.list()


@pytest.mark.parametrize("block", ["budget", "expired", "stopped", "review", "rollback"])
def test_automatic_retry_closes_cleanly_if_blocked(aws_managed, monkeypatch, block):
    fixture = automatic_run(aws_managed)

    def change(runs, key):
        if block == "stopped":
            runs.stop(key, "operator")
        elif block == "expired":
            runs.controller.save(key, result={"lease_expires_at": 1})
        elif block == "budget":
            capacity = runs.journal.capacity
            monkeypatch.setattr(
                runs.journal, "capacity", lambda *args: capacity(*args) | {"limit_usd": "4"}
            )
        elif block == "review":
            monkeypatch.setattr(
                "faraday_compute.managed_serving.harness", lambda *_: ("text", "f" * 64)
            )
        else:
            # A failure even after the child hold is inserted must undo the complete attempt.
            admit = SavedServing.admit

            def fail(*args):
                admit(*args)
                raise Conflict("After insert")

            monkeypatch.setattr(SavedServing, "admit", fail)

    runs, cloud, parent = failed_endpoint(fixture, requests=4, before_cleanup=change)
    failed = runs.get(parent)
    assert failed["next_action"] == "inspect_failure"
    expected = "review" if block == "rollback" else block
    assert failed["progress"]["capacity_retry"] == {"blocked": expected}
    runs.controller.tick(parent)
    assert len(runs.journal.list()) == 1
    with runs.store.connection() as db:
        assert not db.execute(
            "SELECT 1 FROM managed_compute_holds WHERE run_id<>?", (parent,)
        ).fetchone()
    assert not cloud.calls


def test_automatic_retry_follows_stop_and_is_readable_through_mcp(
    aws_managed, settings, monkeypatch
):
    import asyncio

    from test_workspace_mcp import operator, stdio, tool

    from faraday_compute import api

    runs, cloud, parent = failed_endpoint(automatic_run(aws_managed), requests=4)
    child = runs.get(parent)["progress"]["capacity_retry"]["run_id"]
    monkeypatch.setattr(api, "ManagedRuns", lambda *args: runs)
    monkeypatch.setattr(api, "ManagedController", lambda *args: runs.controller)
    monkeypatch.setattr(runs.controller, "start", lambda: None)
    monkeypatch.setattr(runs.controller, "close", lambda: None)
    with operator(settings) as http:

        async def read():
            async with stdio(http, settings) as client:
                current = await tool(client, "training_status", run_id=parent)
                assert current["capacity_retry"] == {"run_id": child}
                assert current["workflow"]["limits_usd"]["capacity_retry"]
                linked = await tool(client, "training_status", run_id=child)
                assert linked["serving_from"] == parent

        asyncio.run(read())
        assert http.post(f"/v1/managed-runs/{parent}/stop").status_code == 200
        assert runs.get(child)["stop_requested"]
        runs.controller.tick(child)
        assert runs.get(child)["phase"] == "stopped"
        assert not cloud.calls


def test_stopping_original_does_not_cancel_manually_approved_retry(aws_managed):
    from test_managed_sagemaker import review_session

    runs, cloud, parent = failed_endpoint(aws_managed, requests=4)
    body = review_session(runs, parent, requests=4)
    child = SavedServing(runs).submit(parent, body, "operator")
    runs.stop(parent, "operator")
    assert not runs.get(child["id"])["stop_requested"]
    assert not cloud.calls


def test_automatic_retry_expires_before_dispatch(aws_managed, monkeypatch):
    runs, cloud, parent = failed_endpoint(automatic_run(aws_managed), requests=4)
    child = runs.get(parent)["progress"]["capacity_retry"]["run_id"]
    deadline = runs.journal.get(child)["serving_from"]["start_before"]
    assert deadline == runs.get(parent)["progress"]["lease_expires_at"]
    monkeypatch.setattr("time.time", lambda: deadline + 1)
    for _ in range(6):
        runs.controller.tick(child)
    assert runs.get(child)["phase"] == "failed"
    assert not any(name.startswith("create_") for name, _ in cloud.calls)


def test_automatic_retry_has_no_second_retry(aws_managed):
    runs, cloud, parent = failed_endpoint(automatic_run(aws_managed), requests=4)
    child = runs.get(parent)["progress"]["capacity_retry"]["run_id"]
    for _ in range(3):
        runs.controller.tick(child)
    endpoint = next(k for k in cloud.objects if isinstance(k, tuple) and k[0] == "endpoint")
    cloud.objects[endpoint].update(
        EndpointStatus="Failed", FailureReason="InsufficientInstanceCapacity"
    )
    runs.controller.tick(child)
    cloud.objects.pop(endpoint)
    for _ in range(8):
        runs.controller.tick(child)
    assert runs.get(child)["phase"] == "failed"
    assert len(runs.journal.list()) == 2
    assert sum(name == "create_endpoint" for name, _ in cloud.calls) == 1


@pytest.mark.parametrize("passes", [True, False])
def test_automatic_private_retry_stops_after_evaluation(aws_managed, monkeypatch, passes):
    fixture = automatic_run(aws_managed, requests=0)
    runs, cloud, parent = failed_endpoint(fixture)
    original = runs.get(parent)
    child = original["progress"]["capacity_retry"]["run_id"]
    retry = runs.get(child)
    assert retry["evaluation_only"] == "checkpoint"
    assert retry["request"]["serving_requests"] == 0
    assert "capacity_retry_usd" not in retry["request"]
    assert "evaluation_funding" not in runs.journal.get(child)
    assert retry["workflow"]["stages"]["evaluation"] == original["workflow"]["stages"]["evaluation"]
    assert "deployment" not in retry["workflow"]["stages"]
    assert retry["workflow"]["limits_usd"]["requests"] == "0.000000"
    _, endpoint = evaluating(fixture, monkeypatch, passes, prepared=(retry, None))
    runs.controller.tick(child)
    assert runs.get(child)["phase"] == "stopping"
    runs.controller.tick(child)
    cloud.objects.pop(endpoint)
    for _ in range(5):
        runs.controller.tick(child)
    scored = runs.get(child)
    assert scored["phase"] == ("stopped" if passes else "evaluation_failed")
    assert "endpoint" not in scored["progress"]
    assert not any(name == "create_training_job" for name, _ in cloud.calls)
    assert sum(name == "create_endpoint" for name, _ in cloud.calls) == 1
    assert len(runs.journal.list()) == 2
    for identifier in (parent, child):
        with pytest.raises(Conflict):
            SavedServing(runs).quote(identifier, 900, 1)
    assert (
        compare_base(runs, parent, latest=True)["test_sha256"]
        == original["workflow"]["test_file_sha256"]
    )


@pytest.mark.parametrize("count", [0, 4])
def test_automatic_retry_mcp_caps_both_attempts(
    aws_managed, settings, monkeypatch, tmp_path, count
):
    import asyncio
    import base64
    import json

    from test_workspace_mcp import (
        approval,
        managed_operator_settings,
        operator,
        refused,
        stdio,
        tool,
    )

    runs, _, cloud, request = aws_managed
    settings = managed_operator_settings(settings, aws_managed, tmp_path, monkeypatch)
    opts = dict(dataset=request.source.id, name="retry", method="sft", serving_requests=count)

    async def exercise(http):
        async with stdio(http, settings, max_hold=None) as readonly:
            inspect = await tool(readonly, "quote_training", **opts, retry_on_capacity=True)
            assert "approval_digest" not in inspect
            fragment = inspect["studio_path"].split("#review=")[1]
            handoff = json.loads(base64.urlsafe_b64decode(fragment + "==="))
            assert handoff["options"]["retry_on_capacity"] is True
            assert handoff["version"] == inspect["workflow"]["version_sha256"]
        async with stdio(http, settings, max_hold="2.50") as low:
            original = await tool(low, "quote_training", **opts)
            assert "approval_digest" in original
            blocked = await tool(low, "quote_training", **opts, retry_on_capacity=True)
            assert "approval_digest" not in blocked and blocked["inspect_only"]
            assert not {"stage_budget", "request_fit"}.intersection(blocked)
        async with stdio(http, settings, max_hold="5") as client:
            quote = await tool(client, "quote_training", **opts, retry_on_capacity=True)
            extra = quote["request"]["capacity_retry_usd"]
            assert Decimal(quote["total_hold_usd"]) == Decimal(
                original["total_hold_usd"]
            ) + Decimal(extra)
            assert quote["workflow"]["limits_usd"]["capacity_retry"] == extra
            assert quote["workflow"]["limits_usd"]["combined"] == quote["total_hold_usd"]
            await refused(
                client, "start_training", **approval(quote, max_hold_usd=original["total_hold_usd"])
            )
            assert not runs.journal.list()
            launched = await tool(client, "start_training", **approval(quote))
            assert launched["workflow"] == quote["workflow"]
            assert runs.journal.get(launched["id"])["request"]["serving_requests"] == count
            assert not cloud.calls

    with operator(settings) as http:
        asyncio.run(exercise(http))


def automatic_run(aws_managed, *, requests=4):
    runs, backend, cloud, req = aws_managed
    request = req.model_copy(update={"serving_requests": requests})
    preview = runs.prepare(request, include_capacity_retry=True)
    offer = preview["capacity_retry"]
    approved = request.model_copy(update={"capacity_retry_usd": Decimal(offer["max_serving_usd"])})
    runs.submit(approved, "operator", reviewed_workflow=offer["workflow"]["version_sha256"])
    return runs, backend, cloud, approved


@pytest.mark.parametrize("passes", [True, False])
def test_automatic_retry_requires_fresh_grade(aws_managed, monkeypatch, passes):
    fixture = automatic_run(aws_managed)

    def stopping(runs, key):
        assert runs.get(key)["phase"] == "stopping"
        assert len(runs.journal.list()) == 1

    runs, cloud, parent = failed_endpoint(fixture, requests=4, before_cleanup=stopping)
    failed = runs.get(parent)
    assert failed["next_action"] == "open_capacity_retry", failed["progress"].get("capacity_retry")
    identifier = failed["progress"]["capacity_retry"]["run_id"]
    child = runs.get(identifier)
    assert child["phase"] == "queued" and child["serving_from"] == parent
    assert child["request"]["max_training_usd"] == "0"
    assert "capacity_retry_usd" not in child["request"]
    assert child["workflow"]["stages"]["evaluation"] == failed["workflow"]["stages"]["evaluation"]
    assert child["workflow"]["serving_requests"] == 4
    assert [item["stage"] for item in child["compute"]] == ["serving"]
    assert child["compute"][0]["held_usd"] == failed["workflow"]["limits_usd"]["capacity_retry"]
    assert all(Decimal(item["held_usd"]) > 0 for item in failed["compute"])
    runs.controller.tick(parent)
    assert len(runs.journal.list()) == 2
    assert "capacity_retry" not in ModelInventory(runs).get(parent)
    assert not cloud.calls
    evaluating(aws_managed, monkeypatch, pass_gate=passes, prepared=(child, None))
    runs.controller.tick(identifier)
    graded = runs.get(identifier)
    assert ("endpoint" in graded["progress"]) == passes
    assert not any(name == "create_training_job" for name, _ in cloud.calls)
    assert sum(name == "create_endpoint" for name, _ in cloud.calls) == 1


@pytest.mark.parametrize("passes", [True, False])
def test_capacity_retry_limited_original_traffic_after_fresh_grade(
    aws_managed, monkeypatch, passes
):
    from test_managed_sagemaker import review_session

    runs, cloud, parent = failed_endpoint(aws_managed, requests=4)
    original = runs.journal.get(parent)
    saved = SavedServing(runs)
    limits = ModelInventory(runs).get(parent)["capacity_retry"]
    detail = runs.get(parent, include_recovery=True)
    assert detail["next_action"] == "review_retry"
    assert detail["checkpoint_recovery"] == {
        "parent_run_id": parent,
        "state": "review_retry",
    }
    assert limits["serving_requests"] == 4 and limits["serving_seconds"] == 900
    with pytest.raises(Conflict):
        saved.quote_evaluation(parent, "checkpoint", 900)
    for sec, n in [(901, 4), (900, 5)]:
        with pytest.raises(Conflict):
            saved.quote(parent, sec, n)
    assert not cloud.calls
    # A different approved GPU and a fresh fully funded quote. No authority carries over.
    runs.profile.name = "hosting-retry"
    runs.profile.compute.aws.instance_types = ["ml.g5.4xlarge"]
    runs.profile.compute.full_hourly_usd = Decimal("2.03")
    request = review_session(runs, parent, requests=4)
    child = saved.submit(parent, request, "operator")
    assert child["serving_from"] == parent and child["request"]["max_training_usd"] == "0"
    assert [h["stage"] for h in child["compute"]] == ["serving"]
    assert saved.submit(parent, request, "operator")["id"] == child["id"]
    assert runs.journal.get(parent) == original
    identifier = child["id"]
    assert "capacity_retry" not in ModelInventory(runs).get(parent)
    _, key = evaluating(aws_managed, monkeypatch, pass_gate=passes, prepared=(child, None))
    runs.controller.tick(identifier)
    record = runs.journal.get(identifier)
    if passes:
        assert record["phase"] == "serving" and record["result"]["evaluation"]["gate_passed"]
        runs.controller.stopping(identifier, "Test finished")
    else:
        assert "endpoint" not in record["result"]
    for _ in range(4):
        runs.controller.tick(identifier)
    assert cloud.objects[key]["EndpointStatus"] == "Deleting"
    cloud.objects.pop(key)
    for _ in range(6):
        runs.controller.tick(identifier)
    assert runs.journal.get(identifier)["result"]["cleanup_complete"]
    assert runs.journal.get(parent) == original
    assert not any(name == "create_training_job" for name, _ in cloud.calls)
    assert sum(name == "create_endpoint" for name, _ in cloud.calls) == 1
    config = next(b for name, b in cloud.calls if name == "create_endpoint_config")
    variant = config["ProductionVariants"][0]
    assert variant.get("InstanceType") == "ml.g5.4xlarge" or variant.get("InstancePools") == [
        {"InstanceType": "ml.g5.4xlarge", "Priority": 1}
    ]
    inventory = ModelInventory(runs)
    model = inventory.get(parent)
    assert model["evaluation"] is None and model["evaluation_run_id"] == identifier
    assert not {"capacity_retry", "first_evaluation", "serving_session"} & model.keys()
    listed = next(m for m in inventory.list()["items"] if m["id"] == parent)
    assert listed["evaluation_run_id"] == identifier and listed["evaluation"] is None
    with pytest.raises(Conflict):
        saved.quote(parent, 900, 4)
    assert compare_base(runs, parent)["test_sha256"] is None
    assert (
        compare_base(runs, parent, latest=True)["test_sha256"]
        == original["workflow"]["test_file_sha256"]
    )
    update_record(runs, identifier, lambda run: run["serving_from"].pop("capacity_retry"))
    with pytest.raises(Conflict, match="Recheck does not match"):
        compare_base(runs, parent, latest=True)
    with pytest.raises(Conflict, match="Recheck does not match"):
        inventory.get(parent)


@pytest.mark.parametrize(
    "change",
    [
        "source",
        "stop",
        "evaluation",
        "endpoint",
        "budget",
        "test",
        "failed",
        "region",
        "unapproved",
    ],
)
def test_capacity_retry_cannot_change_contract(aws_managed, change):
    from test_managed_sagemaker import review_session

    runs, cloud, parent = failed_endpoint(aws_managed, requests=4)
    request = review_session(runs, parent, requests=4)
    if change == "unapproved":
        runs.profile.compute.aws.inference_ami = "another-image"
    elif change == "region":
        runs.profile.compute.aws.region = "us-west-2"
    elif change == "budget":
        runs.profile.max_reserved_usd = Decimal("0")
    else:

        def edit(p):
            if change == "source":
                p["source"]["evidence_kind"] = "customer"
            if change == "stop":
                p["stop_requested"] = True
            if change == "evaluation":
                p["result"]["evaluation"] = {"gate_passed": False}
            if change == "endpoint":
                p["result"]["endpoint"] = {}
            if change == "test":
                p["workflow"]["test_file_sha256"] = "a" * 64
            if change == "failed":
                p["result"]["provider_status"] = "health_check_failed"

        update_record(runs, parent, edit)
    with pytest.raises(Conflict):
        SavedServing(runs).submit(parent, request, "operator")
    assert not cloud.calls
