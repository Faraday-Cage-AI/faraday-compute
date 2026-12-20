"""Review the actual workspace ledger across allowances and reporting periods."""

import asyncio
import json
from datetime import UTC, datetime
from decimal import Decimal
from uuid import uuid4

import psycopg
import pytest
from fastapi.testclient import TestClient
from test_inference_budget import allowance, charge, chat, endpoint
from test_inference_budget import setup as setup
from test_workspace_mcp import operator, stdio, tool
from typer.testing import CliRunner

from faraday_compute import request_holds, workspace_budget
from faraday_compute.api import create_app
from faraday_compute.cli import app
from faraday_compute.store import Conflict

PATH = "/v1/workspace-budget/request-holds"


def reserve(service, status, *, name="one", budget="pilot-budget", estimate=None):
    key = str(uuid4())
    service._reserve(endpoint(name, budget), key, 10)
    if status != "pending":
        service._settle(key, estimate, status=status, provider_request_id="provider-secret-canary")
    return key


def test_workspace_and_project_breakdown_includes_prior_holds_without_payloads(
    setup, settings, monkeypatch
):
    service, calls, _ = setup
    service.budgets.create(
        allowance().model_copy(
            update={
                "name": "another",
                "project": "second",
                "reserve_per_request_usd": Decimal("0.000001"),
            }
        )
    )
    service.register(endpoint("three", "another"))
    first = service.complete(chat())["id"]
    second = reserve(service, "failed")
    third = reserve(service, "pending")
    fourth = reserve(service, "unknown", name="three", budget="another")
    monkeypatch.setattr(workspace_budget, "utc_now", lambda: datetime(2099, 1, 1, tzinfo=UTC))
    original = workspace_budget.read(service.store, include_projects=True)
    expected = original["usage"]["inference"]["held_usd"]
    assert expected == "0.300001"
    with TestClient(create_app(settings)) as api:
        assert api.get(PATH).status_code == 401
        api.headers["Authorization"] = f"Bearer {settings.token}"
        data = api.get(PATH).json()
        assert "canary" not in str(data) and "Synthetic budget review" not in str(data)
        assert data["total"] == {"held_usd": expected, "count": 4}
        assert [r["request_id"] for r in data["items"]] == [first, second, third, fourth]
        assert data["by_status"] == {
            status: {"held_usd": "0.000001" if status == "unknown" else "0.100000", "count": 1}
            for status in ("completed", "failed", "pending", "unknown")
        }
        report = api.get(PATH, params={"project": "pilot", "status": "failed"}).json()
        assert report["total"] == {"held_usd": "0.300000", "count": 3}
        assert report["by_status"]["unknown"]["count"] == 0
        assert [r["request_id"] for r in report["items"]] == [second]
        assert report["items"][0]["budget"] == "pilot-budget"
        empty = api.get(PATH + "?project=pilot&status=unknown").json()
        assert empty["total"] == report["total"] and empty["by_status"] == report["by_status"]
        assert not empty["items"] and empty["next_after"] is None
        assert api.get(PATH + "?project=absent").json()["total"]["count"] == 0
        for args in ("limit=51", "after=-1", "status=success", "project=bad!", "tenant=other"):
            assert api.get(PATH + "?" + args).status_code == 422
        monkeypatch.setenv("FARADAY_DATA_DIR", str(settings.data_dir))
        result = CliRunner().invoke(
            app, ["managed", "request-holds", "--project", "pilot", "--status", "failed"]
        )
        assert result.exit_code == 0, result.output
        assert json.loads(result.output) == report
    assert workspace_budget.read(service.store, include_projects=True) == original
    assert len(calls) == 1


def test_keyset_survives_reconciliation_and_uses_only_open_holds(setup):
    service, calls, _ = setup
    ids = [reserve(service, "failed"), reserve(service, "completed"), reserve(service, "unknown")]
    page = request_holds.read(service.store, request_holds.Query(limit=1))
    assert str(page.items[0].request_id) == ids[0] and page.next_after
    service.budgets.reconcile(ids[0], charge("0.01"))
    second = request_holds.read(service.store, request_holds.Query(limit=1, after=page.next_after))
    assert str(second.items[0].request_id) == ids[1] and second.next_after
    assert second.total.held_usd == "0.200000"
    service.budgets.reconcile(ids[2], charge("0"))
    last = request_holds.read(service.store, request_holds.Query(after=second.next_after))
    assert not last.items and last.next_after is None and last.total.count == 1
    assert not calls


def test_mcp_real_client_uses_actual_overrun_without_exposing_provider_metadata(setup, settings):
    service, calls, _ = setup
    reserve(service, "completed")
    key = reserve(service, "failed", estimate=Decimal("0.1100001"))

    async def run(api):
        async with stdio(api, settings, max_hold="1.00") as client:
            initial = await tool(client, "list_request_holds", project="pilot", limit=1)
            assert initial["total"] == {"held_usd": "0.210001", "count": 2}
            assert "canary" not in str(initial)
            result = await tool(
                client, "list_request_holds", project="pilot", after=initial["next_after"]
            )
            assert result["next_after"] is None
            assert result["studio_path"] == "/studio/budgets?workspace=home"
            assert "canary" not in str(result)
            (row,) = result["items"]
            assert row["review_required"] and row["held_usd"] == "0.110001"
            assert row["request_id"] == key
            assert (await tool(client, "inference_status", request_id=key))["status"] == "failed"

    with operator(settings) as api:
        asyncio.run(run(api))
    assert not calls


@pytest.mark.parametrize("table", ["missing", "receipt", "money"])
def test_incomplete_records_never_show_a_false_balance(setup, table):
    service, _, _ = setup
    reserve(service, "failed")
    with service.store.connection() as db:
        db.execute(
            {
                "missing": "DELETE FROM inference_requests",
                "receipt": "UPDATE inference_requests SET body='{}'",
                "money": "UPDATE inference_budget_reservations SET charge_micro=100",
            }[table]
        )
    with pytest.raises(Conflict, match="Cannot confirm"):
        request_holds.read(service.store, request_holds.Query())


def test_snapshot_keeps_page_consistent_with_totals_during_concurrent_posting(setup, monkeypatch):
    service, _, _ = setup
    key = reserve(service, "completed")
    original = request_holds._summary

    def post(db, project):
        totals = original(db, project)
        service.budgets.reconcile(key, charge("0.02"))
        return totals

    with monkeypatch.context() as m:
        m.setattr(request_holds, "_summary", post)
        reading = request_holds.read(service.store, request_holds.Query())
        assert len(reading.items) == reading.total.count == 1
        assert str(reading.items[0].request_id) == key
    current = request_holds.read(service.store, request_holds.Query())
    assert not current.items and current.total.held_usd == "0.000000"
    assert workspace_budget.read(service.store)["recorded_usd"] == "0.020000"


def test_cli_does_not_initialize_a_missing_ledger(tmp_path, monkeypatch, database_url):
    path = tmp_path / "missing"
    schema = "ws_00000000000000ff"
    monkeypatch.setenv("FARADAY_DATA_DIR", str(path))
    monkeypatch.setenv("FARADAY_DATABASE_SCHEMA", schema)
    result = CliRunner().invoke(app, ["managed", "request-holds"])
    assert result.exit_code == 1 and "Cannot confirm" in result.output
    assert not path.exists()
    with psycopg.connect(database_url) as conn:
        found = conn.execute("SELECT 1 FROM pg_namespace WHERE nspname=%s", (schema,))
        assert found.fetchone() is None
