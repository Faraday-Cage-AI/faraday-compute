"""Saved customer GPU sessions. Only synthetic files and an in-memory Kubernetes driver."""

import asyncio
import json
from dataclasses import replace
from decimal import Decimal
from io import BytesIO
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient
from kubernetes_validate import validate
from test_customer_compute import storage_probe
from test_managed_kube import setup
from test_managed_runs import create_budget, request_for
from test_workspace_mcp import operator, refused, stdio, tool

from faraday_compute.api import create_app
from faraday_compute.compute_policy import cloud_only
from faraday_compute.customer_compute import CustomerCloud
from faraday_compute.inference_economics import inference_economics
from faraday_compute.kubernetes import ClusterError, Kubernetes
from faraday_compute.managed_kube import ROLE, RUN
from faraday_compute.managed_models import ManagedRunCreate
from faraday_compute.managed_runs import compute_estimates
from faraday_compute.managed_serving import SavedServing, recorded_startup_ms
from faraday_compute.managed_weights import approved_export
from faraday_compute.source_data import encode
from faraday_compute.source_demo import run_data_demo
from faraday_compute.store import Conflict, now
from faraday_compute.training_artifact import binding_for, finalize


@pytest.fixture
def cluster(settings, tmp_path, monkeypatch):
    backend, driver, _ = setup(settings)
    profile = backend.profile
    profile.customer_cloud = CustomerCloud(
        workspace="home", provider="kubernetes", namespace_uid=str(uuid4()), claim_uid=str(uuid4())
    )
    profile.compute.per_run_overhead_usd = Decimal("0.10")
    path = tmp_path / "profile.json"
    path.write_bytes(encode(profile.model_dump(mode="json")))
    create_budget(settings).close()
    app = create_app(replace(backend.settings, managed_profile=path))
    api = TestClient(app, headers={"Authorization": "Bearer " + settings.token})
    runs = app.state.managed_runs
    ctl = runs.controller
    ctl.accepting = lambda: True
    ids = storage_probe(monkeypatch, runs.profile)
    # Keep the real manifests, reconciliation, receipts, and database. No network.
    original = driver.run

    def fake_api(*args, stdin=None):
        if args[:2] in (("get", "namespace"), ("get", "pvc")):
            return Kubernetes(runs.settings).run(*args)
        result = original(*args, stdin=stdin)
        if args[0] == "create" and ("Job", result) in driver.objects:
            driver.objects[("Job", result)]["metadata"]["creationTimestamp"] = now()
        if args[0] == "delete":
            uid = json.loads(stdin)["preconditions"]["uid"]
            key = next(k for k, v in driver.objects.items() if v["metadata"]["uid"] == uid)
            del driver.objects[key]
        return result

    driver.run = fake_api
    ctl.backend.driver = driver
    source_id = run_data_demo(tmp_path / "fixture", runs.files.sources, settings.tenant)["dataset"][
        "id"
    ]
    request = request_for(source_id, training_timeout_seconds=600, serving_seconds=600)
    # Seed a previously completed run and a real, verified synthetic export so
    # storage checks can also run on hosts whose policy disables dispatch.
    model = runs.profile.models[0]
    key = request.id.hex
    source = runs.source(request)
    with runs.store.connection() as db:
        db.execute("BEGIN IMMEDIATE")
        runs.journal.insert(
            db, request, runs.profile, source, model, "operator", workflow={"stages": {}}
        )
    binding = binding_for(
        key,
        dict(
            tenant=settings.tenant,
            method="sft",
            dataset_sha256=source["sha256"],
            base_model_sha256=model.sha256,
            max_steps=request.recipe.max_steps,
        ),
    )
    root = runs.files.folder(key) / "output"
    merged, adapter = root / "merged", root / "adapter"
    merged.mkdir(parents=True)
    adapter.mkdir()
    for name in ("config.json", "tokenizer.json", "tokenizer_config.json", "model.safetensors"):
        (merged / name).write_text("synthetic weights")
    (adapter / "adapter_config.json").write_text("{}")
    (adapter / "adapter_model.safetensors").write_text("synthetic adapter")
    finalize(
        root,
        binding,
        dict(
            method="sft",
            dataset_sha256=source["sha256"],
            base_model_sha256=model.sha256,
            rows=30,
            steps=1,
            training_loss=0.1,
            status="completed_pending_evaluation",
            exported=True,
        ),
    )
    manifest = json.loads((root / "training-artifact.json").read_text())
    receipt = dict(
        kind="causal-lm",
        sha256=manifest["sha256"],
        model_sha256=manifest["model"]["sha256"],
        state="requires_evaluation",
    )
    ctl.save(key, phase="staging")
    ctl.save(
        key,
        phase="training",
        result={"training_input": {"binding": binding.model_dump(mode="json")}},
    )
    ctl.save(key, phase="verifying")
    ctl.save(key, phase="candidate", result={"artifact": receipt})
    ctl.save(key, phase="evaluating")
    _, test = runs.files.held_out(runs.journal.get(key))
    ctl.save(
        key,
        phase="stopping",
        result={
            "evaluation": {"gate_passed": True, "dataset_sha256": test, "total": 2, "passed": 2}
        },
    )
    parent = ctl.save(key, phase="stopped", result={"cleanup_complete": True})
    yield runs, parent, api, ids
    runs.inference.close()


