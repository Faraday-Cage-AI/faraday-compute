"""Comparison captures cannot silently become new training examples."""

import copy
import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient
from test_environments import benchmark as _benchmark
from test_environments import environment as _environment
from test_trace_environments import build_request
from test_trace_environments import inbox as _inbox

from faraday_compute import comparison_traces
from faraday_compute.api import create_app
from faraday_compute.environment_checks import ComparisonBlocked
from faraday_compute.environment_models import EnvironmentBenchmark
from faraday_compute.inference_models import InferenceEndpoint
from faraday_compute.portability import Completion, HTTPCompleter
from faraday_compute.source_eligibility import SourceBlocked, SourceEligibility
from faraday_compute.store import Conflict, Store
from faraday_compute.trace_models import TraceCapture, TraceExport, TraceReview, TraceRevocation
from faraday_compute.traces import TraceService

environment = _environment
benchmark = _benchmark
inbox = _inbox


def captured_endpoint(service, manifest, change=None, origin=None):
    config = service.inference.endpoint("baseline")["config"]
    config["name"] = "captured"
    if origin:
        config["base_url"] = origin
    config["trace"] = {
        "project": manifest["policy"]["project"],
        "workflow": manifest["spec"]["name"],
        "source_kind": "inference",
        "source_ref": "synthetic:comparison-fixture",
        "evidence_kind": "synthetic",
        "consent": {
            "policy": copy.deepcopy(manifest["policy"]),
            "fields": ["input", "output"],
            "retention_days": 7,
            "redaction_ref": "synthetic fixture",
        },
    }
    if change:
        change(config["trace"])
    return service.inference.register(InferenceEndpoint.model_validate(config))


@pytest.fixture
def captured_comparison(benchmark, settings, monkeypatch):
    service, manifest, _, _ = benchmark
    captured_endpoint(service, manifest)

    class Fixture:
        def __init__(self, _):
            pass

        def __call__(self, target, messages):
            return Completion(text='{"final":"fixture answer"}')

    monkeypatch.setattr("faraday_compute.inference.HTTPCompleter", Fixture)
    report = service.run(
        manifest["id"],
        EnvironmentBenchmark(
            models=["captured"], split="test", protocol="json_actions", max_cases=1
        ),
    )
    service.inference.close()
    traces = TraceService(settings)
    records = traces.list()["items"]
    assert len(records) == 1
    record = traces.get(records[0]["id"])
    assert record["body"]["request_id"] == report["request_ids"][0]
    return service, manifest, report, traces, record


def approval(record):
    return TraceReview(
        digest=record["digest"],
        decision="approve",
        expected="reviewed answer",
        group="unrelated-new-group",
        review_ref="synthetic human review",
    )


def test_capture_link_waits_for_trace_schema_and_host_receipt(settings):
    # A report can be read while the background capture initializes its tables.
    request_id = str(uuid4())
    with Store(settings.data_dir).connection() as db:
        assert comparison_traces.captured_trace(db, request_id) is None
        db.execute("CREATE TABLE traces(id TEXT,trace_id TEXT,status TEXT,expires_at TEXT)")
        db.execute(
            "INSERT INTO traces VALUES(?,?,?,?)",
            ("capture", request_id, "pending", "9999-01-01T00:00:00Z"),
        )
        assert comparison_traces.captured_trace(db, request_id) is None
        db.execute("CREATE TABLE trace_events(trace_id TEXT,action TEXT,actor TEXT)")
        assert comparison_traces.captured_trace(db, request_id) is None
        db.execute("INSERT INTO trace_events VALUES('capture','captured','application')")
        assert comparison_traces.captured_trace(db, request_id) is None
        db.execute("INSERT INTO trace_events VALUES('capture','captured','host-inference')")
        assert comparison_traces.captured_trace(db, request_id) == {
            "id": "capture",
            "status": "pending",
            "training_allowed": False,
        }


def test_test_comparison_capture_cannot_be_approved_for_training(captured_comparison, settings):
    service, manifest, report, traces, record = captured_comparison
    provenance = record["comparison"]
    assert provenance["run_id"] == report["id"] and provenance["environment_id"] == manifest["id"]
    assert provenance["split"] == "test" and not provenance["training_allowed"]
    assert traces.list()["items"][0]["comparison"] == provenance
    evidence = service.report(report["id"])["request_evidence"][0]
    assert evidence["captured_trace"] == {
        "id": record["id"],
        "status": "pending",
        "training_allowed": False,
    }
    with pytest.raises(Conflict, match="[Cc]omparison"):
        traces.review(record["id"], approval(record))
    with TestClient(
        create_app(settings), headers={"Authorization": "Bearer " + settings.token}
    ) as api:
        response = api.post(
            "/v1/traces/" + record["id"] + "/review", json=approval(record).model_dump(mode="json")
        )
        assert response.status_code == 409 and "comparison" in response.text.lower()
        forged = {**record["body"], "trace_id": str(uuid4()), "comparison": None}
        assert api.post("/v1/traces", json=forged).status_code == 422
    rejected = traces.review(
        record["id"],
        TraceReview(
            digest=record["digest"],
            decision="reject",
            review_ref="Evaluation evidence reviewed",
        ),
    )
    assert rejected["status"] == "rejected" and rejected["comparison"] == provenance


