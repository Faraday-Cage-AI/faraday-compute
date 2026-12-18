"""Real Harbor jobs, real loopback HTTP and the existing persistent cost/trace controls."""

import json
import socket
import struct
import subprocess
import time
from dataclasses import replace
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from threading import Event, Thread
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient
from test_comparison_traces import approval, captured_endpoint
from test_environments import benchmark as benchmark
from test_environments import environment as environment
from test_harbor_bridge import runtime
from test_trace_environments import build_request
from test_trace_environments import inbox as inbox
from test_traces import withdraw
from typer.testing import CliRunner

from faraday_compute import harbor_channel
from faraday_compute.api import create_app
from faraday_compute.cli import app
from faraday_compute.config import Settings
from faraday_compute.environment_checks import ComparisonBlocked
from faraday_compute.environment_execution import ComparisonExecution
from faraday_compute.environment_models import EnvironmentBenchmark
from faraday_compute.environment_runs import ComparisonRuns
from faraday_compute.environment_runtime import native_action
from faraday_compute.harbor_bridge import HARBOR_VERSION
from faraday_compute.harbor_rollouts import ADAPTER_VERSION, Dispatch
from faraday_compute.inference_budget import BudgetState, InferenceBudget
from faraday_compute.inference_models import InferenceEndpoint
from faraday_compute.store import Conflict
from faraday_compute.traces import TraceService


@pytest.fixture
def model_server(environment, monkeypatch):
    runtime()
    service, manifest, _, _ = environment
    from faraday_compute.portability import HTTPCompleter

    monkeypatch.setattr("faraday_compute.inference.HTTPCompleter", HTTPCompleter)
    monkeypatch.setenv("ENV_TEST_KEY", "synthetic-key")
    service.settings = replace(service.settings, workflow_engine="harbor")
    service.inference.budgets.create(
        InferenceBudget(
            name="workflow",
            project="workflow",
            max_usd="2",
            reserve_per_request_usd="0.1",
            approval_ref="Synthetic loopback only",
        )
    )
    tasks = [
        task for split in ("dev", "test") for task in service.artifacts.tasks(manifest["id"], split)
    ]
    state = {"calls": [], "behavior": "normal", "entered": Event(), "release": Event()}

    class Provider(BaseHTTPRequestHandler):
        def log_message(self, *_):
            pass

        def do_POST(self):
            body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            assert self.headers["Authorization"] == "Bearer synthetic-key"
            messages = body["messages"]
            task = next(t for t in tasks if t["input"] in messages[0]["content"])
            state["calls"].append(body)
            if state["behavior"] == "pause":
                state["entered"].set()
                assert state["release"].wait(20)
            step = (len(messages) - 1) // 2
            if step < len(task["calls"]):
                call = task["calls"][step]
                action = {"tool": call["name"], "arguments": call["arguments"]}
            else:
                action = {
                    "final": task["expected"] if body["model"] == "baseline" else "wrong answer"
                }
            if state["behavior"] == "gap":
                action = {"tool": "not-recorded", "arguments": {}}
            response = (
                native_action(action, f"call-{step}")
                if "tools" in body
                else {"role": "assistant", "content": json.dumps(action)}
            )
            if state["behavior"] == "direct":
                assert messages == [{"role": "user", "content": task["input"]}]
                assert "tools" not in body
                response["content"] = task["expected"] if body["model"] == "baseline" else "wrong"
            if state["behavior"] == "search":
                assert len(messages) == 1 and "tools" not in body
                response["content"] = (
                    task["expected"]
                    if messages[0]["content"].startswith("Return only")
                    else "wrong"
                )
            payload = {
                "choices": [
                    {
                        "message": response,
                        "finish_reason": "tool_calls" if "tools" in body else "stop",
                    }
                ],
                "usage": {"prompt_tokens": 10, "completion_tokens": 5},
            }
            content = json.dumps(payload).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(content)))
            self.end_headers()
            self.wfile.write(content)

    server = ThreadingHTTPServer(("127.0.0.1", 0), Provider)
    thread = Thread(target=server.serve_forever, daemon=True)
    thread.start()
    for name in ("baseline", "candidate"):
        config = dict(
            name=name,
            budget="workflow",
            provider="custom",
            api_key_env="ENV_TEST_KEY",
            model_revision="fixture-v1",
            data_policy_ref="Synthetic loopback only",
            limits={"max_requests": 100, "max_concurrency": 2},
            model=name,
            base_url=f"http://127.0.0.1:{server.server_port}/v1",
            tool_calling="native",
            chat_template_ref="synthetic-fixture-v1",
        )
        service.inference.register(InferenceEndpoint.model_validate(config))
    try:
        yield service, manifest, state
    finally:
        state["release"].set()
        service.inference.close()
        server.shutdown()
        server.server_close()
        thread.join(3)


