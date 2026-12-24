"""Saved model ownership and governance with synthetic file-integrity fixtures."""

import asyncio
import json
import shutil
import time
from uuid import UUID, uuid4

import pytest
from fastapi import Request
from fastapi.testclient import TestClient
from test_managed_runs import managed as managed
from test_training_artifact import output as output

from faraday_compute.api import create_app
from faraday_compute.inference_models import AwsIam, InferenceEndpoint, SageMakerDeployment
from faraday_compute.managed_api import managed_router
from faraday_compute.managed_serving import SavedServing
from faraday_compute.model_inventory import ModelFilters, ModelInventory
from faraday_compute.source_data import encode, sha
from faraday_compute.source_eligibility import SourceBlocked
from faraday_compute.store import Conflict
from faraday_compute.training_artifact import binding_for, finalize


def saved_model(managed, output, *, name="owned-model", serving=False, iam=False):
    runs, request = managed
    request = request.model_copy(update={"id": uuid4(), "name": name})
    identifier = runs.submit(request, "tester")["id"]
    return finish_export(runs, output, identifier, serving=serving, iam=iam)


def finish_export(runs, output, identifier, *, serving=False, iam=False):
    template, _, evidence = output
    run = runs.journal.get(identifier)
    folder = runs.files.folder(identifier) / "output"
    shutil.copytree(template, folder)
    spec = {
        "tenant": runs.settings.tenant,
        "method": "sft",
        "max_steps": 100,
        "dataset_sha256": run["source"]["sha256"],
        "base_model_sha256": run["model"]["sha256"],
    }
    binding = binding_for(identifier, spec)
    evidence = {
        **evidence,
        **{key: spec[key] for key in ("dataset_sha256", "base_model_sha256")},
        "model_path": str(folder / "merged"),
        "adapter_path": str(folder / "adapter"),
    }
    artifact = finalize(folder, binding, evidence)
    result = {
        "training_input": {"binding": binding.model_dump(mode="json")},
        "training": artifact["training"],
        "artifact": {
            "sha256": artifact["sha256"],
            "model_sha256": artifact["model"]["sha256"],
            "kind": artifact["kind"],
            "state": "requires_evaluation",
        },
        "evaluation": {
            "gate_passed": True,
            "passed": 4,
            "total": 4,
            "errors": 0,
            "score": 1.0,
            "min_score": 0.9,
            "metric": "exact_match",
        },
    }
    with runs.store.connection() as db:
        db.execute("BEGIN IMMEDIATE")
        for phase in ("staging", "training", "verifying", "candidate", "evaluating"):
            run = runs.journal.save(
                db, runs.journal.get(identifier, db), phase=phase, result=result
            )
        if serving:
            aws = (
                AwsIam(
                    region="us-east-1",
                    account_id="123456789012",
                    service="sagemaker",
                    deployment=SageMakerDeployment(
                        endpoint_name="synthetic-endpoint",
                        endpoint_config_name="synthetic-config",
                        model_name="synthetic-model",
                    ),
                )
                if iam
                else None
            )
            endpoint = InferenceEndpoint(
                name=f"managed-{identifier}",
                provider="custom",
                model="synthetic-model",
                base_url=aws.runtime_url() if aws else "http://127.0.0.1:9999/v1",
                model_revision=artifact["model"]["sha256"],
                api_key_env=None if aws else "INVENTORY_TEST_KEY",
                aws=aws,
                data_policy_ref="Synthetic fixture only",
                budget=runs.profile.inference_budget,
            )
            runs.inference._register(db, endpoint)
            db.execute("INSERT INTO managed_endpoints VALUES(?,?)", (endpoint.name, identifier))
            runs.journal.save(
                db,
                run,
                phase="serving",
                result={
                    "endpoint": {"model": endpoint.name, "path": "/v1/chat/completions"},
                    "lease_expires_at": int(time.time()) + 3600,
                },
            )
        else:
            run = runs.journal.save(db, run, phase="stopping")
            runs.journal.save(db, run, phase="stopped", result={"cleanup_complete": True})
    return identifier, artifact, folder


