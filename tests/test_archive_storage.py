"""Read-only archive estimates for the Studio model list, detail and operator tools."""

import asyncio
from dataclasses import replace
from decimal import Decimal

import pytest
from test_checkpoint_comparison import update_record
from test_managed_sagemaker import aws_managed as aws_managed
from test_managed_sagemaker import stopped_model as stopped_model
from test_workspace_mcp import operator, stdio, tool

from faraday_compute import api
from faraday_compute.config import Settings
from faraday_compute.model_inventory import ModelInventory
from faraday_compute.source_eligibility import SourceBlocked


def test_archive_estimate_uses_publication_receipt_without_provider_calls(
    stopped_model, monkeypatch
):
    runs, cloud, identifier = stopped_model
    inventory = ModelInventory(runs)
    before = runs.journal.get(identifier)
    with runs.store.connection() as db:
        size = runs.journal.operation(db, identifier, "candidate/Archive")["receipt"]["bytes"]
    info = {"project": runs.profile.project, "archive_bytes": size}
    assert inventory.list()["items"][0]["storage"] == info == inventory.get(identifier)["storage"]
    rate = "0.024"
    monkeypatch.setattr(runs, "settings", replace(runs.settings, archive_usd_per_gib_month=rate))
    info.update(
        usd_per_gib_month=rate,
        estimated_monthly_usd=format(Decimal(rate) * size / 2**30, "f"),
    )
    monkeypatch.setattr(api, "ManagedRuns", lambda *args: runs)
    monkeypatch.setattr(api, "ManagedController", lambda *args: runs.controller)
    monkeypatch.setattr(runs.controller, "start", lambda: None)
    monkeypatch.setattr(runs.controller, "close", lambda: None)
    with operator(runs.settings) as http:
        path = "/v1/trained-models"
        assert http.get(path).json()["items"][0]["storage"] == info
        assert http.get(f"{path}/{identifier}").json()["storage"] == info

        async def check():
            async with stdio(http, runs.settings) as client:
                listing = await tool(client, "list_models")
                detail = await tool(client, "model_status", run_id=identifier)
                assert listing["items"][0]["storage"] == info == detail["storage"]

        asyncio.run(check())
    assert before == runs.journal.get(identifier)
    assert not cloud.calls


def test_storage_hidden_after_source_withdrawal_or_bad_receipt(stopped_model, monkeypatch):
    runs, cloud, identifier = stopped_model
    inventory = ModelInventory(runs)
    assert inventory.get(identifier)["storage"]["archive_bytes"] > 0

    def withdrawn(*args, **kwargs):
        raise SourceBlocked("Withdrawn")

    with monkeypatch.context() as patch:
        patch.setattr(runs.drafts.eligibility, "require", withdrawn)
        hidden = inventory.get(identifier)
        assert not hidden["access"]["allowed"] and "storage" not in hidden
        assert "storage" not in inventory.list()["items"][0]
    update_record(runs, identifier, lambda run: run["result"].pop("candidate_operations"))
    model = inventory.get(identifier)
    assert model["access"]["allowed"] and "storage" not in model
    assert not cloud.calls


@pytest.mark.parametrize("rate", ["-0.1", "inf", "NaN", "1e9", "1.000000001", "01", "10000"])
def test_invalid_storage_rate_rejected(monkeypatch, rate):
    monkeypatch.setenv("FARADAY_ARCHIVE_USD_PER_GIB_MONTH", rate)
    with pytest.raises(ValueError, match="GiB-month"):
        Settings.from_env()