def test_saved_volume_and_output_are_pinned(cluster):
    runs, parent, _, ids = cluster
    files = runs.files
    identifier = uuid4().hex
    binding = parent["result"]["training_input"]["binding"]
    artifact = parent["result"]["artifact"]
    session = {
        **parent,
        "id": identifier,
        "serving_from": {"run_id": parent["id"], "artifact_sha256": artifact["sha256"]},
        "result": {"artifact": artifact},
    }
    verified = files.stage_checkpoint(session, parent)
    assert verified == binding
    assert {p.name for p in files.folder(identifier).iterdir()} == {"claims"}
    session["result"]["checkpoint_binding"] = verified
    build = runs.controller.backend.resources
    docs = build(session, "candidate", {"binding.json": binding}, 60, token="t" * 48)
    for doc in docs:
        assert validate(doc, "1.31.0", strict=True)
    mounts = docs[-1]["spec"]["template"]["spec"]["containers"][0]["volumeMounts"]
    shared = {m["mountPath"]: m for m in mounts if m["name"] == "artifacts"}
    assert set(shared) == {"/claims", "/output"}
    assert (
        shared["/output"]["readOnly"]
        and shared["/output"]["subPath"] == f"runs/{parent['id']}/output"
    )
    assert shared["/claims"]["subPath"] == f"runs/{identifier}/claims"
    with pytest.raises(ClusterError):
        build(session, "training", {}, 60)
    session["serving_from"]["run_id"] = uuid4().hex
    with pytest.raises(ClusterError):
        build(session, "candidate", {"binding.json": binding}, 60, token="t" * 48)
    session["serving_from"]["run_id"] = parent["id"]
    (files.folder(parent["id"]) / "output/merged/model.safetensors").write_text("changed")
    with pytest.raises(ValueError, match="changed"):
        files.stage_checkpoint(session, parent)
    ids["pvc"] = str(uuid4())
    with pytest.raises(Conflict, match="cluster verification failed"):
        files.stage_checkpoint(session, parent)


def test_same_suffix_cannot_retarget_saved_weights(cluster):
    runs, parent, _, _ = cluster
    with runs.store.connection() as db:
        db.execute("BEGIN")
        approved_export(runs, parent, db)
        cloud = runs.profile.customer_cloud
        previous = cloud.summary()
        cloud.namespace_uid = str(uuid4())[:-4] + cloud.namespace_uid[-4:]
        assert previous == cloud.summary()
        with pytest.raises(Conflict, match="cannot serve"):
            approved_export(runs, parent, db)
    assert not runs.controller.backend.driver.creates


def test_inference_allowance_covers_requested_cluster_traffic(cluster):
    runs, parent, _, _ = cluster
    request = ManagedRunCreate.model_validate(dict(parent["request"], serving_requests=1001))
    with runs.store.connection() as db:
        db.execute("BEGIN")
        budget = runs.inference.budgets.summary(db, runs.profile.inference_budget)
        issue = next(runs._request_blocks(db, request, budget))
        assert issue.detail["reason"] == "requests"
        assert Decimal(issue.detail["required_usd"]) == Decimal("10.01")