def test_saved_weights_and_inventory_work_without_active_compute(managed, output):
    runs, _ = managed
    identifier, artifact, folder = saved_model(managed, output)
    runs.profile = runs.files = None
    item = ModelInventory(runs).get(identifier)
    assert item["access"]["allowed"] and item["serving"]["available"] is False
    count = runs.journal.get(identifier)["source"]["counts"]["test"]
    assert item["held_out_cases"] == count
    assert ModelInventory(runs).list()["items"][0]["held_out_cases"] == count
    assert item["artifact_sha256"] == artifact["sha256"]
    assert not item["files_verified_now"]
    assert str(folder) not in json.dumps(item) and "price_ref" not in json.dumps(item)
    assert runs.export(identifier) == (artifact, folder)
    assert runs.profile is None and runs.files is None
    assert not runs.inference.requests()


def test_operator_cli_lists_and_inspects_saved_models(managed, output, monkeypatch):
    from typer.testing import CliRunner

    from faraday_compute.cli import app

    runs, _ = managed
    identifier, _, _ = saved_model(managed, output)
    monkeypatch.setenv("FARADAY_DATA_DIR", str(runs.settings.data_dir))
    monkeypatch.setenv("FARADAY_TENANT", runs.settings.tenant)
    monkeypatch.delenv("FARADAY_MANAGED_PROFILE", raising=False)
    runner = CliRunner()
    listing = runner.invoke(
        app, ["managed", "models", "--query", "owned", "--method", "sft", "--evaluation", "passed"]
    )
    assert listing.exit_code == 0, listing.output
    assert json.loads(listing.output)["items"][0]["id"] == identifier
    detail = runner.invoke(app, ["managed", "model", identifier])
    assert detail.exit_code == 0, detail.output
    assert not json.loads(detail.output)["serving"]["available"]
    assert runner.invoke(app, ["managed", "models", "--limit", "0"]).exit_code != 0


def test_saved_profile_is_checked_raw_before_new_schema_defaults(managed, output):
    runs, _ = managed
    identifier, artifact, _ = saved_model(managed, output)
    with runs.store.connection() as db:
        row = db.execute("SELECT * FROM managed_profiles").fetchone()
        profile = json.loads(row["body"])
        for key in ("training_pool", "inference_pool", "worker_arch"):
            profile["compute"].pop(key)
        digest = sha(encode(profile))
        db.execute("UPDATE managed_profiles SET digest=?, body=?", (digest, json.dumps(profile)))
        body = json.loads(
            db.execute("SELECT body FROM managed_runs WHERE id=?", (identifier,)).fetchone()[0]
        )
        body.pop("digest")
        body["profile_digest"] = digest
        body["digest"] = sha(encode(body))
        db.execute("UPDATE managed_runs SET body=? WHERE id=?", (json.dumps(body), identifier))
    runs.profile = runs.files = None
    assert runs.artifact(identifier) == artifact


def test_changed_profile_or_source_never_grants_saved_model_downloads(managed, output, monkeypatch):
    runs, _ = managed
    identifier, _, _ = saved_model(managed, output)
    runs.profile = runs.files = None

    def withdrawn(*args, **kwargs):
        raise SourceBlocked("Consent was withdrawn")

    monkeypatch.setattr(runs.drafts.eligibility, "require", withdrawn)
    blocked = ModelInventory(runs).get(identifier)
    assert not blocked["access"]["allowed"] and "held_out_cases" not in blocked
    with pytest.raises(SourceBlocked):
        runs.artifact(identifier)
    monkeypatch.undo()
    with runs.store.connection() as db:
        db.execute("UPDATE managed_profiles SET body='{}'")
    with pytest.raises(Conflict, match="integrity"):
        runs.artifact(identifier)
    assert not ModelInventory(runs).get(identifier)["access"]["allowed"]