def choices(**updates):
    return EnvironmentBenchmark.model_validate(
        {"models": ["baseline", "candidate"], "max_cases": 2} | updates
    )


def test_direct_answers_in_harbor_use_raw_inputs_and_verify_grades(model_server):
    from faraday_compute.environment_models import EnvironmentSpec
    from faraday_compute.source_data import jsonl

    service, manifest, state = model_server
    spec = choices(protocol="direct_answer", split="test")
    with pytest.raises(Conflict, match="tool protocol"):
        service.plan(manifest["id"], spec)
    rows = [
        dict(t, calls=[])
        for split in ("train", "dev", "test")
        for t in service.artifacts.tasks(manifest["id"], split)
    ]
    clean = service.create(EnvironmentSpec.model_validate(manifest["spec"]), jsonl(rows).decode())
    state["behavior"] = "direct"
    plan = service.plan(clean["id"], spec)
    assert plan["protocol_contract"]["version"] == "direct-answer-v1"
    assert not state["calls"]
    report = service.run(clean["id"], spec)
    assert report["status"] == "completed", report
    assert [row["passed"] for row in report["summary"]] == [2, 0]
    assert all(row["harbor_verified"] for row in report["cases"])
    assert len(state["calls"]) == len(report["request_ids"]) == 4


def test_harbor_verifies_prompt_rounds_before_early_stop(model_server):
    from faraday_compute.environment_models import EnvironmentSpec
    from faraday_compute.source_data import jsonl

    service, manifest, state = model_server
    rows = [
        dict(task, calls=[])
        for split in ("train", "dev", "test")
        for task in service.artifacts.tasks(manifest["id"], split)
    ]
    clean = service.create(EnvironmentSpec.model_validate(manifest["spec"]), jsonl(rows).decode())
    state["behavior"] = "search"
    spec = choices(models=["baseline"], protocol="direct_answer", prompt_search=True)
    report = service.run(clean["id"], spec)
    assert report["status"] == "completed", report
    assert report["prompt_search"]["selected"] == "concise"
    assert [row["passed"] for row in report["prompt_search"]["rounds"]] == [0, 2]
    assert all(row["harbor_verified"] for row in report["cases"])
    assert len(state["calls"]) == len(report["request_ids"]) == 4
    assert report["plan"]["maximum_model_requests"] == 6


def test_configured_harbor_never_falls_back_or_starts_without_runtime(benchmark, monkeypatch):
    service, manifest, calls, _ = benchmark
    service.settings = replace(service.settings, workflow_engine="harbor")
    monkeypatch.setattr("faraday_compute.harbor_bridge.runtime_available", lambda: False)
    with pytest.raises(ComparisonBlocked) as error:
        service.run(manifest["id"], choices(protocol="json_actions"))
    assert error.value.issues[0]["code"] == "workflow_runtime_unavailable"
    assert not calls and not service.reports()
    monkeypatch.setenv("FARADAY_WORKFLOW_ENGINE", "unreviewed-plugin")
    with pytest.raises(ValueError, match="recorded or harbor"):
        Settings.from_env()


