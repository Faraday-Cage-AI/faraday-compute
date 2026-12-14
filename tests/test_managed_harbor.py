"""Managed workflow qualification. A deterministic completion tests the real Harbor job."""

import json
import runpy
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace

import pytest

from faraday_compute import harbor_bridge
from faraday_compute.environment_demo import example
from faraday_compute.environment_models import EnvironmentSpec
from faraday_compute.environment_service import EnvironmentService
from faraday_compute.managed_harbor import HarborGate, check_allowance
from faraday_compute.managed_models import ManagedRunOptions
from faraday_compute.store import Conflict
from faraday_compute.workflow_policy import demonstrations


def test_budget_counts_the_whole_path_and_disallows_partial_tests():
    tasks = [{"metric": "exact_match", "calls": [1, 2]}]
    with pytest.raises(Conflict, match="3 evaluation requests"):
        check_allowance(tasks, {"metric": "exact_match", "max_samples": 2})
    with pytest.raises(Conflict, match="metric"):
        check_allowance(tasks, {"metric": "contains", "max_samples": 3})
    check_allowance(tasks, {"metric": "exact_match", "max_samples": 3})
    with pytest.raises(ValueError, match="provenance"):
        ManagedRunOptions(
            name="policy", dataset="a" * 64, method="grpo_env", feedback_origin="human"
        )


@pytest.mark.skipif(not harbor_bridge.runtime_available(), reason="requires pinned Harbor")
def test_managed_gate_verifies_held_out_actions_with_real_harbor(settings):
    service = EnvironmentService(replace(settings, workflow_engine="harbor"))
    try:
        source = service.create(*example(settings.tenant))
        tasks = service.artifacts.tasks(source["id"], "test")
        answers = {json.dumps(messages): answer for messages, answer in demonstrations(tasks)}
        # Deliberately fail a real trial and require the release to be withheld.
        answers[next(iter(answers))] = '{"final":"skipped tools"}'
        calls = []

        def complete(body):
            calls.append(1)
            return {
                "choices": [
                    {
                        "message": {
                            "role": "assistant",
                            "content": answers[json.dumps(body["messages"])],
                        }
                    }
                ]
            }

        run = {
            "id": "c" * 32,
            "source": {"id": source["id"]},
            "request": {
                "evaluation": {"max_samples": 100, "min_score": 1, "metric": "exact_match"}
            },
            "result": {"lease_expires_at": time.time() + 120},
        }
        gate = HarborGate(service, run, source["files"]["test.tasks.jsonl"], complete, lambda: None)
        receipt = gate.evaluate()
        assert receipt["execution_contract"]["engine"] == "harbor"
        assert receipt["passed"] == len(tasks) - 1
        assert receipt["model_requests"] == len(calls) == 2 * len(tasks) - 1
        assert not receipt["gate_passed"]
        assert all(case.row["harbor_verified"] for case in gate.cases.values())
    finally:
        service.inference.close()


@pytest.fixture
def order_gate(settings):
    service = EnvironmentService(replace(settings, workflow_engine="harbor"))
    try:
        data = runpy.run_path("scripts/harbor_orders.py")["orders"](settings.tenant, "review")
        source = service.create(EnvironmentSpec.model_validate(data["spec"]), data["content"])
        run = {
            "id": "c" * 32,
            "source": {"id": source["id"]},
            "request": {"evaluation": {"max_samples": 74, "min_score": 1, "metric": "exact_match"}},
            "result": {"lease_expires_at": time.time() + 120},
        }
        yield service, run, source["files"]["test.tasks.jsonl"]
    finally:
        service.inference.close()