def test_payload_hashes_still_checked_at_download_and_not_on_every_inventory_read(managed, output):
    runs, _ = managed
    identifier, _, _ = saved_model(managed, output)
    source = runs.journal.get(identifier)["source"]
    file = runs.drafts.artifacts._folder(source["kind"], source["id"]) / source["file"]
    file.write_text("changed source payload")
    assert ModelInventory(runs).get(identifier)["files_verified_now"] is False
    with pytest.raises(ValueError, match="file integrity"):
        runs.artifact(identifier)


def test_withdrawal_interrupts_remaining_weight_bytes(managed, output, monkeypatch):
    runs, _ = managed
    (output[0] / "merged/model.safetensors").write_bytes(b"x" * (2 * 1024 * 1024))
    identifier, _, _ = saved_model(managed, output)
    runs.profile = runs.files = None
    route = next(r for r in managed_router(runs).routes if "/files/" in r.path)
    request = Request({"type": "http", "state": {"principal": {"email": "operator@example.org"}}})
    response = route.endpoint(UUID(identifier), "merged/model.safetensors", request)

    async def consume():
        assert len(await anext(response.body_iterator)) == 1024 * 1024

        def withdrawn(*args, **kwargs):
            raise SourceBlocked("Consent was withdrawn during transfer")

        monkeypatch.setattr(runs.drafts.eligibility, "require", withdrawn)
        with pytest.raises(SourceBlocked):
            await anext(response.body_iterator)

    asyncio.run(consume())


def test_inventory_find_pagination_integrity_and_older_exports(managed, output):
    runs, request = managed
    first, _, _ = saved_model(managed, output, name="first-owned")
    second, _, _ = saved_model(managed, output, name="second-owned")
    for index in range(105):
        created = runs.submit(
            request.model_copy(update={"id": uuid4(), "name": f"failed-{index}"}), "tester"
        )
        with runs.store.connection() as db:
            runs.journal.save(db, runs.journal.get(created["id"], db), phase="failed")
            # These records never ran compute. Release their synthetic holds so
            # pagination is exercised independently of admission limits.
            db.execute(
                "UPDATE managed_compute_holds SET held_micro=0,charge_micro=0 WHERE run_id=?",
                (created["id"],),
            )
    assert first not in {item["id"] for item in runs.list()["items"]}
    inventory = ModelInventory(runs)
    page = inventory.list(limit=1)
    assert [item["id"] for item in page["items"]] == [second]
    assert [item["id"] for item in inventory.list(before=page["next_cursor"])["items"]] == [first]
    assert [item["id"] for item in inventory.list(query="first-owned")["items"]] == [first]
    assert inventory.list(query="%_")["items"] == []
    with runs.store.connection() as db:
        db.execute("UPDATE managed_runs SET body='not json' WHERE id=?", (second,))
    page = inventory.list(limit=1)
    assert not page["items"] and page["errors"][0]["id"] == second and page["next_cursor"]
    assert inventory.list(before=page["next_cursor"])["items"][0]["id"] == first


@pytest.mark.parametrize(
    "change,state",
    [
        ("expiry", "expired"),
        ("stop", "not_serving"),
        ("controller", "controller_unavailable"),
        ("credential", "credentials_unavailable"),
        ("budget", "budget_unavailable"),
        ("endpoint", "paused"),
    ],
)
def test_availability_uses_current_controller_budget_identity_and_lease(
    managed, output, monkeypatch, change, state
):
    runs, _ = managed
    monkeypatch.setenv("INVENTORY_TEST_KEY", "synthetic-placeholder-never-sent")
    identifier, _, _ = saved_model(managed, output, serving=True)
    inventory = ModelInventory(runs)
    assert inventory.get(identifier)["serving"]["available"]
    if change == "credential":
        monkeypatch.delenv("INVENTORY_TEST_KEY")
    elif change == "controller":
        runs.controller.accepting = lambda: False
    else:
        with runs.store.connection() as db:
            if change == "expiry":
                runs.journal.save(
                    db, runs.journal.get(identifier, db), result={"lease_expires_at": 1}
                )
            elif change == "stop":
                runs.journal.save(db, runs.journal.get(identifier, db), stop=True)
            elif change == "budget":
                db.execute("UPDATE inference_budgets SET enabled=0")
            else:
                db.execute("UPDATE inference_endpoints SET enabled=0")
    result = inventory.get(identifier)
    assert result["serving"]["state"] == state and not result["serving"]["available"]
    if change != "stop":
        service = SavedServing(runs)
        with pytest.raises(Conflict):
            service.quote(identifier, 900, 1, prefer_warm=True)
        offer = service.quote(identifier, 900, 1, prefer_warm=True, include_blocked=True)
        assert offer["action"] == "inspect" and "quote_sha256" not in offer
        assert offer["serving"]["session_id"] == identifier
        assert offer["serving"]["state"] == state and not offer["serving"]["available"]
        assert offer["additional_compute_hold_usd"] == "0"
    assert not runs.inference.requests()


