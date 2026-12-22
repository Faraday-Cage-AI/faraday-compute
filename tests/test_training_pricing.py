"""Full-window estimates before approval, separate from holds and measured charges."""

from decimal import Decimal
from types import SimpleNamespace

import pytest
from test_customer_verification import PIN, ROOT
from test_customer_verification import bound as bound
from test_managed_sagemaker import aws_managed as aws_managed

from faraday_compute.managed_compute_budget import training_pricing
from faraday_compute.mcp.operator import Problem
from faraday_compute.mcp.training import review_training_pricing

L4, A10 = "ml.g6.xlarge", "ml.g5.xlarge"
RATES = {
    "region": "us-east-1",
    "reviewed_on": "2026-12-12",
    "training": {A10: "1.1", L4: "1.4"},
    "serving": {A10: "1.3", L4: "1.2"},
}


def test_review_uses_independent_stage_order_without_reserving(bound):
    _, runs, api, cloud, request = bound
    before = runs.catalog()["compute_allowance"]
    body = request.model_dump(mode="json")

    def quote(**changes):
        response = api.post(
            ROOT + "/prepare", json=body | changes, headers={PIN: runs.profile_sha256()}
        )
        assert response.status_code == 200, response.text
        return response.json()

    original = quote()
    assert "training_pricing" not in original
    runs.rates = RATES
    reviewed = quote()
    assert reviewed["customer_compute"] == runs.profile.customer_cloud.summary()
    assert reviewed["workflow"]["limits_usd"] == original["workflow"]["limits_usd"]
    assert reviewed["compute_hold_usd"] == original["compute_hold_usd"] == "4.000000"
    assert reviewed["reserved"] is False
    prices = reviewed["training_pricing"]
    assert prices == {
        "training_seconds": 600,
        "serving_seconds": 900,
        "cleanup_seconds": 1800,
        "overhead_usd": "0",
        "training": [
            {"instance_type": A10, "hourly_usd": "1.1", "full_stage_usd": "0.733334"},
            {"instance_type": L4, "hourly_usd": "1.4", "full_stage_usd": "0.933334"},
        ],
        "serving": [
            {"instance_type": L4, "hourly_usd": "1.2", "full_stage_usd": "0.900000"},
            {"instance_type": A10, "hourly_usd": "1.3", "full_stage_usd": "0.975000"},
        ],
        "lowest_compute_usd": "1.633334",
        "highest_compute_usd": "1.908334",
    }
    # Saving after evaluation still requires an evaluation endpoint.
    limited = quote(instance_type=L4, serving_requests=0)["training_pricing"]
    assert limited["lowest_compute_usd"] == limited["highest_compute_usd"] == "1.833334"
    assert limited["training"] == prices["training"][1:]
    assert limited["serving"] == prices["serving"][:1]
    assert runs.catalog()["compute_allowance"] == before
    assert not runs.list()["items"] and not cloud.calls

    catalog = runs.catalog()
    review_training_pricing(catalog, reviewed, request, None)
    for key, value in (
        ("training", prices["training"][::-1]),
        ("serving", []),
        ("lowest_compute_usd", "0.000000"),
        ("overhead_usd", "1"),
        ("training_seconds", False),
        ("cleanup_seconds", 0),
    ):
        bad = {**reviewed, "training_pricing": {**prices, key: value}}
        with pytest.raises(Problem, match="training estimate"):
            review_training_pricing(catalog, bad, request, None)
    with pytest.raises(Problem, match="training estimate"):
        review_training_pricing(catalog, reviewed, request, L4)


def test_single_pool_rounds_each_stage_and_charges_overhead_once():
    rate = {"hourly_usd": "0.000001", "cleanup_seconds": 0, "run_overhead_usd": "0.000005"}
    request = SimpleNamespace(
        training_timeout_seconds=60,
        serving_seconds=60,
        recipe=SimpleNamespace(method="sft"),
        max_training_usd=Decimal(2),
        max_serving_usd=Decimal(2),
    )

    def quote():
        return training_pricing(request, execution="kubernetes", rate=rate, selected=None)

    plan = quote()
    assert plan["training"] == [{"hourly_usd": "0.000001", "full_stage_usd": "0.000006"}]
    assert plan["serving"] == [{"hourly_usd": "0.000001", "full_stage_usd": "0.000001"}]
    assert plan["lowest_compute_usd"] == plan["highest_compute_usd"] == "0.000007"
    request.recipe.method = "reward"
    request.max_serving_usd = Decimal(0)
    reward = quote()
    assert reward["serving"] == [] and reward["serving_seconds"] == 0
    assert reward["lowest_compute_usd"] == reward["highest_compute_usd"] == "0.000006"
    assert (
        training_pricing(request, execution="local-qualification", rate=rate, selected=None) is None
    )


def test_changed_rate_or_hold_cannot_understate_a_quote(aws_managed):
    runs, _, _, request = aws_managed
    runs.rates = RATES
    catalog = runs.catalog()
    raw = runs.prepare(request)
    for change in [
        {"instance_types": [L4]},
        {"hourly_usd": "1.19"},
        {"hourly_usd": "Infinity"},
        {"hourly_usd": 2},
        {"hourly_usd": "2.0000001"},
        {"cleanup_seconds": True},
        {"run_overhead_usd": "0.99"},
    ]:
        changed = {**catalog, "compute_rate": {**catalog["compute_rate"], **change}}
        with pytest.raises(Problem, match="training estimate"):
            review_training_pricing(changed, raw, request, None)
    with pytest.raises(Problem, match="training estimate"):
        review_training_pricing(
            catalog, raw, request.model_copy(update={"max_training_usd": Decimal("0.15")}), None
        )
