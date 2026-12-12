"""Frontier wire contracts against a local server, never a paid provider benchmark."""

import copy
import json
import urllib.request
from dataclasses import replace

import pytest
from test_environments import environment as environment
from test_inference import config, request
from test_inference import wire as wire

from faraday_compute.environment_metrics import measurements
from faraday_compute.environment_models import EnvironmentBenchmark
from faraday_compute.inference import InferenceService
from faraday_compute.inference_budget import ReconcileCharge
from faraday_compute.inference_models import InferenceSetup
from faraday_compute.portability import CompletionSettings, HTTPCompleter
from faraday_compute.providers import ProviderSelection


@pytest.mark.parametrize("provider", ["openai", "anthropic", "gemini", "river"])
def test_frontier_presets_preserve_explicit_settings_and_reject_unsupported_tools(provider):
    selection = ProviderSelection(
        name="frontier", provider=provider, model="explicit-revision", model_revision="reviewed"
    )
    target = selection.target()
    assert target.temperature is None
    assert selection.model_copy(update={"temperature": 0}).target().temperature == 0
    with pytest.raises(ValueError, match="JSON-action"):
        InferenceSetup(
            **selection.model_dump(),
            data_policy_ref="Synthetic only",
            tool_calling="native",
            chat_template_ref="Not a supported continuation contract",
        ).endpoint()
    with pytest.raises(ValueError, match="override"):
        selection.model_copy(update={"base_url": "https://other.example/v1"}).target()
    if provider == "anthropic":
        with pytest.raises(ValueError, match="reasoning"):
            selection.model_copy(update={"reasoning_effort": "high"}).target()
    if provider == "river":
        assert target.api_key_env == "RIVER_API_KEY"
        with pytest.raises(ValueError, match="max_tokens"):
            selection.model_copy(
                update={"completion_limit_parameter": "max_completion_tokens"}
            ).target()


@pytest.mark.parametrize(
    "cached,discount,expected,basis",
    [
        (25, 0.1, 0.0001175, "reported_cache_split"),
        (0, 0.1, 0.00014, "reported_cache_split"),
        (25, 0, 0.000115, "reported_cache_split"),
        (None, 0.1, None, "unknown_cached_usage"),
        (25, None, 0.00014, "all_input_at_standard_rate"),
    ],
)
def test_cache_and_reasoning_costs_do_not_double_count_or_invent_usage(
    wire, settings, cached, discount, expected, basis
):
    wire["usage"] = {
        "prompt_tokens": 100,
        "completion_tokens": 20,
        "completion_tokens_details": {"reasoning_tokens": 5},
    }
    if cached is not None:
        wire["usage"]["prompt_tokens_details"] = {"cached_tokens": cached}
    endpoint = config(wire)
    pricing = endpoint.pricing.model_copy(update={"cached_input_usd_per_million": discount})
    service = InferenceService(settings)
    try:
        service.register(endpoint.model_copy(update={"pricing": pricing}))
        result = service.complete(request())
        assert result["faraday"]["estimated_token_cost_usd"] == expected
        assert result["faraday"]["token_cost_basis"] == basis
        assert result["usage"]["completion_tokens_details"]["reasoning_tokens"] == 5
        assert result["usage"]["completion_tokens"] == 20
        # A price estimate never releases the hold or becomes an invoice charge.
        assert result["faraday"]["budget"]["recorded_charge_usd"] is None
        assert result["faraday"]["budget"]["held_usd"] == "0.010000"
    finally:
        service.close()


