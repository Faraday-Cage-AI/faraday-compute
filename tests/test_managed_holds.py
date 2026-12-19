"""The current profile owns the whole allowance, regardless of which runs are visible."""

from decimal import Decimal
from uuid import uuid4

import pytest
from test_managed_sagemaker import aws_managed as aws_managed

from faraday_compute.store import Conflict


def finish(runs, identifier):
    runs.stop(identifier, "test")
    runs.controller.tick(identifier)
    assert runs.journal.get(identifier)["phase"] == "stopped"


def test_catalog_distinguishes_reserved_budget_from_charges(aws_managed):
    runs, _, cloud, request = aws_managed

    def allowance():
        return runs.catalog()["compute_allowance"]

    identifier = runs.submit(request, "test")["id"]
    assert allowance()["active_held_usd"] == "4.000000"
    assert allowance()["finished_holds"]["run_count"] == 0
    with pytest.raises(Conflict, match="cleanup"):
        runs.journal.reconcile(identifier, "training", Decimal(0), "fixture", 0, "test")
    finish(runs, identifier)
    current = allowance()
    assert current["active_runs"] == 0
    assert current["active_held_usd"] == current["recorded_charges_usd"] == "0.000000"
    assert current["available_usd"] == "6.000000"
    assert current["finished_holds"] == {
        "total_usd": "4.000000",
        "training_usd": "2.000000",
        "serving_usd": "2.000000",
        "run_count": 1,
        "items": [{"run_id": identifier, "held_usd": "4.000000"}],
    }
    # A partial reconciliation must leave the other stage's full hold intact.
    runs.journal.reconcile(identifier, "training", Decimal("0.250001"), "fixture", 0, "test")
    current = allowance()
    assert current["available_usd"] == "7.749999"
    assert current["finished_holds"]["training_usd"] == "0.000000"
    assert current["finished_holds"]["items"] == [{"run_id": identifier, "held_usd": "2.000000"}]
    assert current["finished_holds"]["total_usd"] == current["held_usd"] == "2.000000"
    runs.journal.reconcile(identifier, "serving", Decimal(0), "fixture", 0, "test")
    current = allowance()
    assert current["available_usd"] == "9.749999" and current["recorded_charges_usd"] == "0.250001"
    assert current["held_usd"] == "0.000000"
    assert current["finished_holds"]["items"] == []
    assert current["finished_holds"]["run_count"] == 0
    assert not cloud.calls


def test_hold_summary_counts_all_runs_but_bounds_the_list_to_one_profile(aws_managed):
    runs, _, cloud, request = aws_managed
    old = runs.submit(request, "test")["id"]
    finish(runs, old)
    runs.profile = runs.profile.model_copy(
        update={"name": "next", "max_reserved_usd": Decimal("100")}
    )
    ids = []
    for _ in range(12):
        identifier = runs.submit(request.model_copy(update={"id": uuid4()}), "test")["id"]
        finish(runs, identifier)
        ids.append(identifier)
    runs.submit(request.model_copy(update={"id": uuid4()}), "test")
    current = runs.catalog()["compute_allowance"]
    assert current["active_held_usd"] == "4.000000" and current["held_usd"] == "52.000000"
    assert current["available_usd"] == "48.000000"
    finished = current["finished_holds"]
    assert finished["run_count"] == 12 and finished["total_usd"] == "48.000000"
    assert [item["run_id"] for item in finished["items"]] == ids[:10]
    assert not cloud.calls