@pytest.mark.parametrize(
    "worker_request",
    [
        {"model": "unapproved", "task_id": "selected", "step": 1},
        {"model": "baseline", "task_id": "train-task", "step": 1},
        {"model": "baseline", "task_id": "selected", "step": True},
        {"model": "baseline", "task_id": "selected", "step": 2},
        {"model": "baseline", "task_id": "selected", "step": 1, "messages": []},
    ],
)
def test_dispatch_rejects_unapproved_worker_requests(benchmark, worker_request):
    service, manifest, calls, _ = benchmark
    spec = choices(protocol="json_actions")
    tasks = service.artifacts.tasks(manifest["id"], "dev")[:2]
    report = service.new_report(service.plan(manifest["id"], spec))
    service._insert_report(report)
    dispatch = Dispatch(ComparisonExecution(service, spec, tasks, manifest, report, None))
    if worker_request["task_id"] == "selected":
        worker_request = worker_request | {"task_id": tasks[0]["id"]}
    with pytest.raises(ValueError):
        dispatch(worker_request)
    assert not calls and not report["request_ids"]


@pytest.mark.parametrize("protocol,split", [("native_tools", "dev"), ("json_actions", "test")])
def test_real_model_rollouts_keep_costs_scope_and_correctness(
    model_server, monkeypatch, protocol, split
):
    service, manifest, state = model_server
    original = subprocess.Popen
    save = service._save
    roots = []
    monkeypatch.setenv("OPENAI_API_KEY", "must-not-reach-worker")

    def inspect_worker(args, **kwargs):
        roots.append(Path(args[-2]))
        assert "ENV_TEST_KEY" not in kwargs["env"] and "OPENAI_API_KEY" not in kwargs["env"]
        assert "FARADAY_API_TOKEN" not in kwargs["env"]
        assert kwargs["env"]["HARBOR_TELEMETRY"] == "off" and not kwargs.get("shell")
        assert kwargs["env"]["LITELLM_LOCAL_MODEL_COST_MAP"] == "True"
        return original(args, **kwargs)

    monkeypatch.setattr(subprocess, "Popen", inspect_worker)

    def never_publish_unverified_pass(report, db=None):
        assert all(
            not row["passed"] or row.get("harbor_verified") is True for row in report["cases"]
        )
        return save(report, db)

    monkeypatch.setattr(service, "_save", never_publish_unverified_pass)
    spec = choices(protocol=protocol, split=split)
    plan = service.plan(manifest["id"], spec)
    assert plan["execution_contract"]["engine"] == "harbor" and not state["calls"]
    report = service.run(manifest["id"], spec)
    assert report["status"] == "completed", report
    assert [(row["model"], row["passed"]) for row in report["summary"]] == [
        ("baseline", 2),
        ("candidate", 0),
    ]
    assert len(state["calls"]) == len(report["request_ids"]) == 8
    assert report["request_accounting"]["completed"] == 8
    assert report["request_costs"]["held_usd"] == "0.800000"
    assert report["request_costs"]["awaiting_charge_review"] == 8
    selected = {task["id"] for task in service.artifacts.tasks(manifest["id"], split)[:2]}
    assert {row["task_id"] for row in report["cases"]} == selected
    assert all(row["harbor_verified"] for row in report["cases"])
    assert all(not path.exists() for path in roots)
    assert not any(
        f'"{key}":' in json.dumps(report)
        for key in ("messages", "expected", "arguments", "input", "result")
    )
    with pytest.raises(Conflict):
        service.run(manifest["id"], spec, report["id"])
    assert len(state["calls"]) == 8


def test_real_harbor_coverage_gaps_are_not_passes(model_server):
    service, manifest, state = model_server
    state["behavior"] = "gap"
    report = service.run(manifest["id"], choices(models=["baseline"], max_cases=1))
    assert report["status"] == "completed", report
    assert report["cases"][0]["status"] == "out_of_coverage"
    assert report["cases"][0]["harbor_verified"] and not report["cases"][0]["passed"]
    assert report["summary"][0]["coverage_gaps"] == 1
    assert len(state["calls"]) == 1


