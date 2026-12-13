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
