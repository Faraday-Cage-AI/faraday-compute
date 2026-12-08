import json
import signal
import threading
import urllib.request
from dataclasses import replace
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest
from fastapi.testclient import TestClient
from typer.testing import CliRunner

from faraday_compute import benchmark as runner
from faraday_compute.api import create_app
from faraday_compute.benchmark import LoadSettings, load_preview, run_load, schedule
from faraday_compute.benchmark_store import BenchmarkService
from faraday_compute.cli import app
from faraday_compute.learning_demo import demo_inputs, simulated_completion
from faraday_compute.learning_models import Activation, CapabilitySpec, ComparisonSpec, Review
from faraday_compute.portability import Completion
from faraday_compute.store import Conflict


@pytest.fixture
def prepared(settings, monkeypatch):
    service = BenchmarkService(settings)
    correction, suite, spec = demo_inputs()
    item = service.learning.record(correction)
    service.learning.review(item["id"], Review(digest=item["digest"], reviewer="test-reviewer"))
    capability = service.learning.build(
        CapabilitySpec(name="quoting", workflow=suite.workflow, correction_ids=[item["id"]])
    )
    for target in spec.targets:
        target.model_revision = "fixture-v1"
        monkeypatch.delenv(target.api_key_env, raising=False)
    return service, capability, suite, spec


def execute(prepared, load=None, **kwargs):
    service, capability, suite, spec = prepared
    load = load or LoadSettings()
    run_id, record = service.recorder(capability["id"])
    report = run_load(
        capability,
        suite,
        spec,
        load,
        approved_plan=load_preview(capability, suite, spec, load)["plan_digest"],
        event=kwargs.pop("event", record),
        completer=kwargs.pop("completer", simulated_completion),
        **kwargs,
    )
    return run_id, report


def test_seeded_isolated_schedule_and_warmup(prepared):
    _, capability, suite, spec = prepared
    load = LoadSettings(concurrency=3, repetitions=3, warmup_requests=2)
    batches = schedule(suite, spec, load)
    assert batches == schedule(suite, spec, load)
    assert batches != schedule(suite, spec, load.model_copy(update={"seed": 7}))
    assert len(batches) == 16
    assert all(b["phase"] == "warmup" and len(b["case_ids"]) == 2 for b in batches[:4])
    for repetition in (1, 2, 3):
        groups = [b for b in batches if b["repetition"] == repetition]
        assert len({(b["target"], b["arm"]) for b in groups}) == 4
        assert all(b["case_ids"] == groups[0]["case_ids"] for b in groups)
        assert set(groups[0]["case_ids"]) == {case.id for case in suite.cases}
    preview = load_preview(capability, suite, spec, load)
    assert preview["requests_planned"] == 80
    assert preview["warmup_requests"] == 8 and preview["measured_requests"] == 72


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("concurrency", 3),
        ("repetitions", 2),
        ("warmup_requests", 0),
        ("seed", 1),
        ("max_requests", 201),
        ("dispatch_deadline_seconds", 299),
        ("max_errors", 4),
    ],
)
def test_approval_binds_every_load_setting(prepared, field, value):
    _, capability, suite, spec = prepared
    load = LoadSettings()
    preview = load_preview(capability, suite, spec, load)
    changed = load.model_copy(update={field: value})
    with pytest.raises(ValueError, match="exact --approved-plan"):
        run_load(capability, suite, spec, changed, approved_plan=preview["plan_digest"])


def test_preview_is_offline_and_all_blocks_precede_requests(prepared, monkeypatch):
    _, capability, suite, spec = prepared

    def forbid(*args):
        raise AssertionError("No provider calls allowed")

    monkeypatch.setattr(urllib.request, "build_opener", forbid)
    load = LoadSettings(max_requests=1)
    preview = load_preview(capability, suite, spec, load)
    assert set(preview["block_reasons"]) == {"missing_credentials", "request_limit_exceeded"}
    with pytest.raises(ValueError, match="request_limit_exceeded"):
        run_load(
            capability, suite, spec, load, approved_plan=preview["plan_digest"], completer=forbid
        )
    load = LoadSettings()
    preview = load_preview(capability, suite, spec, load)
    with pytest.raises(ValueError, match="missing_credentials"):
        run_load(capability, suite, spec, load, approved_plan=preview["plan_digest"])
    for target in spec.targets:
        monkeypatch.setenv(target.api_key_env, "secret-do-not-retain")
    ready = load_preview(capability, suite, spec, load)
    assert ready["ready"] and ready["plan_digest"] == preview["plan_digest"]
    assert "secret-do-not-retain" not in json.dumps(ready)
    assert suite.cases[0].input not in json.dumps(ready)
    spec.targets[0].model_revision = None
    preview = load_preview(capability, suite, spec, load)
    assert preview["block_reasons"] == ["missing_model_revisions"]
    with pytest.raises(ValueError, match="missing_model_revisions"):
        run_load(
            capability, suite, spec, load, approved_plan=preview["plan_digest"], completer=forbid
        )


