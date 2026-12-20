import json
import time
import uuid
from threading import Event

import pytest
from fastapi.testclient import TestClient
from test_environments import benchmark as benchmark
from test_environments import environment as environment

from faraday_compute.api import create_app
from faraday_compute.environment_models import EnvironmentBenchmark
from faraday_compute.environment_runs import ACTIVE, ComparisonRuns
from faraday_compute.store import Conflict


def choices(**changes):
    return EnvironmentBenchmark.model_validate(
        dict(models=["baseline"], protocol="json_actions", max_cases=2) | changes
    )


def submit(worker, manifest, spec=None):
    spec = spec or choices()
    plan = worker.service.plan(manifest["id"], spec)
    return worker.submit(
        manifest["id"], spec, plan["approval_digest"], str(uuid.uuid4()), "reviewer@example.test"
    )


def finished(service, run_id):
    deadline = time.monotonic() + 5
    while time.monotonic() < deadline:
        report = service.report(run_id)
        if report["execution"]["state"] not in ACTIVE:
            return report
        time.sleep(0.01)
    pytest.fail("Comparison did not reach a terminal state")


@pytest.fixture
def paused(benchmark, monkeypatch):
    service, manifest, calls, behavior = benchmark
    entered, release = Event(), Event()
    from faraday_compute.inference import HTTPCompleter

    class Paused(HTTPCompleter):
        def __call__(self, target, messages):
            entered.set()
            assert release.wait(10), "Test did not release synthetic provider"
            return super().__call__(target, messages)

    monkeypatch.setattr("faraday_compute.inference.HTTPCompleter", Paused)
    worker = ComparisonRuns(service)
    worker.start()
    try:
        yield worker, manifest, calls, behavior, entered, release
    finally:
        release.set()
        worker.close()


def test_stop_queued_and_running_keeps_holds_and_never_dispatches_next_request(paused):
    worker, manifest, calls, _, entered, release = paused
    first = submit(worker, manifest)
    assert entered.wait(3)
    running = worker.service.report(first["id"])
    assert running["execution"]["state"] == "running"
    assert running["summary"][0]["completed_cases"] == 0
    assert running["request_accounting"]["pending"] == 1
    second = submit(worker, manifest)
    assert second["execution"]["state"] == "queued"
    cancelled = worker.stop(second["id"], "reviewer@example.test")
    assert cancelled["status"] == "cancelled" and not cancelled["request_ids"]
    assert worker.stop(second["id"])["execution"] == cancelled["execution"]
    stopping = worker.stop(first["id"], "reviewer@example.test")
    assert stopping["execution"]["state"] == "stopping"
    assert worker.stop(first["id"])["execution"] == stopping["execution"]
    release.set()
    report = finished(worker.service, first["id"])
    assert report["status"] == "cancelled" and len(calls) == 1
    assert report["responses_received"] == 1 and len(report["request_ids"]) == 1
    assert report["request_accounting"]["completed"] == 1
    assert report["summary"][0]["passed"] == 0
    assert report["summary"][0]["completed_cases"] == 1
    assert worker.service.inference.budgets.get("workflow")["held_usd"] == "0.100000"
    assert [e["action"] for e in report["execution"]["events"]] == [
        "submitted",
        "started",
        "stop_requested",
        "cancelled",
    ]


