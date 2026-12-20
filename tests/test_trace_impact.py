"""Trace inventory against a real Postgres journal, synthetic sources and a fake AWS backend."""

import json
from dataclasses import replace
from uuid import uuid4

import pytest
from db_faults import add_fault
from test_managed_sagemaker import aws_managed as aws_managed
from test_managed_sagemaker import evaluating
from test_source_api import client_for
from test_source_eligibility import environment as environment
from test_trace_environments import inbox as inbox
from test_traces import selection, withdraw

from faraday_compute import harbor_bridge
from faraday_compute.inference_budget import InferenceBudget
from faraday_compute.managed_models import ManagedRunCreate, ManagedRunOptions
from faraday_compute.source_impact import trace_impact
from faraday_compute.store import Conflict, record_download


def test_export_use_survives_withdrawal_without_exposing_content(settings, environment, inbox):
    env, manifest, _, _ = environment
    service, _, records, _ = inbox
    trace = records[0]
    export = manifest["trace_source"]["export_id"]
    base = f"/v1/traces/{trace['id']}/impact"
    download = f"/v1/traces/exports/{export}"
    independent = service.export(selection(records[1]))["id"]
    with client_for(settings) as client:
        # Building an environment registers a snapshot. No ZIP was requested.
        initial = client.get(base).raise_for_status().json()
        assert initial["download_authorizations"] == []
        assert initial["exports"][0]["created_by"] == "local-operator"
        assert initial["decisions"][-1]["actor"] == "reviewer@example.test"
        assert initial["expires_at"] == trace["expires_at"]
        other = f"/v1/traces/exports/{independent}"
        client.get(other).raise_for_status()
        response = client.get(download).raise_for_status()
        assert (
            response.content.startswith(b"PK") and "no-store" in response.headers["cache-control"]
        )
        with service.store.connection() as db:
            record_download(db, "foreign", "trace_exports", export, "private-file", "private-actor")
            # Newer receipts unrelated to our trace must not crowd it out of the report.
            for _ in range(207):
                db.execute(
                    "INSERT INTO trace_exports VALUES (?,?,?,?,?)",
                    (
                        str(uuid4()),
                        "unrelated",
                        trace["created_at"],
                        "unknown",
                        json.dumps([records[1]["id"]]),
                    ),
                )
        service.revoke(trace["id"], withdraw(trace), "first-reviewer")
        service.revoke(trace["id"], withdraw(trace), "second-reviewer")
        assert client.get(download).status_code == 409
        client.get(other).raise_for_status()
        result = client.get(base).raise_for_status()
        impact = result.json()
        assert not impact["source_usable"] and not impact["truncated"] and not impact["errors"]
        assert impact["export_ids"] == [export]
        assert impact["decisions"][-1]["actor"] == "first-reviewer"
        assert [e["action"] for e in impact["decisions"]] == ["captured", "approve", "revoked"]
        (receipt,) = impact["download_authorizations"]
        assert receipt["actor"] == "operator-token" and receipt["kind"] == "trace_exports"
        assert receipt["id"] == export and receipt["filename"] == f"traces-{export}.zip"
        assert "private-" not in result.text and "unreviewed-original-canary" not in result.text
        assert independent not in result.text and trace["digest"] not in result.text
        assert not trace_impact(env.eligibility, trace["id"], limit=1)["truncated"]


def test_zip_never_released_without_audit(settings, environment, inbox):
    export = environment[1]["trace_source"]["export_id"]
    with inbox[0].store.connection() as db:
        add_fault(db, "fail", "download_authorizations", "private audit detail")
    with client_for(settings) as client:
        r = client.get(f"/v1/traces/exports/{export}")
        assert r.status_code == 503 and "private" not in r.text and not r.content.startswith(b"PK")