def wait_report(client, identifier):
    deadline = time.monotonic() + 20
    while time.monotonic() < deadline:
        report = client.get(f"/v1/environments/reports/{identifier}").json()
        if report["execution"]["state"] not in {"queued", "running", "stopping"}:
            return report
        time.sleep(0.025)
    pytest.fail("Harbor comparison did not reach a terminal state")


@pytest.mark.parametrize("action", ["stop", "withdraw", "budget-pause"])
def test_managed_api_stop_and_withdrawal_block_next_model_call(model_server, inbox, action):
    service, _, state = model_server
    traces, builder, records, selection = inbox
    manifest = builder.build(build_request(selection, builder.preview(selection)))
    state["behavior"] = "pause"
    settings = service.settings
    headers = {"Authorization": "Bearer " + settings.token}
    path = f"/v1/environments/{manifest['id']}"
    with TestClient(create_app(settings), headers=headers) as api:
        spec = choices(models=["baseline"], max_cases=2).model_dump(mode="json")
        plan = api.post(path + "/benchmark-plan", json=spec)
        assert plan.status_code == 200 and plan.json()["execution_contract"]["engine"] == "harbor"
        run_id = str(uuid4())
        body = spec | {"approved": True, "approved_plan": plan.json()["approval_digest"]}
        submitted = api.post(path + "/runs", json=body, headers={"Idempotency-Key": run_id})
        assert submitted.status_code == 202
        try:
            assert state["entered"].wait(20), service.report(run_id)
            if action == "stop":
                assert api.post(f"/v1/environments/reports/{run_id}/stop").status_code == 200
            elif action == "withdraw":
                record = traces.get(records[0]["id"])
                traces.revoke(record["id"], withdraw(record))
            else:
                service.inference.budgets.set_state(
                    "workflow", BudgetState(enabled=False, reason="Pause synthetic allowance")
                )
        finally:
            state["release"].set()
        report = wait_report(api, run_id)
        assert report["status"] == ("cancelled" if action == "stop" else "stopped"), report
        assert (
            report["stop_reason"]
            == {
                "stop": "stop_requested",
                "withdraw": "source_permission_blocked",
                "budget-pause": "model_request_failed_or_blocked",
            }[action]
        )
        assert len(state["calls"]) == report["responses_received"] == 1
        assert report["request_costs"]["held_usd"] == "0.100000"
        assert report["summary"][0]["passed"] == 0
        duplicate = api.post(path + "/runs", json=body, headers={"Idempotency-Key": run_id})
        assert duplicate.status_code == 409
        assert duplicate.json()["comparison_admission"]["state"] == "existing"
        assert len(state["calls"]) == 1


@pytest.mark.parametrize("load", [False, True])
def test_model_rollouts_preserve_trace_lineage_and_prevent_evaluation_leakage(model_server, load):
    service, manifest, state = model_server
    captured_endpoint(service, manifest)
    options = (
        dict(max_cases=2, concurrency=2, repetitions=2, warmup_cases=1)
        if load
        else dict(max_cases=1)
    )
    report = service.run(manifest["id"], choices(models=["captured"], split="test", **options))
    expected_requests = 10 if load else 2
    assert report["status"] == "completed", report
    assert len(state["calls"]) == expected_requests
    assert service.inference.traces.client.flush(3)
    traces = TraceService(service.settings)
    records = traces.list()["items"]
    assert len(records) == expected_requests
    for item in records:
        record = traces.get(item["id"])
        assert record["comparison"]["run_id"] == report["id"]
        assert record["comparison"]["split"] == "test"
        assert not record["comparison"]["training_allowed"]
        with pytest.raises(Conflict, match="[Cc]omparison"):
            traces.review(record["id"], approval(record))
    refreshed = service.report(report["id"])
    assert all(row["captured_trace"] for row in refreshed["request_evidence"])
    assert len(state["calls"]) == expected_requests