def test_capacity_duplicate_and_worker_lifetime_lock_are_atomic(paused):
    worker, manifest, calls, _, entered, release = paused
    first = submit(worker, manifest)
    assert entered.wait(3)
    queued = [submit(worker, manifest) for _ in range(3)]
    with pytest.raises(Conflict, match="Four comparisons"):
        submit(worker, manifest)
    plan = worker.service.plan(manifest["id"], choices())
    with pytest.raises(Conflict, match="already used"):
        worker.submit(manifest["id"], choices(), plan["approval_digest"], first["id"], "operator")
    assert len(worker.service.reports()) == 4
    replacement = ComparisonRuns(worker.service)
    with pytest.raises(BlockingIOError):
        replacement.start()
    assert not worker.close(timeout=0.01)
    with pytest.raises(BlockingIOError):
        replacement.start()  # A timeout cannot let two workers spend concurrently.
    assert all(worker.service.report(r["id"])["status"] == "cancelled" for r in queued)
    with pytest.raises(Conflict, match="unavailable"):
        submit(worker, manifest)
    release.set()
    finished(worker.service, first["id"])
    assert worker.close()
    replacement.start()
    try:
        assert len(calls) == 1 and replacement.status()["active"] == 0
    finally:
        replacement.close()


def test_approval_contract_and_changed_availability_are_checked_before_dispatch(paused):
    worker, manifest, calls, _, entered, release = paused
    spec = choices()
    plan = worker.service.plan(manifest["id"], spec)
    with pytest.raises(Conflict, match="choices changed"):
        worker.submit(manifest["id"], spec, "0" * 64, str(uuid.uuid4()), "operator")
    for key, value in {
        "max_cases": 1,
        "repetitions": 2,
        "concurrency": 2,
        "warmup_cases": 1,
        "seed": 4,
        "deadline_seconds": 30,
    }.items():
        with pytest.raises(Conflict, match="choices changed"):
            worker.submit(
                manifest["id"],
                spec.model_copy(update={key: value}),
                plan["approval_digest"],
                str(uuid.uuid4()),
                "operator",
            )
    assert not worker.service.reports() and not calls
    first = submit(worker, manifest)
    assert entered.wait(3)
    later_plan = worker.service.plan(manifest["id"], spec)
    assert plan["approval_digest"] == later_plan["approval_digest"]
    assert plan["digest"] != later_plan["digest"]  # One request now holds funds.
    queued = submit(worker, manifest)
    worker.service.inference.set_enabled("baseline", False)
    release.set()
    first = finished(worker.service, first["id"])
    queued = finished(worker.service, queued["id"])
    assert first["status"] == "stopped" and len(calls) == 1
    assert queued["status"] == "blocked" and not queued["request_ids"]
    assert queued["execution"]["reason"] == "preflight_changed"


def test_restart_never_replays_saved_work_and_preserves_pending_charges(benchmark):
    service, manifest, calls, behavior = benchmark
    old = ComparisonRuns(service)
    plan = service.plan(manifest["id"], choices())
    behavior["kind"] = "crash"
    with pytest.raises(SystemExit):
        service.run(manifest["id"], choices())
    interrupted = service.reports()[0]
    # Simulate a dead process with one journaled dispatch and one queued submission.
    with service.store.connection() as db:
        for state in ("running", "queued"):
            report = interrupted if state == "running" else service.new_report(plan)
            service._save(report, db)
            db.execute(
                "INSERT INTO environment_runs VALUES (?,?,?,?)",
                (
                    report["id"],
                    state,
                    old.owner,
                    json.dumps(
                        {
                            "submitted_by": "operator",
                            "stop_requested_at": None,
                            "events": [],
                            "finished_at": None,
                        }
                    ),
                ),
            )
    replacement = ComparisonRuns(service)
    replacement.start()
    try:
        reports = service.reports()
        assert len(reports) == 2 and all(r["status"] == "interrupted" for r in reports)
        assert all(r["execution"]["reason"] == "operator_restarted" for r in reports)
        assert sum(r["request_accounting"]["pending"] for r in reports) == 1
        assert service.inference.budgets.get("workflow")["held_usd"] == "0.100000"
        assert len(calls) == 1 and replacement.status()["active"] == 0
    finally:
        replacement.close()