@pytest.mark.parametrize(
    "change,state",
    [("budget", "budget_unavailable"), ("endpoint", "paused"), ("expiry", "expired")],
)
def test_iam_model_needs_no_api_key_but_retains_serving_limits(
    managed, output, monkeypatch, change, state
):
    runs, _ = managed
    monkeypatch.delenv("INVENTORY_TEST_KEY", raising=False)
    identifier, _, _ = saved_model(managed, output, serving=True, iam=True)
    inventory = ModelInventory(runs)
    item = inventory.get(identifier)
    assert item["serving"]["available"]
    assert runs.inference.endpoint(item["serving"]["model"])["credential_configured"] is None
    with runs.store.connection() as db:
        if change == "expiry":
            runs.journal.save(db, runs.journal.get(identifier, db), result={"lease_expires_at": 1})
        elif change == "budget":
            db.execute("UPDATE inference_budgets SET enabled=0")
        else:
            db.execute("UPDATE inference_endpoints SET enabled=0")
    result = inventory.get(identifier)
    assert result["serving"]["state"] == state and not result["serving"]["available"]
    assert not runs.inference.requests()


def test_api_inventory_and_files_are_authenticated_with_no_profile(settings, managed, output):
    runs, _ = managed
    identifier, artifact, _ = saved_model(managed, output)
    # A separate application instance with no profile reads the same durable store.
    app = create_app(settings)
    with TestClient(app) as client:
        assert client.get("/v1/trained-models").status_code == 401
        client.headers["Authorization"] = "Bearer " + settings.token
        assert client.get("/v1/trained-models?limit=0").status_code == 422
        response = client.get("/v1/trained-models")
        assert response.status_code == 200, response.text
        assert response.json()["items"][0]["id"] == identifier
        assert client.get(f"/v1/trained-models/{identifier}").status_code == 200
        response = client.get(f"/v1/managed-runs/{identifier}/files/merged/model.safetensors")
        assert response.status_code == 200, response.text
        assert sha(response.content) == artifact["model"]["files"]["model.safetensors"]["sha256"]
        assert (
            client.get(f"/v1/managed-runs/{identifier}/files/../training-report.json").status_code
            == 404
        )


def test_foreign_tenant_and_corrupt_model_record_are_not_exposed(managed, output):
    runs, _ = managed
    identifier, _, _ = saved_model(managed, output)
    with runs.store.connection() as db:
        original = db.execute("SELECT body FROM managed_runs WHERE id=?", (identifier,)).fetchone()[
            0
        ]
        body = json.loads(original)
        body["request"]["name"] = "tampered-name"
        db.execute("UPDATE managed_runs SET body=? WHERE id=?", (json.dumps(body), identifier))
    result = ModelInventory(runs).list()
    assert not result["items"] and result["errors"]
    filtered = ModelInventory(runs).list(filters=ModelFilters(method="sft"))
    assert not filtered["items"] and filtered["errors"]
    with runs.store.connection() as db:
        db.execute(
            "UPDATE managed_runs SET body=?, tenant='other' WHERE id=?", (original, identifier)
        )
    assert ModelInventory(runs).list()["items"] == []
    assert ModelInventory(runs).list(filters=ModelFilters(method="sft"))["items"] == []
    with pytest.raises(KeyError):
        ModelInventory(runs).get(identifier)


