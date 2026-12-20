"""Budget inspection must include retired placements without exposing operator records."""

import asyncio
import json
from datetime import UTC, datetime
from decimal import Decimal
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient
from test_managed_holds import finish
from test_managed_sagemaker import aws_managed as aws_managed
from test_workspace_mcp import operator, stdio, tool
from typer.testing import CliRunner

from faraday_compute import compute_holds, workspace_budget
from faraday_compute.api import create_app
from faraday_compute.cli import app
from faraday_compute.managed_store import ManagedStore
from faraday_compute.source_data import encode, sha
from faraday_compute.store import Conflict

PATH = "/v1/workspace-budget/compute-holds"


def test_earlier_profiles_have_receipts_even_after_the_budget_resets(aws_managed, monkeypatch):
    runs, _, cloud, request = aws_managed
    original = runs.profile
    first = runs.submit(request, "test")["id"]
    finish(runs, first)
    runs.profile = original.model_copy(update={"name": "current"})
    second = runs.submit(request.model_copy(update={"id": uuid4()}), "test")["id"]
    before = runs.journal.events(first)
    cloud.calls.clear()
    monkeypatch.setattr(workspace_budget, "utc_now", lambda: datetime(2099, 1, 1, tzinfo=UTC))
    with TestClient(create_app(runs.settings)) as api:
        assert api.get(PATH).status_code == 401
        api.headers["Authorization"] = f"Bearer {runs.settings.token}"
        summary = api.get("/v1/workspace-budget").json()
        page = api.get(PATH).json()
        assert (
            page["total"]
            == {"count": 4, "held_usd": summary["held_usd"]}
            == {"count": 4, "held_usd": "8.000000"}
        )
        assert page["by_status"] == {
            "active": {"count": 2, "held_usd": summary["active_compute_held_usd"]},
            "needs_evidence": {"count": 2, "held_usd": summary["finished_compute_held_usd"]},
            "needs_cleanup": {"count": 0, "held_usd": "0.000000"},
        }
        assert [row["run_id"] for row in page["items"]] == [first, first, second, second]
        assert [row["kind"] for row in page["items"]] == ["training", "serving"] * 2
        assert all(
            set(row) == {"project", "profile", "created_at", "held_usd", "kind", "run_id", "status"}
            for row in page["items"]
        )
        assert api.get(PATH, params={"project": original.project}).json()["total"] == page["total"]
        scoped = api.get(PATH + "?profile=current&status=needs_evidence").json()
        assert scoped["items"] == [] and scoped["total"]["held_usd"] == "4.000000"
        assert api.get(PATH + "?project=absent").json()["total"]["count"] == 0
        for args in ("limit=51", "after=-1", "tenant=other", "status=paid", "profile=bad!"):
            assert api.get(PATH + "?" + args).status_code == 422
        monkeypatch.setenv("FARADAY_DATA_DIR", str(runs.settings.data_dir))
        monkeypatch.setenv("FARADAY_TENANT", runs.settings.tenant)
        result = CliRunner().invoke(app, ["managed", "compute-holds"])
        assert result.exit_code == 0, result.output
        assert json.loads(result.output) == page
        assert api.get("/v1/workspace-budget").json() == summary
    other = ManagedStore(runs.store, "other")
    assert not compute_holds.read(other, compute_holds.Query()).items
    assert before == runs.journal.events(first)
    assert not cloud.calls


def test_mcp_finds_the_second_stage_after_first_settles(aws_managed):
    runs, _, cloud, request = aws_managed
    key = runs.submit(request, "test")["id"]
    finish(runs, key)
    cloud.calls.clear()

    async def exercise(api):
        async with stdio(api, runs.settings) as client:
            page = await tool(client, "list_compute_holds", limit=1)
            assert page["total"] == {"count": 2, "held_usd": "4.000000"}
            assert page["items"][0]["run_id"] == key
            assert page["studio_path"] == "/studio/budgets?workspace=home"
            runs.journal.reconcile(key, "training", Decimal("0.000001"), "fixture", 0, "test")
            result = await tool(
                client,
                "list_compute_holds",
                profile=runs.profile.name,
                status="needs_evidence",
                after=page["next_after"],
            )
            assert result["next_after"] is None and result["total"]["held_usd"] == "2.000000"
            assert result["items"][0]["kind"] == "serving"
            assert result["items"][0]["run_id"] == key
            assert (await tool(client, "training_status", run_id=key))["phase"] == "stopped"

    with operator(runs.settings) as api:
        asyncio.run(exercise(api))
    assert not cloud.calls


def test_evaluation_is_distinct_and_missing_cleanup_keeps_funds_reserved(aws_managed):
    runs, _, _, request = aws_managed
    key = runs.submit(request, "test")["id"]
    finish(runs, key)
    with runs.store.connection() as db:
        # Simulate an earlier endpoint receipt before cleanup was confirmed.
        row, _ = runs.journal._row(db, key)
        row.pop("digest")
        row["serving_from"] = {"evaluation_only": "base"}
        row["result"].pop("cleanup_complete")
        row["digest"] = sha(encode(row))
        db.execute("UPDATE managed_runs SET body=? WHERE id=?", (json.dumps(row), key))
        db.execute("DELETE FROM managed_compute_holds WHERE run_id=? AND stage='training'", (key,))
    page = compute_holds.read(runs.journal, compute_holds.Query(status="needs_cleanup"))
    assert page.items[0].kind == "evaluation"
    summary = workspace_budget.read(runs.store, include_projects=True)
    assert page.total.held_usd == summary["usage"]["evaluation"]["held_usd"] == "2.000000"
    assert page.by_status["needs_cleanup"] == page.total


@pytest.mark.parametrize(
    "sql",
    [
        "UPDATE managed_compute_holds SET charge_micro=0",
        "UPDATE managed_runs SET body='{}'",
        "UPDATE managed_profiles SET digest='broken'",
    ],
)
def test_inconsistent_receipts_never_expose_provider_records(aws_managed, sql):
    runs, _, _, request = aws_managed
    runs.submit(request, "test")
    with runs.store.connection() as db:
        db.execute(sql)
    with pytest.raises(Conflict, match="^Cannot confirm compute holds. Ask the operator"):
        compute_holds.read(runs.journal, compute_holds.Query())