def test_api_acknowledges_before_completion_and_rejects_unapproved_or_duplicate_runs(
    benchmark, settings, monkeypatch
):
    service, manifest, calls, _ = benchmark
    entered, release = Event(), Event()
    from faraday_compute.inference import HTTPCompleter

    class Paused(HTTPCompleter):
        def __call__(self, target, messages):
            entered.set()
            assert release.wait(5)
            return super().__call__(target, messages)

    monkeypatch.setattr("faraday_compute.inference.HTTPCompleter", Paused)
    path = f"/v1/environments/{manifest['id']}/runs"
    plan = service.plan(manifest["id"], choices())
    body = {**plan["spec"], "approved": True, "approved_plan": plan["approval_digest"]}
    headers = {"Idempotency-Key": str(uuid.uuid4())}
    with TestClient(
        create_app(settings), headers={"Authorization": f"Bearer {settings.token}"}
    ) as client:
        try:
            assert client.get("/v1/environments/worker").json()["running"]
            for change in ({"approved": 1}, {"approved": False}, {"approved_plan": "invalid"}):
                assert client.post(path, json=body | change, headers=headers).status_code == 422
            assert client.post(path, json=body).status_code == 422
            response = client.post(path, json=body, headers=headers)
            assert response.status_code == 202 and entered.wait(3)
            assert not calls  # The response did not wait for the provider.
            assert client.post(path, json=body, headers=headers).status_code == 409
            run_id = response.json()["id"]
            report_url = f"/v1/environments/reports/{run_id}"
            assert client.get(report_url).json()["request_accounting"]["pending"] == 1
            stopped = client.post(report_url + "/stop")
            assert stopped.status_code == 200 and stopped.json()["execution"]["state"] == "stopping"
            release.set()
            assert finished(service, run_id)["status"] == "cancelled"
        finally:
            release.set()
    assert len(calls) == 1


def test_api_without_worker_and_legacy_report_cannot_pretend_to_run_or_stop(benchmark, settings):
    service, manifest, calls, _ = benchmark
    client = TestClient(create_app(settings), headers={"Authorization": f"Bearer {settings.token}"})
    plan = service.plan(manifest["id"], choices())
    response = client.post(
        f"/v1/environments/{manifest['id']}/runs",
        json={**plan["spec"], "approved": True, "approved_plan": plan["approval_digest"]},
        headers={"Idempotency-Key": str(uuid.uuid4())},
    )
    assert response.status_code == 409 and not calls and not service.reports()
    legacy = service.run(manifest["id"], choices())
    assert legacy["execution"] is None
    assert client.post(f"/v1/environments/reports/{legacy['id']}/stop").status_code == 409


@pytest.mark.parametrize(
    "method,path",
    [
        ("get", "/v1/environments/worker"),
        ("post", "/v1/environments/example/runs"),
        ("post", "/v1/environments/reports/00000000-0000-4000-8000-000000000001/stop"),
    ],
)
def test_worker_routes_require_operator_auth(settings, method, path):
    client = TestClient(create_app(settings))
    assert getattr(client, method)(path).status_code == 401


def test_scoped_ingestion_credential_cannot_submit_stop_or_read_runs(settings):
    from test_trace_credentials import specification

    from faraday_compute.traces import TraceService

    key = TraceService(settings).credentials.issue(specification(), "test-operator")
    client = TestClient(create_app(settings), headers={"Authorization": f"Bearer {key['token']}"})
    for method, path in [
        ("get", "/v1/environments/worker"),
        ("get", "/v1/environments/reports"),
        ("post", "/v1/environments/example/runs"),
        ("post", f"/v1/environments/reports/{uuid.uuid4()}/stop"),
    ]:
        assert getattr(client, method)(path).status_code == 403


def test_runner_error_is_durable_and_does_not_expose_exception_text(benchmark, monkeypatch, caplog):
    service, manifest, calls, _ = benchmark
    worker = ComparisonRuns(service)

    def failed(*args, **kwargs):
        raise RuntimeError("private-request-secret-canary")

    monkeypatch.setattr(service, "run", failed)
    worker.start()
    try:
        result = finished(service, submit(worker, manifest)["id"])
        assert result["status"] == "failed" and not result["request_ids"] and not calls
        assert "private-request-secret-canary" not in json.dumps(result) + caplog.text
        assert worker.status()["running"]
    finally:
        worker.close()