@pytest.mark.parametrize("finish", ["stop", "length", "content_filter"])
@pytest.mark.parametrize("engine", ["recorded", "harbor"])
@pytest.mark.parametrize("third", ["gemini", "river"])
def test_frontier_task_benchmark_records_same_tasks_failures_costs_and_provider_identity(
    environment, wire, monkeypatch, finish, engine, third
):
    service, manifest, _, _ = environment
    if engine == "harbor":
        pytest.importorskip("harbor")
    service.settings = replace(service.settings, workflow_engine=engine)
    models = ["openai", "anthropic", third, "custom"]
    destinations = []
    tasks = service.artifacts.tasks(manifest["id"], "dev")[:2]

    def reply(body):
        task = next(t for t in tasks if body["messages"][0]["content"].endswith(t["input"]))
        call = task["calls"][0]
        action = (
            {"tool": call["name"], "arguments": call["arguments"]}
            if len(body["messages"]) == 1
            else {"final": task["expected"]}
        )
        if body["model"] == "custom-revision" and "final" in action:
            action = {"final": "incorrect synthetic answer"}
        return {
            "model": body["model"],
            "id": "synthetic-request",
            "choices": [
                {
                    "message": {"content": json.dumps(action)},
                    "finish_reason": finish if "final" in action else "stop",
                }
            ],
            "usage": {
                "prompt_tokens": 100,
                "completion_tokens": 20,
                "prompt_tokens_details": {"cached_tokens": 25},
                "completion_tokens_details": {"reasoning_tokens": 5},
            },
        }

    wire["responder"] = reply

    def local_wire(self, req):
        destinations.append(req.full_url)
        routed = urllib.request.Request(wire["url"] + "/chat/completions", req.data, req.headers)
        return self.opener.open(routed, timeout=5)

    monkeypatch.setattr(HTTPCompleter, "open_request", local_wire)
    for provider in models:
        setup = InferenceSetup(
            name=provider,
            provider=provider,
            model=provider + "-revision",
            model_revision="synthetic-wire-fixture",
            data_policy_ref="Synthetic test only",
            budget="fixture-budget",
            api_key_env="INFERENCE_TEST_KEY",
            base_url=wire["url"] if provider == "custom" else None,
            reasoning_effort={"openai": "low", "gemini": "low", "river": "none"}.get(provider),
            limits={"max_requests": 20},
            pricing={
                "input_usd_per_million": 1,
                "output_usd_per_million": 2,
                "cached_input_usd_per_million": 0.1,
                "reviewed_on": "2026-12-10",
                "source": "Synthetic fixture rates, not market prices",
            },
        )
        service.inference.register(setup.endpoint())
    spec = EnvironmentBenchmark(models=models, protocol="json_actions", max_cases=2)
    plan = service.plan(manifest["id"], spec)
    assert not plan["blockers"] and not destinations
    assert plan["maximum_model_requests"] == 16
    assert plan["budgets"]["fixture-budget"]["reserved_usd"] == "0.16"
    assert plan["model_contracts"]["openai"]["reasoning_effort"] == "low"
    native = service.plan(manifest["id"], spec.model_copy(update={"protocol": "native_tools"}))
    assert any(issue["code"] == "native_tools" for issue in native["issues"])
    assert not destinations
    report = service.run(manifest["id"], spec)
    assert report["status"] == "completed" and len(destinations) == 16
    if engine == "harbor":
        assert all(case["harbor_verified"] for case in report["cases"])
    rows = report["comparison_metrics"]["rows"]
    estimate = "0.0002350" if finish == "stop" else None
    assert [r["token_estimate"]["usd_per_passed_task"] for r in rows] == [estimate] * 3 + [None]
    assert all(r["model_cost"]["usd_per_passed_task"] is None for r in rows)
    missing = copy.deepcopy(report)
    missing["request_evidence"][0]["estimated_token_cost_usd"] = None
    assert measurements(missing)["rows"][0]["token_estimate"]["usd_per_passed_task"] is None
    assert not measurements(missing)["rows"][0]["token_estimate"]["complete"]
    for model in models:
        assert {c["task_id"] for c in report["cases"] if c["model"] == model} == {
            t["id"] for t in tasks
        }
    for path, body, _ in wire["requests"]:
        assert path == "/v1/chat/completions" and "tools" not in body
        if body["model"] != "custom-revision":
            assert "temperature" not in body
        if body["model"] == "openai-revision":
            assert body["store"] is False and body["reasoning_effort"] == "low"
            assert body["max_completion_tokens"] == 512
        if body["model"] == "river-revision":
            assert body["max_tokens"] == 512 and body["reasoning_effort"] == "none"
            assert "https://api.river.ai/v1/chat/completions" in destinations
    for entry in report["request_evidence"]:
        assert entry["response_model"] == entry["endpoint"] + "-revision"
        assert entry["provider_request_id"] == "fixture-request"
        assert entry["usage"]["completion_tokens_details"]["reasoning_tokens"] == 5
        assert entry["token_cost_basis"] == "reported_cache_split"
        service.inference.budgets.reconcile(
            entry["id"],
            ReconcileCharge(
                charge_usd="0.01", evidence_ref="Synthetic invoice fixture", expected_revision=0
            ),
        )
    rows = service.report(report["id"])["comparison_metrics"]["rows"]
    assert [row["passed"] for row in rows] == [2 if finish == "stop" else 0] * 3 + [0]
    charge = "0.020000" if finish == "stop" else None
    assert [row["model_cost"]["usd_per_passed_task"] for row in rows] == [charge] * 3 + [None]
    assert "credential-secret-canary" not in json.dumps(report)
    # Text comparisons use exactly the same payload configuration.
    target = ProviderSelection(
        name="openai",
        provider="openai",
        model="revision",
        model_revision="revision",
        reasoning_effort="low",
    ).target()
    monkeypatch.setenv("OPENAI_API_KEY", "synthetic-key")
    body = HTTPCompleter(CompletionSettings((target,), 512, 10)).payload(target, [])
    assert body["reasoning_effort"] == "low" and body["store"] is False
