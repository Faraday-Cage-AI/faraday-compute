"""Synthetic positions and batched request timing have no access to raw customer data."""

import asyncio
from decimal import Decimal
from types import SimpleNamespace
from uuid import uuid4

import pytest
from pydantic import ValidationError

from faraday_compute.evaluation_cases import case_results
from faraday_compute.mcp.operator import Problem
from faraday_compute.mcp.training import RunStatus, case_page, training_status


def report():
    return {
        "passed": 1,
        "errors": 1,
        "total": 3,
        "batch_size": 2,
        "batches": 2,
        "synthetic_test_rows": {"incorrect": [1], "errors": [2]},
        "synthetic_batches": [
            {"rows": [2, 3], "latency_ms": 100},
            {"rows": [1], "latency_ms": 250},
        ],
    }


def test_allocate_only_timed_calls_once_in_original_order():
    out = case_results(report(), {"hourly_usd": "3.60", "estimated_usd": "12"})
    assert [o["result"] for o in out] == ["incorrect", "error", "correct"]
    assert [o["batch"] for o in out] == [2, 1, 1]
    assert [o["latency_ms"] for o in out] == [250, 100, 100]
    assert sum(Decimal(o["estimated_call_usd"]) for o in out) == Decimal("0.00035")
    assert out[1]["estimated_call_usd"] == out[2]["estimated_call_usd"] == "0.000050000000"
    for rate in [None, "wrong", "-1", "Infinity", "NaN"]:
        assert all(
            o["estimated_call_usd"] is None for o in case_results(report(), {"hourly_usd": rate})
        )


@pytest.mark.parametrize(
    "bad",
    [
        {"total": 1},
        {"passed": 2},
        {"errors": 0},
        {"batch_size": False},
        {"batches": 1},
        {"synthetic_batches": []},
        {"synthetic_test_rows": {"incorrect": [1], "errors": [1]}},
        {"synthetic_test_rows": {"incorrect": [False], "errors": [3]}},
    ],
)
def test_reject_inconsistent_report(bad):
    assert case_results(report() | bad, {}) is None


@pytest.mark.parametrize(
    "bad",
    [
        {"rows": [0, 1]},
        {"rows": [2, 1]},
        {"rows": [2, 2]},
        {"rows": [2]},
        {"rows": [True, 3]},
        {"latency_ms": float("inf")},
        {"latency_ms": -1},
        {"latency_ms": True},
        {"answer": "private"},
    ],
)
def test_reject_inconsistent_batch(bad):
    receipt = report()
    receipt["synthetic_batches"][0].update(bad)
    assert case_results(receipt, {}) is None


def test_mcp_case_pages_and_restricted_fields():
    data = {
        "total": 51,
        "passed": 51,
        "errors": 0,
        "synthetic_batches": [{"rows": [i], "latency_ms": 1} for i in range(1, 52)],
    }
    run = {"progress": {"evaluation": data}, "evaluation_cases": case_results(data, {})}
    first = case_page(run, 1)
    assert len(first["items"]) == 50 and first["next_case"] == 51
    assert case_page(run, 51)["items"][0]["row"] == 51 and case_page(run, 51)["next_case"] is None
    assert case_page({}, 1) == {"available": False}
    run["evaluation_cases"][-1]["result"] = "error"
    with pytest.raises(Problem):
        case_page(run, 1)
    run["evaluation_cases"][-1]["input"] = "private"
    with pytest.raises(ValidationError):
        case_page(run, 1)


def test_refuse_swapped_positions_and_costs_on_the_mcp_boundary():
    rate = {"hourly_usd": "3.60"}
    rows = case_results(report(), rate)
    run = {
        "progress": {"evaluation": report()},
        "evaluation_cases": rows,
        "compute_estimates": {"serving": rate},
    }
    assert case_page(run, 1)["items"] == rows
    rows[0]["result"], rows[1]["result"] = rows[1]["result"], rows[0]["result"]
    with pytest.raises(Problem):
        case_page(run, 1)
    run["evaluation_cases"] = case_results(report(), rate)
    run["evaluation_cases"][2]["estimated_call_usd"] = "0.000000000000"
    with pytest.raises(Problem):
        case_page(run, 1)


def test_mcp_status_makes_no_second_request_for_rows():
    identifier = uuid4()
    calls = []

    async def fetch(path):
        calls.append(path)
        return {
            "id": identifier.hex,
            "request": {"recipe": {"method": "sft"}},
            "progress": {"evaluation": report()},
            "evaluation_cases": case_results(report(), {}),
        }

    op = SimpleNamespace(request=fetch)
    result = asyncio.run(training_status(op, RunStatus(run_id=identifier, case_start=1)))
    assert len(calls) == 1 and calls[0] == f"managed-runs/{identifier}?include_cases=true"
    assert [v["row"] for v in result["evaluation_cases"]["items"]] == [1, 2, 3]
    plain = asyncio.run(training_status(op, RunStatus(run_id=identifier)))
    assert calls[-1] == f"managed-runs/{identifier}"
    assert "evaluation_cases" not in plain and "synthetic_batches" not in str(plain)
