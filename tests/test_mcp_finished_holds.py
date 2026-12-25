"""Older operators expose a limited hold index but cannot determine billability."""

import asyncio
import json

import httpx
import pytest

from faraday_compute.mcp.inference import ComputeHolds, list_compute_holds
from faraday_compute.mcp.operator import Operator, Problem

KEY = "a" * 32


def review(*, change=None, code=404, **options):
    requests = []

    def handle(request):
        assert request.method == "GET"
        path = request.url.path.removeprefix("/v1/")
        requests.append(path)
        if path in {"workspace-budget/compute-holds", "workspace-budget/aws-billing"}:
            return httpx.Response(code, text="secret response")
        if path == "workspace-budget":
            data = {
                "compute_profile": {
                    "name": "current",
                    "project": "orders",
                    "held_usd": "2.500000",
                    "finished_held_usd": "2.500000",
                }
            }
        elif path == "managed-runs/catalog":
            data = {
                "profile": "current",
                "project": "orders",
                "compute_holds": {
                    "active_usd": "0.000000",
                    "finished": {
                        "training_usd": "1.000000",
                        "serving_usd": "1.500000",
                        "run_count": 1,
                        "total_usd": "2.500000",
                        "items": [{"run_id": KEY, "held_usd": "2.500000"}],
                    },
                },
            }
        else:
            assert path == "managed-runs/aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaaa"
            data = {
                "id": KEY,
                "phase": "evaluation_failed",
                "tenant": "customer",
                "private": "secret response",
                "compute": [
                    {
                        "stage": stage,
                        "revision": 0,
                        "held_usd": amount,
                        "reserved_usd": amount,
                        "recorded_charge_usd": None,
                    }
                    for stage, amount in (("training", "1.000000"), ("serving", "1.500000"))
                ],
            }
        if change:
            change(path, data, requests.count(path))
        return httpx.Response(200, json=data)

    async def inspect():
        op = Operator(
            "https://example.com", "x" * 40, "home", transport=httpx.MockTransport(handle)
        )
        op.tenant = "customer"
        async with op.http:
            return await list_compute_holds(op, ComputeHolds(**{"profile": "current", **options}))

    return asyncio.run(inspect()), requests


def test_grouped_review_cannot_fall_back_to_incomplete_current_profile():
    with pytest.raises(Problem, match="Grouped review unavailable"):
        review(aws_billing=True, group_by_profile=True, profile=None)
    with pytest.raises(Problem, match="one profile at a time"):
        review(aws_billing=True, group_by_profile=True, profile=None, code=422)


@pytest.mark.parametrize("billing", [True, False])
def test_older_operator_shows_reservations_without_claiming_eligibility(billing):
    result, paths = review(aws_billing=billing, project="orders")
    assert paths[0] == "workspace-budget/" + ("aws-billing" if billing else "compute-holds")
    assert result["billing_available"] is False
    assert result["finished_held_usd"] == "2.500000"
    assert result["finished_stages"] == [
        {"run_id": KEY, "stage": "training", "held_usd": "1.000000"},
        {"run_id": KEY, "stage": "serving", "held_usd": "1.500000"},
    ]
    assert not (result.keys() & {"billing_holds", "items", "total", "next_after"})
    assert "secret" not in json.dumps(result)
    assert paths.count("managed-runs/catalog") == paths.count("workspace-budget") == 2


@pytest.mark.parametrize("code", [401, 403, 409, 429, 500])
def test_no_fallback_for_denial_or_other_errors(code):
    with pytest.raises(Problem, match=f"HTTP {code}") as e:
        review(code=code, change=lambda *args: pytest.fail("unexpected follow-up read"))
    assert "secret" not in str(e.value)


@pytest.mark.parametrize(
    "options",
    [
        {"limit": 1},
        {"profile": None},
        {"profile": "retired"},
        {"after": 1},
        {"project": "another"},
        {"status": "needs_evidence"},
    ],
)
def test_no_partial_or_inexact_review(options):
    with pytest.raises(Problem):
        review(**options)


@pytest.mark.parametrize(
    "case",
    [
        "missing_admin",
        "truncated",
        "changed",
        "active",
        "duplicate",
        "invalid_id",
        "different_run",
        "tenant",
        "charged",
        "swapped",
        "not_finished",
        "revised",
    ],
)
def test_inconsistent_records_do_not_release_or_expose_a_partial_list(case):
    def change(path, data, n):
        if path == "workspace-budget":
            if case == "missing_admin":
                data.clear()
            if case == "changed" and n == 2:
                data["compute_profile"]["held_usd"] = "0.000000"
        elif path == "managed-runs/catalog":
            holds = data["compute_holds"]
            if case == "truncated":
                holds["finished"]["run_count"] = 11
            if case == "active":
                holds["active_usd"] = "1.000000"
            if case == "invalid_id":
                holds["finished"]["items"][0]["run_id"] = "../session"
        else:
            stages = data["compute"]
            if case == "duplicate":
                stages[1]["stage"] = "training"
            if case == "swapped":
                stages[0]["stage"], stages[1]["stage"] = "serving", "training"
            if case == "charged":
                stages[0]["recorded_charge_usd"] = "0.010000"
            if case == "revised":
                stages[0]["revision"] = 1
            if case == "different_run":
                data["id"] = "b" * 32
            if case == "tenant":
                data["tenant"] = "different"
            if case == "not_finished":
                data["phase"] = "serving"

    with pytest.raises(Problem, match="Cannot verify"):
        review(change=change)


def test_reconciled_profile_needs_two_matching_empty_snapshots():
    def empty(path, data, n):
        if path == "workspace-budget":
            data["compute_profile"].update(held_usd="0.000000", finished_held_usd="0.000000")
        elif path == "managed-runs/catalog":
            data["compute_holds"]["finished"].update(
                training_usd="0.000000",
                serving_usd="0.000000",
                total_usd="0.000000",
                run_count=0,
                items=[],
            )
        else:
            pytest.fail("Unexpected run read")

    report, paths = review(change=empty)
    assert report["finished_stages"] == [] and report["finished_held_usd"] == "0.000000"
    assert report["billing_available"] is False
    assert paths.count("managed-runs/catalog") == paths.count("workspace-budget") == 2

    def late_charge(path, data, n):
        if n == 1:
            empty(path, data, n)

    with pytest.raises(Problem, match="Cannot verify"):
        review(change=late_charge)