def test_checkpoint_filters_search_source_and_digests_before_paging(managed, output):
    runs, _ = managed
    first, _, _ = saved_model(managed, output, name="first-owned")
    second, _, _ = saved_model(managed, output, name="second-owned")
    inventory = ModelInventory(runs)
    older = inventory.get(first)
    passed = ModelFilters(
        base_model=older["base_model"], method="sft", kind="causal-lm", evaluation="passed"
    )
    page = inventory.list(filters=passed, limit=1)
    assert page["items"][0]["id"] == second
    assert inventory.list(filters=passed, before=page["next_cursor"])["items"][0]["id"] == first
    for key in ["artifact_sha256", "model_sha256"]:
        assert first in {item["id"] for item in inventory.list(query=older[key].upper())["items"]}
    assert inventory.list(query=older["artifact_sha256"], filters=passed)["items"][0]["id"] == first
    assert inventory.list(query=older["source"]["id"], filters=passed)["items"]
    assert inventory.list(query=older["source"]["name"].upper(), filters=passed)["items"]
    for key, value in (
        ("base_model", "other"),
        ("method", "dpo"),
        ("kind", "reward-model"),
        ("evaluation", "failed"),
    ):
        assert not inventory.list(filters=ModelFilters(**{key: value}))["items"]
    for gate, expected in [
        (False, "failed"),
        (None, "unscored"),
        (1, "unscored"),
        ("false", "unscored"),
    ]:
        with runs.store.connection() as db:
            current = runs.journal.get(second, db)
            runs.journal.save(
                db, current, result={"evaluation": None if gate is None else {"gate_passed": gate}}
            )
        matches = inventory.list(filters=ModelFilters(evaluation=expected))["items"]
        assert [item["id"] for item in matches] == [second]
        assert (matches[0]["evaluation"] or {}).get("gate_passed") is (
            False if expected == "failed" else None
        )
        older_page = inventory.list(filters=passed, limit=1)
        assert [m["id"] for m in older_page["items"]] == [first]
        assert older_page["next_cursor"] is None
    assert not runs.inference.requests()


def test_checkpoint_filters_api_and_mcp_match_without_starting_compute(settings, managed, output):
    from test_workspace_mcp import operator, stdio, tool

    runs, _ = managed
    identifier, artifact, _ = saved_model(managed, output)
    filters = {
        "kind": "causal-lm",
        "method": "sft",
        "evaluation": "passed",
        "base_model": ModelInventory(runs).get(identifier)["base_model"],
    }
    params = {"query": artifact["sha256"][:16], **filters}
    with operator(settings) as api:
        for key, bad in (
            ("kind", "sampler"),
            ("method", "unknown"),
            ("evaluation", "yes"),
            ("base_model", "x" * 64),
            ("base_model", "   "),
            ("base_model", "bad/name"),
            ("query", "x" * 121),
            ("before", 2**63),
        ):
            assert api.get("/v1/trained-models", params={key: bad}).status_code == 422
        row = api.get("/v1/trained-models", params=params).json()
        assert row["filters"] == filters and row["items"][0]["id"] == identifier

        async def check():
            async with stdio(api, settings) as client:
                result = await tool(client, "list_models", **params)
                assert result["filters"] == filters and result["query"] == params["query"]
                assert [r["id"] for r in result["items"]] == [identifier]
                assert not (await tool(client, "list_models", method="grpo_env"))["items"]

        asyncio.run(check())
    assert not runs.inference.requests()


def test_mcp_rejects_old_operator_ignoring_checkpoint_filters():
    from types import SimpleNamespace
    from unittest.mock import AsyncMock

    from faraday_compute.mcp.operator import Problem
    from faraday_compute.mcp.serving import Inventory, list_models

    op = SimpleNamespace(request=AsyncMock(return_value={"items": [], "errors": []}))
    with pytest.raises(Problem, match="did not confirm"):
        asyncio.run(list_models(op, Inventory(evaluation="passed")))