@pytest.mark.skipif(not harbor_bridge.runtime_available(), reason="requires pinned Harbor")
def test_managed_gate_batches_independent_trials_and_accounts_for_every_step(order_gate):
    widths = []

    def complete(body):
        rows = body if isinstance(body, list) else [body]
        widths.append(len(rows))
        replies = [
            {
                "choices": [
                    {
                        "message": {
                            "role": "assistant",
                            "content": answers[json.dumps(row["messages"])],
                        }
                    }
                ],
                "usage": {"prompt_tokens": 10, "completion_tokens": 2},
            }
            for row in rows
        ]
        return replies if isinstance(body, list) else replies[0]

    gate = HarborGate(*order_gate, complete, lambda: None, batch_size=10)
    answers = {json.dumps(messages): answer for messages, answer in demonstrations(gate.tasks)}
    report = gate.evaluate()
    assert report["passed"] == report["total"] == 37
    assert report["model_requests"] == sum(widths) == 74
    assert report["tokens"] == {"prompt": 740, "completion": 148}
    assert report["endpoint_invocations"] == len(widths) < 74
    assert gate.spec.concurrency == 8
    assert 1 < report["max_batch_used"] == max(widths) <= 8
    assert all(case.row["harbor_verified"] for case in gate.cases.values())


@pytest.mark.parametrize("fault", ["incomplete", "revoked", "expired", "allowance"])
def test_failed_group_wakes_all_waiters_and_never_retries(order_gate, fault, monkeypatch):
    monkeypatch.setattr(harbor_bridge, "runtime_available", lambda: True)
    calls = []

    def authorize():
        if fault == "revoked":
            raise Conflict("Test access revoked")

    def complete(group):
        calls.append(group)
        return []

    gate = HarborGate(*order_gate, complete, authorize, batch_size=2)
    gate.batch_wait_seconds = 1
    if fault == "expired":
        gate.spec.deadline_seconds = 0
    if fault == "allowance":
        gate.evaluation["max_samples"] = 1
    with ThreadPoolExecutor(max_workers=2) as pool:
        pending = [pool.submit(gate.request, {"messages": []}) for _ in range(2)]
        for result in pending:
            with pytest.raises(ValueError if fault == "incomplete" else Conflict):
                result.result(timeout=3)
    with pytest.raises(Conflict, match="already failed"):
        gate.request({"messages": []})
    assert [len(group) for group in calls] == ([2] if fault == "incomplete" else [])


def test_workflow_cli_offline_check_and_upload_guards(tmp_path):
    from types import SimpleNamespace

    import httpx

    script = runpy.run_path("examples/managed_lora.py")
    data = runpy.run_path("scripts/harbor_orders.py")["orders"]("demo", "review")
    raw = {**data["spec"], "content": data["content"]}
    path = tmp_path / "orders.json"
    path.write_text(json.dumps(raw))
    payload, summary = script["check_workflow"](path)
    assert payload == path.read_bytes()
    assert summary["test_request_limit_needed"] == 2 * summary["tasks"]["test"]
    assert "ord-0000" not in str(summary)
    uploads = []

    def route(request):
        if request.url.path == "/v1/managed-runs/catalog":
            return httpx.Response(
                200, json={"available": True, "synthetic_only": True, "project": "review"}
            )
        if request.url.path == "/v1/data/workspace":
            return httpx.Response(200, json={"tenant": "demo"})
        assert request.url.path == "/v1/environments/imports"
        uploads.append(request.content)
        return httpx.Response(201, json={"id": "a" * 64})

    args = SimpleNamespace(action="import-workflow", file=path)
    with httpx.Client(
        base_url="https://example.test", transport=httpx.MockTransport(route)
    ) as client:
        result = script["execute"](client, args)
        assert not result["training_started"] and uploads == [payload]
        for change, pattern in [
            ({"evidence_kind": "customer"}, "Synthetic-only"),
            ({"policy": {**raw["policy"], "tenant": "wrong"}}, "Tenant mismatch"),
            ({"policy": {**raw["policy"], "project": "wrong"}}, "project differs"),
            ({"content": "secret-invalid-order"}, "line 1"),
        ]:
            path.write_text(json.dumps(raw | change))
            with pytest.raises(script["SessionError"], match=pattern) as error:
                script["execute"](client, args)
            assert "secret-invalid-order" not in str(error.value)
        assert uploads == [payload]
