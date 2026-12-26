"""Synthetic reviewed rows, two loopback endpoints, one read-only history in Studio and MCP."""

from dataclasses import replace

import pytest
from test_inference import config
from test_inference import wire as wire
from test_managed_sagemaker import aws_managed as aws_managed
from test_reviewed_uploads import URL, upload
from test_source_api import client_for
from test_workflow_costs import reconcile

from faraday_compute import dataset_history, environment_metrics
from faraday_compute.environment_models import EnvironmentBenchmark
from faraday_compute.environment_service import EnvironmentService


@pytest.fixture
def comparison(settings, wire, aws_managed):
    service = EnvironmentService(settings)
    for model in ("small", "large"):
        service.inference.register(
            config(wire, name=model, model=model + "-weights", limits={"max_requests": 200})
        )
    with client_for(settings) as client:
        client.app.state.managed_runs = aws_managed[0]
        data = {**upload(), "evidence_kind": "synthetic"}
        dataset = client.post(URL, json=data).json()["dataset"]["id"]
        other = client.post(URL, json={**data, "name": "same-rows"}).json()["dataset"]["id"]
        saved = client.post(
            "/v1/environments/from-dataset",
            json={"dataset": dataset, "approve_retained_copy": True},
        ).json()
    wire["responder"] = lambda req: {
        "choices": [
            {
                "message": {
                    "content": "hold"
                    if int(req["messages"][0]["content"].split()[-1]) % 2
                    else "release"
                },
                "finish_reason": "stop",
            }
        ],
        "usage": wire["usage"],
    }
    try:
        yield service, saved["id"], dataset, other
    finally:
        service.inference.close()


def url(identifier):
    return f"/v1/environments/datasets/{identifier}/benchmarks"


def test_dataset_result_history(comparison, wire, settings, monkeypatch, another_database):
    service, env, dataset, other = comparison
    spec = EnvironmentBenchmark(models=["small", "large"], protocol="direct_answer", max_cases=2)
    first = service.run(env, spec)
    reconcile(service, first)
    second = service.run(env, spec.model_copy(update={"models": ["small"]}))
    third = service.run(env, spec.model_copy(update={"max_cases": 1}))
    assert len(wire["requests"]) == 8
    service.inference.set_enabled("small", False)

    def no_lookup(*args):
        pytest.fail("History must use the approved revision, never the current alias")

    monkeypatch.setattr(type(service.inference), "endpoint", no_lookup)
    with client_for(settings) as client:
        assert client.get(url(other)).json()["items"] == []
        assert client.get(url("0" * 64)).status_code == 404
        assert client.get(url(dataset) + "?limit=51").status_code == 422
        page = client.get(url(dataset) + "?limit=2").json()
        assert page["model_requests_made"] == 0 and page["next_offset"] == 2
        assert [r["id"] for r in page["items"]] == [third["id"], second["id"]]
        short, unpriced = page["items"]
        assert short["comparison_group"] != unpriced["comparison_group"]
        row = unpriced["rows"][0]
        assert row["recorded_usd"] is row["usd_per_correct"] is None
        assert row["estimated_tokens_usd"] is not None and row["held_usd"] == "0.020000"
        assert row["tokens"] == 30
    with client_for(settings) as client:
        page = client.get(url(dataset) + "?offset=2").json()
        assert page["next_offset"] is None
        (paid,) = page["items"]
        assert paid["id"] == first["id"]
        assert paid["comparison_group"] == unpriced["comparison_group"]
        assert paid["comparison_group"] and paid["grader"]
        assert {r["model"] for r in paid["rows"]} == {"small-weights", "large-weights"}
        for row in paid["rows"]:
            assert row["revision"] == "fixture-v1" and row["passed"] == 2
            assert row["pass_rate"] == 1 and row["p95_ms"] >= row["p50_ms"] >= 0
            assert row["recorded_usd"] == "0.020000" and row["usd_per_correct"] == "0.010000"
            assert "measured_usd" not in row and "warmup_usd" not in row
        assert not any(s in str(page) for s in ("Review order", "expected", "canary", "base_url"))
    with client_for(
        replace(
            settings,
            tenant="different",
            data_dir=settings.data_dir / "workspace-two",
            database_url=another_database(),
        )
    ) as client:
        assert client.get(url(dataset)).status_code == 404
    assert len(wire["requests"]) == 8