def test_runtime_contract_changes_require_fresh_approval(model_server):
    service, manifest, state = model_server
    spec = choices(max_cases=1)
    service.settings = replace(service.settings, workflow_engine="recorded")
    previous = service.new_report(service.plan(manifest["id"], spec))
    service.settings = replace(service.settings, workflow_engine="harbor")
    with pytest.raises(ComparisonBlocked) as error:
        service.run(manifest["id"], spec, prepared=previous)
    assert error.value.issues[0]["code"] == "choices_changed"
    assert not state["calls"]


def test_worker_crash_keeps_paid_request_evidence_without_retry(model_server, monkeypatch):
    service, manifest, state = model_server
    original_popen = subprocess.Popen
    original_complete = service.inference.complete
    process = None
    roots = []

    def start(args, **kwargs):
        nonlocal process
        roots.append(Path(args[-2]))
        process = original_popen(args, **kwargs)
        return process

    def complete(*args, **kwargs):
        result = original_complete(*args, **kwargs)
        process.kill()
        process.wait(timeout=3)
        return result

    monkeypatch.setattr(subprocess, "Popen", start)
    monkeypatch.setattr(service.inference, "complete", complete)
    report = service.run(manifest["id"], choices(models=["baseline"], max_cases=1))
    assert report["status"] == "stopped" and report["stop_reason"] == "workflow_runtime_failed"
    assert report["cases"][0]["status"] == "verification_incomplete"
    assert len(state["calls"]) == 1 and report["request_accounting"]["completed"] == 1
    assert report["request_costs"]["held_usd"] == "0.100000"
    assert not report["cases"][0]["passed"] and not report["cases"][0]["harbor_verified"]
    assert all(not path.exists() for path in roots)


def test_worker_cannot_repeat_steps_or_restart_finished_cases(benchmark):
    service, manifest, calls, _ = benchmark
    spec = choices(protocol="json_actions", models=["baseline"], max_cases=1)
    task = service.artifacts.tasks(manifest["id"], "dev")[0]
    report = service.new_report(service.plan(manifest["id"], spec))
    service._insert_report(report)
    dispatch = Dispatch(ComparisonExecution(service, spec, [task], manifest, report, None))
    request = {"model": "baseline", "task_id": task["id"], "step": 1}
    dispatch(request)
    with pytest.raises(ValueError):
        dispatch(request)
    assert len(calls) == 1
    dispatch(request | {"step": 2})
    for step in (1, 2, 3):
        with pytest.raises(ValueError):
            dispatch(request | {"step": step})
    assert len(calls) == 2
    assert not report["cases"][0]["passed"]


@pytest.mark.parametrize("mutation", ["missing", "duplicate", "reward", "exception", "wrong-task"])
def test_incomplete_or_mismatched_verifier_results_never_publish_pass(benchmark, mutation):
    service, manifest, calls, _ = benchmark
    spec = choices(protocol="json_actions", models=["baseline"], max_cases=1)
    task = service.artifacts.tasks(manifest["id"], "dev")[0]
    report = service.new_report(service.plan(manifest["id"], spec))
    service._insert_report(report)
    dispatch = Dispatch(ComparisonExecution(service, spec, [task], manifest, report, None))
    for step in (1, 2):
        dispatch({"model": "baseline", "task_id": task["id"], "step": step})
    saved = service.report(report["id"])
    assert saved["cases"][0]["status"] == "awaiting_verification"
    assert saved["summary"][0]["passed"] == saved["summary"][0]["completed_cases"] == 0
    trial = {"model": "baseline", "task_id": task["id"], "error": False, "reward": 1.0}
    trials = [trial]
    if mutation == "missing":
        trials = []
    elif mutation == "duplicate":
        trials *= 2
    elif mutation == "reward":
        trial["reward"] = 0
    elif mutation == "exception":
        trial["error"] = True
    else:
        trial["task_id"] = "not-approved"
    with pytest.raises(ValueError):
        dispatch.verify(
            {"harbor_version": HARBOR_VERSION, "adapter": ADAPTER_VERSION, "trials": trials}
        )
    assert not service.report(report["id"])["cases"][0]["passed"]
    assert len(calls) == 2