def test_operator_quotes_a_cluster_checkpoint_without_reserving(cluster, monkeypatch):
    runs, parent, api, _ = cluster

    async def inspect(remote):
        async with stdio(remote, runs.settings, max_hold="1") as client:
            options = dict(run_id=parent["id"], serving_seconds=900)
            if cloud_only():
                await refused(client, "quote_serving", **options)
                return
            catalog = await tool(client, "training_catalog")
            assert catalog["compute"]["serve_saved"]
            assert catalog["evaluation_only"] == {"checkpoint": True, "base": False}
            assert catalog["minimum_text_compute_usd"] == "0.166668"
            quote = await tool(client, "quote_serving", **options, serving_requests=3)
            assert quote["action"] == "start"
            assert quote["total_hold_usd"] == "0.630000"
            assert quote["customer_compute"] == runs.profile.customer_cloud.summary()
            check = await tool(client, "quote_recheck", **options, target="checkpoint")
            assert check["total_hold_usd"] == "0.600000" and check["serving_requests"] == 0
            assert quote["session_pricing"] == check["session_pricing"]
            assert quote["session_pricing"]["options"] == [
                {
                    "hourly_usd": str(runs.profile.compute.full_hourly_usd),
                    "full_session_usd": "0.600000",
                }
            ]
            await refused(client, "quote_recheck", **options, target="base")
        async with stdio(remote, runs.settings, max_hold="0.35") as limited:
            blocked = await tool(limited, "quote_recheck", **options, target="checkpoint")
            assert blocked["inspect_only"] and "approval_digest" not in blocked
            assert blocked["evaluation_budget"]["serving_seconds"] == 450
            assert blocked["evaluation_budget"]["max_serving_usd"] == "0.350000"
            assert blocked["customer_compute"] == runs.profile.customer_cloud.summary()

            # Cluster runs have Job timestamps instead of an AWS endpoint timer.
            original = runs.journal.get

            def measured(*args, **kwargs):
                row = original(*args, **kwargs)
                row["result"]["serving_usage"] = {
                    "basis": "kubernetes_job",
                    "hourly_usd": "2",
                    "created_at": "2026-12-01T01:00:00Z",
                    "ready_at": "2026-12-01T01:06:40Z",
                }
                row["result"]["evaluation"]["evaluation_elapsed_ms"] = 90000
                row["updated_at"] = "2026-12-01T01:08:10Z"
                return row

            monkeypatch.setattr(runs.journal, "get", measured)
            slower = await tool(limited, "quote_recheck", **options, target="checkpoint")
            assert slower["evaluation_budget"]["minimum_seconds"] == 490
            assert "serving_seconds" not in slower["evaluation_budget"]
            assert "approval_digest" not in slower

    with operator(runs.settings, active_app=api.app) as remote:
        asyncio.run(inspect(remote))
    assert len(runs.list()["items"]) == 1 and not runs.controller.backend.driver.creates


def test_customer_restart_and_recheck(cluster, monkeypatch):
    runs, parent, api, ids = cluster
    ctl = runs.controller
    driver = ctl.backend.driver
    root = "/v1/managed-runs/"
    url = root + parent["id"]
    start = url + "/serve"
    check = url + "/recheck"
    if cloud_only():
        assert api.get(start).status_code == 409 and not runs.catalog()["available"]
        assert not driver.creates
        return
    catalog = runs.catalog()
    assert catalog["compute"]["serve_saved"] and catalog["save_after_evaluation"]
    assert catalog["evaluation_only"] == {"checkpoint": True, "base": False}
    assert api.get(start + "?l4_only=true").status_code == 409
    assert api.get(start + "?ready_at=2147483647").status_code == 409
    assert api.get(check + "?target=base").status_code == 409
    assert not driver.creates
    monkeypatch.setattr(ctl, "candidate_ready", lambda run: True)

    # Exercise the real HTTP evaluation and its timer. Only the model is a fixture.
    path, digest = runs.files.held_out(parent)
    assert digest == parent["result"]["evaluation"]["dataset_sha256"]
    answers = {
        case["input"]: case["expected"] for case in map(json.loads, path.read_text().splitlines())
    }

    def respond(self, request, timeout):
        body = json.loads(request.data)
        expected = answers[body["messages"][0]["content"]]
        return BytesIO(
            encode(
                {
                    "choices": [
                        {
                            "finish_reason": "stop",
                            "message": {"role": "assistant", "content": expected},
                        }
                    ]
                }
            )
        )

    monkeypatch.setattr("urllib.request.OpenerDirector.open", respond)
    for route, options in [(start, {"serving_requests": 3}), (check, {"target": "checkpoint"})]:
        options.update(serving_seconds=900)
        q = api.get(route, params=options)
        assert q.status_code == 200, q.text
        quote = q.json()
        assert (
            quote["execution"] == "kubernetes"
            and quote["customer_compute"] == catalog["customer_compute"]
        )
        assert quote["profile_sha256"] == catalog["compute"]["profile_sha256"]
        assert Decimal(quote["max_serving_usd"]) == Decimal("0.60")
        identifier = uuid4().hex
        body = dict(
            options,
            id=identifier,
            quote_sha256=quote["quote_sha256"],
            max_serving_usd=quote["max_serving_usd"],
        )
        assert api.post(route, json={**body, "max_serving_usd": "0.01"}).status_code == 409
        admission = api.post(route, json=body)
        assert admission.status_code == 202, admission.text
        assert api.post(route, json=body).json()["id"] == identifier
        assert api.get(start).status_code == 409
        assert [h["stage"] for h in runs.journal.get(identifier)["compute"]] == ["serving"]
        for _ in range(3):
            ctl.tick(identifier)
        run = runs.journal.get(identifier)
        assert run["phase"] == "evaluating", run["result"].get("reason")
        assert run["result"]["serving_usage"]["basis"] == "kubernetes_job"
        assert "seconds" not in runs.get(identifier)["compute_estimates"]["serving"]
        listing = api.get(
            "/v1/managed-runs/budget-sessions", params={"budget": runs.profile.inference_budget}
        )
        assert listing.status_code == 200
        if route == start:
            [session] = listing.json()["items"]
            assert session["rate_basis"] == "cluster" and session["run_id"] == identifier
            assert session["customer_compute"] == runs.profile.customer_cloud.summary()
        else:
            assert listing.json()["items"] == []
        assert sum(k[0] == "Job" for k in driver.objects) == 1
        assert all(k[1].startswith(f"fc-{identifier}-candidate") for k in driver.objects)
        ctl.tick(identifier)
        if route == start:
            assert runs.get(identifier)["phase"] == "serving"
            warm = SavedServing(runs).quote(parent["id"], 900, 3, prefer_warm=True)
            assert warm["action"] == "reuse" and warm["additional_compute_hold_usd"] == "0"
            assert warm["serving"]["session_id"] == identifier
            assert warm["serving"]["hourly_usd"] == session["hourly_usd"]
            runs.stop(identifier, "operator")
        else:
            assert runs.get(identifier)["phase"] == "stopping"
            assert "endpoint" not in runs.journal.get(identifier)["result"]
        for _ in range(10):
            ctl.tick(identifier)
        assert runs.get(identifier)["phase"] == "stopped"
        stopped = runs.get(identifier)
        assert stopped["compute_estimates"]["serving"]["seconds"] > 0
        assert stopped["progress"]["evaluation"]["evaluation_elapsed_ms"] > 0
        graded = inference_economics(None, stopped, evaluation_only=True)["graded"]
        assert (
            Decimal(graded["usd_per_1000_passed_with_startup"])
            >= Decimal(graded["usd_per_1000_passed"])
            > 0
        )
        assert not driver.objects
    stale = api.get(start).json()
    next_id = uuid4().hex
    assert (
        api.post(
            start,
            json=dict(
                id=next_id,
                serving_seconds=900,
                serving_requests=1,
                quote_sha256=stale["quote_sha256"],
                max_serving_usd=stale["max_serving_usd"],
            ),
        ).status_code
        == 202
    )
    ids["namespace"] = str(uuid4())
    ctl.tick(next_id)
    ctl.tick(next_id)
    assert runs.get(next_id)["phase"] == "stopping" and not driver.objects