def test_development_capture_stays_evaluation_and_ordinary_work_is_unchanged(benchmark, settings):
    service, manifest, _, _ = benchmark
    captured_endpoint(service, manifest)
    report = service.run(
        manifest["id"],
        EnvironmentBenchmark(
            models=["captured"],
            protocol="json_actions",
            max_cases=1,
        ),
    )
    service.inference.close()
    traces = TraceService(settings)
    record = traces.get(traces.list()["items"][0]["id"])
    assert record["comparison"]["split"] == "dev"
    with pytest.raises(Conflict, match="[Cc]omparison"):
        traces.review(record["id"], approval(record))
    # A separate application example remains on the ordinary explicit-review path.
    body = copy.deepcopy(record["body"])
    body.update(trace_id=str(uuid4()), request_id=None, source_kind="application", context=None)
    body["content"] = {"input": "Independent production workflow fixture"}
    ordinary = traces.record(TraceCapture.model_validate(body))
    assert "comparison" not in ordinary
    assert traces.review(ordinary["id"], approval(ordinary))["status"] == "approved"
    assert service.report(report["id"])["summary"][0]["passed"] == 1


@pytest.mark.parametrize("change", ["project", "origin", "principals", "rights", "uses"])
def test_incompatible_capture_policy_blocks_before_dispatch_or_cost(benchmark, change):
    service, manifest, calls, _ = benchmark

    def mutate(policy):
        if change == "project":
            policy["project"] = policy["consent"]["policy"]["project"] = "different"
        elif change == "origin":
            policy["evidence_kind"] = "customer"
        elif change == "principals":
            policy["consent"]["policy"]["principals"] = ["different"]
        elif change == "rights":
            policy["consent"]["policy"]["rights_ref"] = "Different approval"
        else:
            policy["consent"]["policy"]["allowed_uses"] = ["reference", "training", "evaluation"]

    captured_endpoint(service, manifest, mutate)
    spec = EnvironmentBenchmark(models=["captured"], protocol="json_actions", max_cases=1)
    plan = service.plan(manifest["id"], spec)
    assert plan["issues"][0]["code"] == "capture_policy_mismatch"
    assert plan["capture_contracts"]["captured"]["mode"] == "content"
    with pytest.raises(ComparisonBlocked):
        service.run(manifest["id"], spec)
    assert not calls and not service.inference.requests()
    assert service.inference.budgets.get("workflow")["held_usd"] == "0.000000"


@pytest.mark.parametrize("damage", ["missing-index-row", "bad-index-digest", "legacy-index"])
def test_saved_report_protects_prior_captures_and_never_rewrites_trace(captured_comparison, damage):
    service, _, report, traces, record = captured_comparison
    with traces.store.connection() as db:
        if damage == "legacy-index":
            db.execute("DROP TABLE comparison_trace_sources")
        elif damage == "missing-index-row":
            db.execute("DELETE FROM comparison_trace_sources")
        else:
            db.execute("UPDATE comparison_trace_sources SET digest=?", ("f" * 64,))
    if damage == "legacy-index":
        comparison_traces.initialize(traces.store)
    after = traces.get(record["id"])
    assert after["digest"] == record["digest"] and after["body"] == record["body"]
    assert after["comparison"]["training_allowed"] is False
    assert after["comparison"]["state"] == (
        "unavailable" if damage == "bad-index-digest" else "evaluation"
    )
    with pytest.raises(Conflict, match="[Cc]omparison"):
        traces.review(record["id"], approval(record))
    assert (
        service.report(report["id"])["request_evidence"][0]["captured_trace"]["id"] == record["id"]
    )


def test_withdrawal_removes_content_but_keeps_evaluation_provenance(captured_comparison):
    service, _, report, traces, record = captured_comparison
    withdrawn = traces.revoke(
        record["id"], TraceRevocation(digest=record["digest"], reason="not_useful")
    )
    assert withdrawn["body"]["content"] is None
    assert withdrawn["comparison"] == record["comparison"]
    assert (
        service.report(report["id"])["request_evidence"][0]["captured_trace"]["status"] == "revoked"
    )