def test_only_split_receipts_with_verified_trial_attribution(comparison, wire):
    service, env, _, _ = comparison
    spec = EnvironmentBenchmark(
        models=["small"], protocol="direct_answer", max_cases=2, repetitions=2, warmup_cases=1
    )
    wire["responder"] = lambda req: {
        "choices": [{"message": {"content": "miss"}, "finish_reason": "stop"}],
        "usage": wire["usage"],
    }
    run = service.run(env, spec)
    reconcile(service, run)
    report = service.report(run["id"])
    manifest = service.artifacts.metadata("environments", env)

    def score():
        report["comparison_metrics"] = environment_metrics.measurements(report)
        return dataset_history._summary(service, report, manifest)["rows"][0]

    row = score()
    assert row["passed"] == 0 and row["measured_usd_per_correct"] is None
    assert row["warmup_usd"] == "0.030000" and row["measured_usd"] == "0.040000"
    entry = next(e for e in report["request_evidence"] if e["phase"] == "measured")
    # A second charged attempt belongs in the numerator even if it failed.
    retry = {**entry, "id": "retry", "status": "failed"}
    report["request_evidence"].append(retry)
    report["request_ids"].append(retry["id"])
    assert score()["measured_usd"] == "0.050000"
    retry["phase"] = None
    row = score()
    assert row["recorded_usd"] == "0.080000"
    assert row["warmup_usd"] is row["measured_usd"] is None
    retry["phase"] = "measured"
    report["plan"]["approval_digest"] = None
    row = score()
    assert row["warmup_usd"] is row["measured_usd"] is None
    assert len(wire["requests"]) == 5


def test_history_partial_and_unpriced(comparison, wire, settings):
    service, env, dataset, _ = comparison
    spec = EnvironmentBenchmark(models=["small"], protocol="direct_answer", max_cases=2)
    del wire["responder"]
    wire["status"] = 503
    service.run(env, spec)
    with client_for(settings) as client:
        row = client.get(url(dataset)).json()["items"][0]["rows"][0]
        assert not row["complete"] and row["request_failures"] and row["planned_cases"] == 2
        assert row["pass_rate"] is row["tokens"] is row["recorded_usd"] is row["p95_ms"] is None


def test_history_upgrades_existing_reports_and_skips_unrelated_manifests(
    comparison, settings, monkeypatch
):
    service, env, dataset, other = comparison
    spec = EnvironmentBenchmark(models=["small"], protocol="direct_answer", max_cases=1)
    first = service.run(env, spec)
    with service.store.connection() as db:
        db.execute("BEGIN")
        db.execute("DELETE FROM environment_dataset_runs")
        db.execute(
            "UPDATE environment_benchmarks SET body=(body::jsonb #- '{plan,dataset_id}')::text"
        )
        # The SQLite import runs this for journals that predate the index.
        dataset_history.backfill(db, service.artifacts)
    upgraded = EnvironmentService(settings, service.inference)
    second = upgraded.run(env, spec)
    reads = []
    store = type(upgraded.artifacts)
    original = store.metadata

    def observe(self, kind, identifier):
        if kind == "environments":
            reads.append(identifier)
        return original(self, kind, identifier)

    monkeypatch.setattr(store, "metadata", observe)
    with client_for(settings) as client:
        assert client.get(url(other)).json()["items"] == []
        assert not reads
        page = client.get(url(dataset)).json()
        assert [r["id"] for r in page["items"]] == [second["id"], first["id"]]
        assert reads == [env]
        with service.store.connection() as db:
            db.execute("UPDATE environment_dataset_runs SET dataset_id=?", (other,))
        assert client.get(url(other)).status_code == 404