def test_concurrency_batch_isolation_and_persisted_results(prepared):
    service, _, suite, _ = prepared
    lock, barrier = threading.Lock(), threading.Barrier(3, timeout=5)
    active, peak, groups = 0, 0, set()

    def complete(target, messages):
        nonlocal active, peak
        with lock:
            active += 1
            peak = max(peak, active)
            groups.add(target.name)
            assert len(groups) == 1
        barrier.wait()
        value = simulated_completion(target, messages)
        with lock:
            active -= 1
            if not active:
                groups.clear()
        return Completion(value.text, prompt_tokens=10, completion_tokens=2, usage_reported=True)

    run_id, report = execute(
        prepared, LoadSettings(concurrency=3, repetitions=2, warmup_requests=3), completer=complete
    )
    saved = service.get(run_id)
    assert report["status"] == saved["status"] == "completed"
    assert saved["requests"] == report["requests"]
    assert peak == 3 and active == 0
    assert saved["summary"]["completed"] == 60
    assert saved["measured"]["completed"] == 48 and saved["warmup"]["completed"] == 12
    assert saved["measured"]["unique_cases"] == len(suite.cases)
    assert saved["summary"]["reported_tokens"] == {"prompt": 600, "completion": 120}
    assert saved["summary"]["usage_complete"]
    assert all(b["complete"] and b["completed_per_second"] > 0 for b in saved["batches"])
    assert saved["transport"] == "fixture" and not saved["activation_eligible"]
    assert service.list()[0]["settled"] == 60


def test_errors_stop_dispatch_and_retain_unknown_usage(prepared):
    lock, barrier = threading.Lock(), threading.Barrier(2, timeout=5)
    calls = 0

    def fail(*args):
        nonlocal calls
        with lock:
            calls += 1
        barrier.wait()
        raise OSError("private provider error body with credential")

    _, report = execute(
        prepared, LoadSettings(concurrency=2, max_errors=1, warmup_requests=0), completer=fail
    )
    assert report["status"] == "error_limit" and calls == 2
    assert report["summary"]["errors"] == 2
    assert not report["summary"]["usage_complete"]
    assert len(report["batches"]) == 1 and not report["batches"][0]["complete"]
    assert "private provider error" not in json.dumps(report)


def test_cancellation_drains_inflight_and_keeps_partial_results(prepared):
    service = prepared[0]
    stop, barrier = threading.Event(), threading.Barrier(2, timeout=5)

    def cancel(target, messages):
        barrier.wait()
        stop.set()
        return simulated_completion(target, messages)

    run_id, report = execute(
        prepared, LoadSettings(concurrency=2, warmup_requests=0), stop=stop, completer=cancel
    )
    assert report["status"] == "cancelled"
    assert report["summary"]["completed"] == 2 and report["summary"]["pending"] == 0
    assert service.get(run_id)["requests"] == report["requests"]
    assert len(report["batches"]) == 1
    _, empty = execute(prepared, stop=stop)
    assert empty["status"] == "cancelled" and not empty["requests"]


def test_dispatch_deadline_does_not_discard_finished_call(prepared, monkeypatch):
    clock = [0.0]
    monkeypatch.setattr(runner.time, "monotonic", lambda: clock[0])

    def slow(target, messages):
        clock[0] = 2.0
        return simulated_completion(target, messages)

    _, report = execute(
        prepared,
        LoadSettings(concurrency=1, warmup_requests=0, dispatch_deadline_seconds=1),
        completer=slow,
    )
    assert report["status"] == "deadline_reached"
    assert report["summary"]["completed"] == 1 and report["elapsed_seconds"] == 2


def test_unexpected_runner_error_has_no_invented_latency(prepared):
    def broken(*args):
        raise RuntimeError("arbitrary sensitive detail")

    _, report = execute(prepared, LoadSettings(concurrency=1), completer=broken)
    assert report["status"] == "runner_error"
    assert report["summary"]["latency_ms"] == {"p50": None, "p95": None}
    assert report["summary"]["latency_samples"] == 0
    assert "arbitrary sensitive detail" not in json.dumps(report)