def test_legacy_approved_exports_and_linked_artifacts_are_blocked(inbox, settings):
    traces, builder, records, selection = inbox
    manifest = builder.build(build_request(selection, builder.preview(selection)))
    legacy = {
        "id": str(uuid4()),
        "request_ids": [records[0]["body"]["trace_id"]],
        "plan": {"environment_id": manifest["id"], "spec": {"split": "test"}},
    }
    with traces.store.connection() as db:
        db.execute(
            "CREATE TABLE IF NOT EXISTS environment_benchmarks "
            "(id TEXT PRIMARY KEY, body TEXT NOT NULL)"
        )
        db.execute(
            "INSERT INTO environment_benchmarks VALUES (?,?)", (legacy["id"], json.dumps(legacy))
        )
        db.execute("DROP TABLE comparison_trace_sources")
    eligibility = SourceEligibility(settings)
    assert traces.get(records[0]["id"])["digest"] == records[0]["digest"]
    assert traces.get(records[0]["id"])["status"] == "approved"  # History is retained.
    with pytest.raises(Conflict, match="[Cc]omparison"):
        traces.export(TraceExport(name="legacy", trace_ids=[records[0]["id"]]))
    with pytest.raises(Conflict, match="[Cc]omparison"):
        builder.preview(selection)
    status = eligibility.inspect(manifest)
    assert not status["usable"] and "comparison" in status["reason"].lower()
    with pytest.raises(SourceBlocked):
        eligibility.require(manifest)
    # These retained files are separate copies; no deletion or unlearning is implied.
    assert builder.artifacts.load("environments", manifest["id"])["id"] == manifest["id"]


def test_index_creation_rolls_back_on_unreadable_legacy_report(settings):
    traces = TraceService(settings)
    with traces.store.connection() as db:
        db.execute("CREATE TABLE environment_benchmarks (id TEXT PRIMARY KEY, body TEXT NOT NULL)")
        db.execute("INSERT INTO environment_benchmarks VALUES ('broken','not-json')")
        db.execute("DROP TABLE comparison_trace_sources")
    with pytest.raises(Conflict, match="Repair the comparison journal"):
        comparison_traces.initialize(traces.store)
    with traces.store.connection() as db:
        assert (
            db.execute(
                "SELECT name FROM sqlite_master WHERE name='comparison_trace_sources'"
            ).fetchone()
            is None
        )


def test_real_http_comparison_capture_links_without_replaying_or_extra_cost(
    benchmark, settings, monkeypatch
):
    service, manifest, _, _ = benchmark
    received = []

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self):
            received.append(json.loads(self.rfile.read(int(self.headers["Content-Length"]))))
            body = json.dumps(
                {
                    "choices": [
                        {
                            "message": {
                                "role": "assistant",
                                "content": '{"final":"fixture answer"}',
                            },
                            "finish_reason": "stop",
                        }
                    ],
                    "usage": {"prompt_tokens": 10, "completion_tokens": 5, "total_tokens": 15},
                }
            ).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *args):
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    worker = threading.Thread(target=server.serve_forever, daemon=True)
    worker.start()
    try:
        monkeypatch.setattr("faraday_compute.inference.HTTPCompleter", HTTPCompleter)
        captured_endpoint(service, manifest, origin=f"http://127.0.0.1:{server.server_port}/v1")
        report = service.run(
            manifest["id"],
            EnvironmentBenchmark(
                models=["captured"],
                split="test",
                protocol="json_actions",
                max_cases=1,
            ),
        )
        assert service.inference.traces.client.flush(3)
        traces = TraceService(settings)
        record = traces.get(traces.list()["items"][0]["id"])
        before = service.inference.budgets.get("workflow")
        for _ in range(3):
            evidence = service.report(report["id"])["request_evidence"][0]
            assert evidence["captured_trace"]["id"] == record["id"]
            assert traces.get(record["id"])["comparison"]["split"] == "test"
        assert service.inference.budgets.get("workflow") == before
        assert len(received) == 1 and report["responses_received"] == 1
        assert record["body"]["content"]["output"] == '{"final":"fixture answer"}'
        with pytest.raises(Conflict, match="[Cc]omparison"):
            traces.review(record["id"], approval(record))
    finally:
        service.inference.close()
        server.shutdown()
        server.server_close()
        worker.join(2)


def test_provenance_failure_stops_before_dispatch_and_reservation(benchmark, monkeypatch):
    service, manifest, calls, _ = benchmark
    original = comparison_traces.register

    def unavailable(db, report):
        if report["request_ids"]:
            raise Conflict("Comparison provenance storage unavailable")
        return original(db, report)

    monkeypatch.setattr(comparison_traces, "register", unavailable)
    with pytest.raises(Conflict, match="provenance storage"):
        service.run(
            manifest["id"], EnvironmentBenchmark(models=["baseline"], protocol="json_actions")
        )
    assert not calls and not service.inference.requests()
    assert service.inference.budgets.get("workflow")["held_usd"] == "0.000000"
    assert service.reports()[0]["request_ids"] == []
