"""Managed workflow qualification. A deterministic completion tests the real Harbor job."""

import json
import time
from dataclasses import replace

import pytest

from faraday_compute import harbor_bridge
from faraday_compute.environment_demo import example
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


def test_workflow_cli_offline_check_and_upload_guards(tmp_path):
    import runpy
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