def test_workflow_checkpoint_tracks_trace_and_blocks_reuse(
    settings, environment, inbox, aws_managed, monkeypatch
):
    env, manifest, _, _ = environment
    runs, backend, cloud, template = aws_managed
    runs.settings = replace(runs.settings, workflow_engine="harbor")
    runs.inference.budgets.create(
        InferenceBudget(
            name="trace-test",
            project="synthetic",
            max_usd="10",
            reserve_per_request_usd="0.01",
            approval_ref="Synthetic qualification",
            max_concurrency=4,
        ),
    )
    runs.profile.project = "synthetic"
    runs.profile.inference_budget = "trace-test"
    runs.profile.models[0].methods.append("sft_env")
    monkeypatch.setattr(harbor_bridge, "runtime_available", lambda: True)
    aws = runs.profile.compute.aws
    aws.harbor_workflows = True
    aws.enable_thinking = False
    aws.synthetic_only = True
    options = ManagedRunOptions(
        name="workflow",
        dataset=manifest["id"],
        model=template.model,
        method="sft_env",
        batch_size=4,
        gradient_accumulation_steps=1,
        max_steps=32,
    )
    request = ManagedRunCreate.model_validate(runs.prepare(options)["request"])
    run, endpoint_key = evaluating((runs, backend, cloud, request), monkeypatch)
    trace = inbox[2][0]
    path = f"/v1/traces/{trace['id']}/impact"
    with client_for(settings) as c:
        c.app.state.managed_runs = runs
        model = f"/v1/managed-runs/{run['id']}/files/merged/config.json"
        training = f"/v1/data/artifacts/environments/{manifest['id']}/files/train.grpo.jsonl"
        c.get(training).raise_for_status()
        c.get(model).raise_for_status()
        report = c.get(path).raise_for_status().json()
        (item,) = report["managed_runs"]
        assert item["id"] == run["id"] and item["requires_review"]
        assert item["submitted_by"] == "test" and item["source_id"] == manifest["id"]
        assert (
            item["checkpoint_sha256"] == runs.journal.get(run["id"])["result"]["artifact"]["sha256"]
        )
        assert {a["filename"] for a in report["download_authorizations"]} == {
            "train.grpo.jsonl",
            "merged/config.json",
        }
        inbox[0].revoke(trace["id"], withdraw(trace))
        assert c.get(training).status_code == 409
        assert c.get(model).status_code == 409
        with pytest.raises(Conflict):
            runs.prepare(options)
        after = c.get(path).raise_for_status().json()
        assert after["managed_runs"] == report["managed_runs"] and not after["source_usable"]
        assert after["download_authorizations"] == report["download_authorizations"]
        assert not after["errors"]
        assert not trace_impact(env.eligibility, trace["id"])["source_usable"]
        with pytest.raises(Conflict):
            runs.controller.check(run["id"])
        runs.controller.tick(run["id"])
        assert runs.journal.get(run["id"])["phase"] == "stopping"
        stopped = c.get(path).raise_for_status().json()
        assert stopped["managed_runs"][0]["phase"] == "stopping"
        runs.controller.tick(run["id"])
        assert any(name == "delete_endpoint" for name, _ in cloud.calls)
        assert c.get(path).json()["managed_runs"][0]["requires_review"]
        cloud.objects.pop(endpoint_key)
        for _ in range(5):
            runs.controller.tick(run["id"])
        final = c.get(path).raise_for_status().json()["managed_runs"][0]
        assert not final["requires_review"] and not final["endpoint_enabled"]
        assert final["checkpoint_sha256"] == item["checkpoint_sha256"]


def test_trace_checks_only_matching_runs(inbox, environment, aws_managed, monkeypatch):
    from test_traces import capture

    from faraday_compute.managed_impact import managed_uses

    traces, _, records, _ = inbox
    standalone = traces.record(capture())
    eligibility = environment[0].eligibility
    journal = aws_managed[0].journal

    def unexpected(*args):
        pytest.fail("Loaded details of an unrelated run")

    monkeypatch.setattr(journal, "get", unexpected)
    with journal.store.connection() as db:
        checked = []
        execute = db.execute
        db.execute = lambda *args: checked.append(args) or execute(*args)
        assert managed_uses(db, journal, {"environments": set()}, set()) == []
        assert not checked
        db.execute = execute
        db.execute(
            "INSERT INTO managed_runs VALUES('unrelated',?, 'fixture','fixture','stopped',1,?)",
            (journal.tenant, json.dumps({"source": {"kind": "environments", "id": "a" * 64}})),
        )
    for trace in [standalone, records[0]]:
        report = trace_impact(eligibility, trace["id"], journal=journal)
        assert not report["managed_runs"] and not report["errors"]
    with journal.store.connection() as db:
        db.execute("UPDATE managed_runs SET body='broken' WHERE id='unrelated'")
    report = trace_impact(eligibility, records[0]["id"], journal=journal)
    assert report["errors"] == ["Some managed runs could not be checked."]