def test_managed_api_and_cli_resume_same_verified_report_without_resubmission(
    model_server, monkeypatch
):
    service, manifest, state = model_server
    settings = service.settings
    monkeypatch.setenv("FARADAY_WORKFLOW_ENGINE", "harbor")
    monkeypatch.setenv("FARADAY_DATA_DIR", str(settings.data_dir))
    monkeypatch.setenv("FARADAY_TENANT", settings.tenant)
    preview = CliRunner().invoke(
        app, ["env", "benchmark", manifest["id"], "--model", "baseline", "--max-cases", "1"]
    )
    assert preview.exit_code == 0, preview.output
    assert json.loads(preview.output)["execution_contract"]["engine"] == "harbor"
    assert not state["calls"]
    headers = {"Authorization": "Bearer " + settings.token}
    run_id = str(uuid4())
    body = json.loads(preview.output)["spec"] | {
        "approved": True,
        "approved_plan": json.loads(preview.output)["approval_digest"],
    }
    path = f"/v1/environments/{manifest['id']}/runs"
    with TestClient(create_app(settings), headers=headers) as api:
        assert api.post(path, json=body, headers={"Idempotency-Key": run_id}).status_code == 202
        report = wait_report(api, run_id)
        assert report["status"] == "completed" and report["summary"][0]["passed"] == 1, report
        assert report["cases"][0]["harbor_verified"]
    with TestClient(create_app(settings), headers=headers) as restarted:
        saved = restarted.get(f"/v1/environments/reports/{run_id}").json()
        assert saved["status"] == "completed" and saved["cases"] == report["cases"]
        assert (
            restarted.post(path, json=body, headers={"Idempotency-Key": run_id}).status_code == 409
        )
    assert len(state["calls"]) == 2


def test_worker_channel_rejects_oversized_or_truncated_frames():
    left, right = socket.socketpair()
    with left, right:
        left.sendall(struct.pack("!I", harbor_channel.MAX_FRAME + 1))
        with pytest.raises(ValueError, match="limit"):
            harbor_channel.receive(right)
    left, right = socket.socketpair()
    with left, right:
        left.sendall(struct.pack("!I", 4) + b"{")
        left.shutdown(socket.SHUT_WR)
        with pytest.raises(EOFError):
            harbor_channel.receive(right)


def test_restart_interrupts_unverified_results_without_repeating_paid_work(benchmark):
    service, manifest, calls, _ = benchmark
    old = ComparisonRuns(service)
    spec = choices(protocol="json_actions", models=["baseline"], max_cases=1)
    task = service.artifacts.tasks(manifest["id"], "dev")[0]
    report = service.new_report(service.plan(manifest["id"], spec))
    service._insert_report(report)
    dispatch = Dispatch(ComparisonExecution(service, spec, [task], manifest, report, None))
    for step in (1, 2):
        dispatch({"model": "baseline", "task_id": task["id"], "step": step})
    with service.store.connection() as db:
        db.execute(
            "INSERT INTO environment_runs VALUES(?,?,?,?)",
            (
                report["id"],
                "running",
                old.owner,
                json.dumps(
                    {
                        "events": [],
                        "submitted_by": "test",
                        "finished_at": None,
                        "stop_requested_at": None,
                    }
                ),
            ),
        )
    replacement = ComparisonRuns(service)
    replacement.start()
    try:
        saved = service.report(report["id"])
        assert saved["status"] == saved["cases"][0]["status"] == "interrupted"
        assert not saved["cases"][0]["passed"] and not saved["cases"][0]["harbor_verified"]
        assert saved["summary"][0]["completed_cases"] == 0
        assert saved["request_costs"]["held_usd"] == "0.200000"
        assert len(calls) == saved["request_accounting"]["completed"] == 2
    finally:
        replacement.close()