def test_journal_survives_abrupt_interruption_and_finalized_run_is_immutable(prepared):
    service, capability, _, _ = prepared
    run_id, record = service.recorder(capability["id"])

    def interrupt(kind, value):
        record(kind, value)
        if kind == "scheduled":
            raise RuntimeError("simulated process interruption")

    with pytest.raises(RuntimeError, match="process interruption"):
        execute(prepared, event=interrupt)
    report = BenchmarkService(service.learning.settings).get(run_id)
    assert report["status"] == "incomplete"
    assert report["summary"]["pending"] == 1 and report["summary"]["completed"] == 0
    assert len(report["batches"]) == 1 and report["batches"][0]["completed_per_second"] is None
    assert not report["summary"]["usage_complete"]
    assert service.list()[0]["settled"] == 0
    record("finished", {**report, "status": "cancelled"})
    with pytest.raises(Conflict, match="finalized"):
        record("result", report["requests"][0])


def test_authenticated_read_only_api_tenant_and_release_boundaries(prepared, settings):
    service, capability, _, _ = prepared
    run_id, _ = execute(prepared)
    with TestClient(create_app(settings)) as client:
        route = f"/v1/learning/load-tests/{run_id}"
        assert client.get(route).status_code == 401
        assert client.get("/v1/learning/load-tests").status_code == 401
        client.headers["Authorization"] = f"Bearer {settings.token}"
        response = client.get(route)
        assert response.status_code == 200 and response.headers["Cache-Control"] == "no-store"
        assert response.json()["status"] == "completed"
        assert client.post(route, json={}).status_code == 405
        assert client.get("/v1/learning/load-tests/absent").status_code == 404
        assert client.get("/v1/learning/load-tests").json()[0]["id"] == run_id
    with pytest.raises(Conflict, match="another tenant"):
        BenchmarkService(replace(settings, tenant="different-tenant"))
    with pytest.raises(KeyError):
        service.learning.activate(
            capability["id"],
            Activation(digest=capability["digest"], report_id=run_id, reviewer="test-reviewer"),
        )


@pytest.mark.parametrize("cancel", [False, True])
def test_cli_preview_then_local_http_execution_and_report(prepared, monkeypatch, tmp_path, cancel):
    service, capability, suite, spec = prepared
    requests = []

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *_):
            pass

        def do_POST(self):
            body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            requests.append((body, self.headers["Authorization"]))
            if cancel and len(requests) == 2:
                signal.raise_signal(signal.SIGINT)
            response = simulated_completion(body["model"], body["messages"])
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            self.wfile.write(
                json.dumps(
                    {
                        "choices": [
                            {"message": {"content": response.text}, "finish_reason": "stop"}
                        ],
                        "usage": {"prompt_tokens": 12, "completion_tokens": 3},
                    }
                ).encode()
            )

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        data = spec.model_dump()
        for target in data["targets"]:
            target["base_url"] = f"http://127.0.0.1:{server.server_port}/v1"
        spec = ComparisonSpec.model_validate(data)
        suite_path, target_path = tmp_path / "suite.json", tmp_path / "targets.json"
        suite_path.write_text(suite.model_dump_json())
        target_path.write_text(spec.model_dump_json())
        monkeypatch.setenv("FARADAY_DATA_DIR", str(service.learning.settings.data_dir))
        monkeypatch.setenv("FARADAY_TENANT", service.learning.settings.tenant)
        command = [
            "learn",
            "benchmark",
            capability["id"],
            str(suite_path),
            str(target_path),
            "--concurrency",
            "2",
            "--repetitions",
            "1",
            "--warmup-requests",
            "0",
        ]
        cli = CliRunner()
        result = cli.invoke(app, [*command, "--dry-run"])
        assert result.exit_code == 0, result.output
        preview = json.loads(result.stdout)
        assert preview["block_reasons"] == ["missing_credentials"] and not requests
        prior = signal.getsignal(signal.SIGINT)
        result = cli.invoke(app, command)
        assert result.exit_code == 1 and not requests
        assert signal.getsignal(signal.SIGINT) == prior
        for target in spec.targets:
            monkeypatch.setenv(target.api_key_env, "local-fixture-secret")
        result = cli.invoke(app, [*command, "--approved-plan", preview["plan_digest"]])
        assert result.exit_code == (2 if cancel else 0), result.output
        assert signal.getsignal(signal.SIGINT) == prior
        report = json.loads(result.stdout)
        assert report["transport"] == "http"
        assert report["status"] == ("cancelled" if cancel else "completed")
        assert not report["activation_eligible"]
        assert 2 <= len(requests) < 24 if cancel else len(requests) == 24
        assert all(auth == "Bearer local-fixture-secret" for _, auth in requests)
        assert "local-fixture-secret" not in result.output
        assert "Load test" in result.stderr and "completed" in result.stderr
        if cancel:
            assert "Stopping new requests" in result.stderr
        total = len(requests)
        result = cli.invoke(app, ["learn", "load-report", report["id"]])
        assert result.exit_code == 0 and json.loads(result.stdout) == report
        assert len(requests) == total
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=2)