def test_customer_cost_follows_verified_job_lifetime_and_cleanup(cluster):
    runs, parent, *_ = cluster
    backend = runs.controller.backend
    key = parent["id"]
    result = {}
    run = {"result": result, "customer_compute": {"provider": "kubernetes"}}
    for role in ("training", "candidate"):
        receipt = {"name": role, "uid": uuid4().hex, "kind": "Job"}
        job = {
            "metadata": {
                **receipt,
                "creationTimestamp": "2026-12-01T01:00:00Z",
                "labels": {RUN: key, ROLE: role},
            },
            "status": {"active": 1},
        }
        if role == "training":
            job["status"] = {
                "conditions": [{"type": "Complete", "status": "True"}],
                "completionTime": "2026-12-01T01:05:00Z",
            }
        backend.driver.objects[("Job", role)] = job
        with pytest.raises(ClusterError, match="identity"):
            backend.observe(key, role, {**receipt, "uid": "wrong"})
        observed = backend.observe(key, role, receipt)
        stage = "training_usage" if role == "training" else "serving_usage"
        result[stage] = observed[stage]
    result["serving_usage"]["ready_at"] = "2026-12-01T01:00:05Z"
    live = compute_estimates(run)
    assert live["training"]["seconds"] == 300
    assert live["serving"]["startup_ms"] == 5000 and "seconds" not in live["serving"]
    run["updated_at"] = "2026-12-01T01:06:00Z"
    result["cleanup_complete"] = True
    final = compute_estimates(run)["serving"]
    assert final["seconds"] == 360
    assert recorded_startup_ms(run) == 5000
    assert Decimal(final["estimated_usd"]) == runs.profile.compute.full_hourly_usd / 10
    assert "uid" not in json.dumps(final)
    run["updated_at"] = "2026-12-01T01:00:03Z"
    assert "estimated_usd" not in compute_estimates(run)["serving"]
    assert recorded_startup_ms(run) is None
    run["customer_compute"]["provider"] = "aws"
    assert compute_estimates(run) == {}