@pytest.mark.parametrize("protocol", ["json_actions", "native_tools"])
def test_background_comparison_uses_real_http_and_preserves_full_results(
    environment, monkeypatch, protocol
):
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
    from threading import Thread

    from faraday_compute.environment_runtime import native_action
    from faraday_compute.inference_budget import InferenceBudget
    from faraday_compute.inference_models import InferenceEndpoint

    service, manifest, _, _ = environment
    monkeypatch.setenv("LOCAL_COMPARISON_KEY", "synthetic-local-key")
    tasks = service.artifacts.tasks(manifest["id"], "dev")
    calls = []

    class Provider(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_POST(self):
            body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            calls.append(body)
            messages = body["messages"]
            task = next(t for t in tasks if t["input"] in messages[0]["content"])
            call = task["calls"][0]
            action = {"tool": call["name"], "arguments": call["arguments"]}
            if len(messages) > 1:
                action = {"final": task["expected"]}
            message = (
                native_action(action, f"call-{len(messages)}")
                if protocol == "native_tools"
                else {"role": "assistant", "content": json.dumps(action)}
            )
            payload = json.dumps(
                {
                    "model": "synthetic-http-provider",
                    "choices": [{"message": message}],
                    "usage": {"prompt_tokens": 10, "completion_tokens": 5},
                }
            ).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(payload)))
            self.end_headers()
            self.wfile.write(payload)

    server = ThreadingHTTPServer(("127.0.0.1", 0), Provider)
    thread = Thread(target=server.serve_forever, daemon=True)
    thread.start()
    service.inference.budgets.create(
        InferenceBudget(
            name="workflow",
            project="workflow",
            max_usd="2",
            reserve_per_request_usd="0.1",
            approval_ref="Local synthetic HTTP test",
        )
    )
    service.inference.register(
        InferenceEndpoint(
            name="baseline",
            model="fixture",
            provider="custom",
            budget="workflow",
            base_url=f"http://127.0.0.1:{server.server_port}/v1",
            api_key_env="LOCAL_COMPARISON_KEY",
            data_policy_ref="Local synthetic HTTP test",
            model_revision="fixture",
            tool_calling="native",
            chat_template_ref="Synthetic HTTP fixture",
            limits={"max_requests": 10},
        )
    )
    worker = ComparisonRuns(service)
    worker.start()
    try:
        report = finished(service, submit(worker, manifest, choices(protocol=protocol))["id"])
        assert report["status"] == "completed"
        assert report["responses_received"] == len(calls) == 4
        assert report["summary"][0]["passed"] == 2
        assert report["request_accounting"]["completed"] == 4
        assert all(c["usage_complete"] and c["tokens"] == 30 for c in report["cases"])
        assert service.inference.budgets.get("workflow")["held_usd"] == "0.400000"
        assert not any(t["input"] in json.dumps(report) for t in tasks)
    finally:
        worker.close()
        server.shutdown()
        server.server_close()
        thread.join(2)


def personal_benchmark(service, monkeypatch):
    from faraday_compute.inference_models import InferenceEndpoint
    from faraday_compute.provider_config import PROVIDERS

    for provider in ("openai", "anthropic"):
        preset = PROVIDERS[provider]
        monkeypatch.delenv(preset["api_key_env"], raising=False)
        service.inference.register(
            InferenceEndpoint(
                name="personal-" + provider,
                budget="workflow",
                provider=provider,
                model="fixture",
                model_revision="fixture",
                base_url=preset["base_url"],
                api_key_env=preset["api_key_env"],
                completion_limit_parameter=preset["completion_limit_parameter"],
                data_policy_ref="Synthetic only",
            )
        )
    return choices(
        models=["personal-openai", "personal-anthropic", "baseline"],
        max_cases=1,
        personal_providers=["openai", "anthropic"],
    )


