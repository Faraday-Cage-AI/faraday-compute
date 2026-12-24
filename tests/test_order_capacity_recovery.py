"""An opt-in retry may change the GPU, never the test set or the release rule."""

from decimal import Decimal

import pytest
from test_base_check import automatic_run, failed_endpoint
from test_managed_orders import orders
from test_managed_sagemaker import aws_managed as aws_managed
from test_managed_sagemaker import evaluating

from faraday_compute.checkpoint_comparison import compare_base
from faraday_compute.managed_serving import SavedServing
from faraday_compute.model_inventory import ModelInventory
from faraday_compute.order_practice import order_decision
from faraday_compute.store import Conflict


@pytest.mark.parametrize("requests", [0, 4])
@pytest.mark.parametrize("unsafe", [True, False])
def test_order_capacity_recovery_uses_one_full_test(
    settings, aws_managed, monkeypatch, requests, unsafe
):
    fixture = orders(settings, aws_managed)
    runs, backend, cloud, req = fixture
    backend.aws.enable_thinking = False
    req.recipe.order_balance = "v1"
    initial = automatic_run(fixture, requests=requests)
    runs, cloud, key = failed_endpoint(initial, requests=requests)
    parent = runs.journal.get(key)
    retry = parent["result"]["capacity_retry"]
    assert "run_id" in retry, retry
    child = runs.journal.get(retry["run_id"])
    assert child["workflow"]["raw_order_check"] is True
    assert child["workflow"]["stages"]["evaluation"] == parent["workflow"]["stages"]["evaluation"]
    assert child["request"]["recipe"]["order_balance"] == "v1"
    assert child["request"]["evaluation"] == parent["request"]["evaluation"]
    assert Decimal(child["request"]["max_training_usd"]) == 0
    assert "capacity_retry_usd" not in child["request"]
    assert child["request"]["serving_requests"] == requests
    assert len(runs.journal.list()) == 2
    _, endpoint = evaluating(fixture, monkeypatch, prepared=(child, None))
    touched = []

    def complete(body):
        if isinstance(body, list):
            return [complete(item) for item in body]
        correct = order_decision(body["messages"][0]["content"])
        prediction = correct
        if unsafe and correct == "hold" and not touched:
            prediction = "ship"
            touched.append(prediction)
        return {
            "choices": [
                {"finish_reason": "stop", "message": {"role": "assistant", "content": prediction}}
            ]
        }

    monkeypatch.setattr(backend, "completion", lambda _: complete)
    runs.controller.tick(child["id"])
    result = runs.journal.get(child["id"])["result"]
    report = result["evaluation"]
    assert report["total"] == report["raw_orders"]["checked"] == parent["source"]["counts"]["test"]
    assert report["raw_orders"]["false_release"] == int(unsafe)
    assert report["gate_passed"] is not unsafe
    assert ("endpoint" in result) is (bool(requests) and not unsafe)
    assert not any(name == "create_training_job" for name, _ in cloud.calls)
    assert sum(name == "create_endpoint" for name, _ in cloud.calls) == 1
    assert (
        compare_base(runs, key, latest=True)["test_sha256"]
        == parent["workflow"]["test_file_sha256"]
    )
    if requests and not unsafe:
        runs.stop(child["id"], "operator")
    runs.controller.tick(child["id"])
    cloud.objects.pop(endpoint)
    for _ in range(5):
        runs.controller.tick(child["id"])
    assert runs.get(child["id"])["phase"] == ("evaluation_failed" if unsafe else "stopped")
    model = ModelInventory(runs).get(key)
    assert model["evaluation_run_id"] == child["id"]
    assert model["evaluation"] is None
    assert not {"first_evaluation", "capacity_retry", "serving_session"} & model.keys()
    saved = SavedServing(runs)
    with pytest.raises(Conflict):
        saved.quote(key, 900, 4)
    with pytest.raises(Conflict):
        saved.quote_evaluation(key, "checkpoint", 900)


def test_recovery_requires_an_order_policy_and_separate_approval(settings, aws_managed):
    runs, _, cloud, req = orders(settings, aws_managed, None)
    assert "capacity_retry" not in runs.prepare(req, include_capacity_retry=True)
    assert not cloud.calls and not runs.journal.list()
    runs.profile.raw_order_min_score = 1.0
    offer = runs.prepare(req, include_capacity_retry=True)["capacity_retry"]
    assert offer["workflow"]["minimum"] == 1.0
    with pytest.raises(Conflict):
        runs.submit(
            req.model_copy(update={"capacity_retry_usd": Decimal(offer["max_serving_usd"])}),
            "operator",
        )
    assert not cloud.calls and not runs.journal.list()


def test_recovery_no_automatic_order_retry_without_opt_in(settings, aws_managed):
    fixture = orders(settings, aws_managed, 1.0)
    runs, cloud, key = failed_endpoint(fixture, requests=4)
    assert "capacity_retry" not in runs.journal.get(key)["result"]
    with pytest.raises(Conflict):
        SavedServing(runs).quote(key, 900, 4)
    assert not cloud.calls and len(runs.journal.list()) == 1


def test_order_retry_refuses_different_grader(settings, aws_managed, monkeypatch):
    fixture = orders(settings, aws_managed, 1.0)
    approved = automatic_run(fixture)

    def change(*_):
        monkeypatch.setattr(
            "faraday_compute.managed_serving.harness", lambda *_: ("text", "0" * 64)
        )

    runs, cloud, key = failed_endpoint(approved, requests=4, before_cleanup=change)
    assert runs.journal.get(key)["result"]["capacity_retry"] == {"blocked": "review"}
    assert len(runs.journal.list()) == 1 and not cloud.calls


def test_order_retry_mcp_quotes_both_sessions(settings, aws_managed):
    import asyncio
    from types import SimpleNamespace
    from unittest.mock import Mock

    from faraday_compute.managed_models import ManagedRunOptions
    from faraday_compute.mcp.operator import Problem
    from faraday_compute.mcp.training import Training, quote_training

    runs, backend, cloud, req = orders(settings, aws_managed, 1.0)
    backend.aws.enable_thinking = False

    async def preview(route, body=None, **kwargs):
        if route == "managed-runs/catalog":
            return runs.catalog()
        assert route == "managed-runs/prepare"
        data = runs.prepare(ManagedRunOptions.model_validate(body))
        if changed:
            data["raw_order_review"]["min_score"] = 0.8
        return data | {"profile_sha256": runs.profile_sha256()}

    op = SimpleNamespace(
        workspace="home",
        target="default",
        tenant="demo",
        request=preview,
        remember=Mock(),
        max_hold=10,
    )
    request = Training(
        dataset=req.source.id,
        name="shipment",
        method="sft",
        model="tiny",
        order_balance=True,
        full_test_split=True,
        serving_requests=4,
        retry_on_capacity=True,
    )
    changed = False
    result = asyncio.run(quote_training(op, request))
    assert result["reserved"] is False and result["workflow"]["minimum"] == 1.0
    assert result["request"]["recipe"]["order_balance"] == "v1"
    assert result["request"]["evaluation"]["max_samples"] == result["counts"]["test"]
    limits = result["workflow"]["limits_usd"]
    assert Decimal(result["total_hold_usd"]) == sum(
        Decimal(limits[s])
        for s in ("training", "evaluation_and_serving", "requests", "capacity_retry")
    )
    changed = True
    with pytest.raises(Problem):
        asyncio.run(quote_training(op, request))
    op.remember.assert_called_once()
    assert not cloud.calls and not runs.journal.list()