def test_comparison_keys_match_review_and_do_not_reach_storage(benchmark, settings, monkeypatch):
    from faraday_compute.inference import HTTPCompleter

    service, manifest, calls, _ = benchmark
    spec = personal_benchmark(service, monkeypatch)
    path = f"/v1/environments/{manifest['id']}"
    sent = []

    class CheckKey(HTTPCompleter):
        def __init__(self, config, *, request_key=None):
            super().__init__(config)
            provider = config.targets[0].provider
            assert (request_key.get_secret_value() if request_key else None) == (
                None if provider == "custom" else "only-this-run-" + provider
            )
            sent.append(provider)

    monkeypatch.setattr("faraday_compute.inference.HTTPCompleter", CheckKey)
    keys = {
        "X-Faraday-OpenAI-Key": "only-this-run-openai",
        "X-Faraday-Anthropic-Key": "only-this-run-anthropic",
    }
    rid = str(uuid.uuid4())
    ident = {"Idempotency-Key": rid}
    with TestClient(
        create_app(settings), headers={"Authorization": f"Bearer {settings.token}"}
    ) as client:
        data = spec.model_dump(mode="json")
        preview = client.post(path + "/benchmark-plan", json=data).json()
        assert not preview["blockers"] and not sent
        assert client.post(path + "/benchmark-plan", json=data, headers=keys).status_code == 422
        ordinary = client.post(
            path + "/benchmark-plan", json=data | {"personal_providers": []}
        ).json()
        assert ordinary["blockers"] and preview["approval_digest"] != ordinary["approval_digest"]
        body = {**data, "approved": True, "approved_plan": preview["approval_digest"]}
        for extra in (
            {},
            {"X-Faraday-OpenAI-Key": "one"},
            keys | {"X-Faraday-OpenAI-Key": "sk-ant-fake"},
            keys | {"X-Faraday-Anthropic-Key": "one,two"},
            keys | {"X-Faraday-Provider-Key": "unexpected"},
        ):
            reply = client.post(path + "/runs", json=body, headers=ident | extra)
            assert reply.status_code == 422 and "only-this-run" not in reply.text
        assert (
            client.post(
                path + "/runs",
                json=body | {"approved_plan": ordinary["approval_digest"]},
                headers=ident | keys,
            ).status_code
            == 409
        )
        assert not sent
        reply = client.post(path + "/runs", json=body, headers=ident | keys)
        assert reply.status_code == 202 and "only-this-run" not in reply.text
        report = finished(service, rid)
        assert report["status"] == "completed" and all(c["passed"] for c in report["cases"])
        assert (
            len(calls) == 6 and sorted(sent) == ["anthropic"] * 2 + ["custom"] * 2 + ["openai"] * 2
        )
        assert "only-this-run" not in json.dumps(report)
        assert client.post(path + "/runs", json=body, headers=ident | keys).status_code == 409
    with service.store.connection() as db:
        assert "only-this-run" not in "\n".join(db.iterdump())


def test_cancel_drops_pending_keys_and_never_uses_another_run(paused, monkeypatch):
    from pydantic import SecretStr

    worker, manifest, _, _, entered, release = paused
    spec = personal_benchmark(worker.service, monkeypatch)
    plan = worker.service.plan(manifest["id"], spec)
    submit(worker, manifest)
    assert entered.wait(3)
    rid = str(uuid.uuid4())
    keys = {p: SecretStr("only-this-run-" + p) for p in spec.personal_providers}
    worker.submit(manifest["id"], spec, plan["approval_digest"], rid, "test", provider_keys=keys)
    assert rid in worker._pending_keys
    assert worker.stop(rid)["execution"]["state"] == "cancelled"
    assert not worker._pending_keys
    release.set()
