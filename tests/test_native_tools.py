import copy
import json
import uuid

import pytest
from fastapi.testclient import TestClient
from pydantic import ValidationError
from test_aws_inference import aws as aws
from test_aws_inference import endpoint as aws_endpoint
from test_environments import environment as environment
from test_inference import config, request
from test_inference import wire as wire
from typer.testing import CliRunner

from faraday_compute.api import create_app
from faraday_compute.chat_contract import ChatRequest
from faraday_compute.cli import app
from faraday_compute.environment_models import EnvironmentBenchmark
from faraday_compute.environment_runtime import (
    NATIVE_PROMPT_PREFIX,
    NativeReplaySession,
    ReplayTools,
    act_tool,
    native_action,
    native_rollout_reward,
    protocol_metadata,
)
from faraday_compute.inference import InferenceError, InferenceService
from faraday_compute.inference_models import InferenceSetup


def native_config(wire, **changes):
    return config(
        wire,
        tool_calling="native",
        chat_template_ref="Synthetic fixture, no model template",
        **changes,
    )


def native_request(**changes):
    return request(tools=[act_tool()], **changes)


def payload(message):
    return {
        "model": "fixture-model-v1",
        "choices": [
            {
                "message": message,
                "finish_reason": "tool_calls" if message.get("tool_calls") else "stop",
            }
        ],
        "usage": {"prompt_tokens": 20, "completion_tokens": 10},
    }


def test_native_wire_preserves_ids_usage_budget_and_content_privacy(settings, wire):
    service = InferenceService(settings)
    service.register(native_config(wire))
    call = native_action({"final": "tool-argument-secret-canary"}, "call_1")
    wire["payload"] = payload(call)
    client = TestClient(create_app(settings), headers={"Authorization": f"Bearer {settings.token}"})
    identifier = str(uuid.uuid4())
    first = client.post(
        "/v1/chat/completions",
        json=native_request().model_dump(),
        headers={"Idempotency-Key": identifier},
    )
    assert first.status_code == 200
    result = first.json()
    assert result["choices"][0]["message"] == call
    assert result["usage"]["total_tokens"] == 30
    assert result["faraday"]["response_model"] == "fixture-model-v1"
    messages = [
        native_request().messages[0].wire(),
        call,
        {
            "role": "tool",
            "tool_call_id": "call_1",
            "content": "tool-result-secret-canary",
        },
    ]
    wire["payload"] = payload({"role": "assistant", "content": "response-secret-canary"})
    second = service.complete(native_request(messages=messages))
    assert second["choices"][0]["message"]["content"] == "response-secret-canary"
    sent = wire["requests"][1][1]
    assert sent["messages"] == messages and sent["tools"] == [act_tool()]
    assert sent["tool_choice"] == "auto" and sent["parallel_tool_calls"] is False
    assert service.budgets.get("fixture-budget")["held_usd"] == "0.020000"
    assert (
        client.post(
            "/v1/chat/completions",
            json=native_request().model_dump(),
            headers={"Idempotency-Key": identifier},
        ).status_code
        == 409
    )
    assert len(wire["requests"]) == 2
    for file in settings.data_dir.rglob("*"):
        if file.is_file():
            assert b"secret-canary" not in file.read_bytes()


@pytest.mark.parametrize(
    "mutation",
    [
        "orphan",
        "mismatch",
        "pending",
        "parallel",
        "duplicate-id",
        "undeclared",
        "duplicate-json",
        "nonfinite",
        "array-arguments",
        "bad-id",
        "options-without-tools",
        "huge-schema",
        "non-object-schema",
        "duplicate-tools",
    ],
)
def test_native_input_rejected_before_dispatch(settings, wire, mutation):
    service = InferenceService(settings)
    service.register(native_config(wire))
    call = native_action({"final": "private-canary"}, "call_1")
    result = {"role": "tool", "tool_call_id": "call_1", "content": "observation"}
    body = native_request().model_dump(exclude_none=True)
    body["messages"] += [call, result]
    if mutation == "orphan":
        body["messages"].pop(1)
    elif mutation == "mismatch":
        result["tool_call_id"] = "wrong"
    elif mutation == "pending":
        body["messages"].pop()
    elif mutation == "parallel":
        call["tool_calls"] *= 2
    elif mutation == "duplicate-id":
        body["messages"] += [copy.deepcopy(call), copy.deepcopy(result)]
    elif mutation == "undeclared":
        call["tool_calls"][0]["function"]["name"] = "shell"
    elif mutation in ("duplicate-json", "nonfinite", "array-arguments"):
        call["tool_calls"][0]["function"]["arguments"] = {
            "duplicate-json": '{"action_json":"a","action_json":"b"}',
            "nonfinite": '{"action_json":NaN}',
            "array-arguments": "[]",
        }[mutation]
    elif mutation == "bad-id":
        call["tool_calls"][0]["id"] = "bad id"
    elif mutation == "options-without-tools":
        body["messages"] = body["messages"][:1]
        body.pop("tools")
        body["tool_choice"] = "auto"
    elif mutation == "huge-schema":
        body["tools"][0]["function"]["parameters"]["description"] = "x" * 16001
    elif mutation == "non-object-schema":
        body["tools"][0]["function"]["parameters"]["type"] = "array"
    else:
        body["tools"] *= 2
    client = TestClient(create_app(settings), headers={"Authorization": f"Bearer {settings.token}"})
    response = client.post("/v1/chat/completions", json=body)
    assert response.status_code == 422 and "private-canary" not in response.text
    assert service.requests() == [] and not wire["requests"]


@pytest.mark.parametrize(
    "mutation", ["parallel", "bad-json", "missing-id", "unknown-tool", "reused-id"]
)
def test_invalid_native_response_keeps_hold_and_never_retries(settings, wire, mutation):
    service = InferenceService(settings)
    service.register(native_config(wire))
    call = native_action({"final": "sensitive-provider-canary"}, "call_1")
    chat = native_request()
    if mutation == "parallel":
        call["tool_calls"] *= 2
    elif mutation == "bad-json":
        call["tool_calls"][0]["function"]["arguments"] = '{"private":'
    elif mutation == "missing-id":
        call["tool_calls"][0].pop("id")
    elif mutation == "unknown-tool":
        call["tool_calls"][0]["function"]["name"] = "shell"
    else:
        chat = native_request(
            messages=[
                chat.messages[0].wire(),
                call,
                {
                    "role": "tool",
                    "tool_call_id": "call_1",
                    "content": "recorded",
                },
            ]
        )
    wire["payload"] = payload(call)
    identifier = str(uuid.uuid4())
    with pytest.raises(InferenceError) as error:
        service.complete(chat, identifier)
    assert error.value.status == 502 and "canary" not in str(error.value)
    assert service.request(identifier)["status"] == "failed"
    assert service.request(identifier)["usage"] is None
    assert service.budgets.get("fixture-budget")["held_usd"] == "0.010000"
    assert len(wire["requests"]) == 1


def test_native_capability_and_schema_size_are_preflight_controls(settings, wire):
    service = InferenceService(settings)
    service.register(config(wire))
    with pytest.raises(InferenceError, match="native tool support"):
        service.complete(native_request())
    service.register(native_config(wire, name="small", limits={"max_input_chars": 80}))
    with pytest.raises(InferenceError, match="too long"):
        service.complete(native_request(model="small"))
    assert not wire["requests"] and not service.requests()
    assert native_request().input_characters() > len(native_request().messages[0].content)


def test_native_setup_requires_template_and_preserves_it_for_aws_and_private(wire):
    for endpoint in (
        native_config(wire),
        aws_endpoint(
            tool_calling="native",
            chat_template_ref="Provider-managed template, synthetic test",
        ),
    ):
        body = endpoint.model_dump(exclude_none=True)
        if endpoint.aws:
            body.pop("base_url")
        built = InferenceSetup.model_validate(body).endpoint()
        assert (
            built.tool_calling == "native" and built.chat_template_ref == endpoint.chat_template_ref
        )
        body.pop("chat_template_ref")
        with pytest.raises(ValueError, match="template"):
            InferenceSetup.model_validate(body).endpoint()


def test_aws_private_native_body_is_signed_and_keeps_verified_route(settings, aws):
    service = InferenceService(settings)
    service.register(
        aws_endpoint(
            private=True,
            tool_calling="native",
            chat_template_ref="Synthetic AWS tool contract",
        )
    )
    aws.message = native_action({"final": "fixture"}, "aws_call_1")
    result = service.complete(native_request(model="aws-model"))
    assert result["choices"][0]["message"] == aws.message
    signed, handlers, _ = aws.http[0]
    body = json.loads(signed.data)
    assert body["tools"] == [act_tool()] and body["parallel_tool_calls"] is False
    assert signed.headers["Authorization"].startswith("AWS4-HMAC-SHA256")
    assert any(getattr(h, "address", None) == "10.1.2.3" for h in handlers)
    assert any(c[1] == "describe_vpc_endpoints" for c in aws.calls)


def test_native_http_benchmark_cli_preview_and_report_contract(
    environment, wire, monkeypatch, settings
):
    service, manifest, _, _ = environment
    service.inference.register(native_config(wire, limits={"max_requests": 8}))
    tasks = service.artifacts.tasks(manifest["id"], "dev")

    def respond(body):
        task = next(t for t in tasks if t["input"] in body["messages"][0]["content"])
        index = (len(body["messages"]) - 1) // 2
        actions = [{"tool": c["name"], "arguments": c["arguments"]} for c in task["calls"]]
        actions.append({"final": task["expected"]})
        return payload(native_action(actions[index], f"call_{index}"))

    wire["responder"] = respond
    spec = EnvironmentBenchmark(models=["test-model"], max_cases=2)
    monkeypatch.setenv("FARADAY_DATA_DIR", str(settings.data_dir))
    monkeypatch.setenv("FARADAY_TENANT", settings.tenant)
    preview = CliRunner().invoke(app, ["env", "benchmark", manifest["id"], "--model", "test-model"])
    assert preview.exit_code == 0, preview.output
    assert json.loads(preview.output)["spec"]["protocol"] == "native_tools" and not wire["requests"]
    report = service.run(manifest["id"], spec)
    assert report["summary"][0]["passed"] == 2 and report["responses_received"] == 4
    assert report["plan"]["protocol_contract"] == protocol_metadata()
    assert report["plan"]["model_contracts"]["test-model"]["model_revision"] == "fixture-v1"
    assert report["request_accounting"]["completed"] == 4
    for _, body, _ in wire["requests"]:
        assert body["tools"] == [act_tool()]
        assert body["messages"][0]["content"].startswith(NATIVE_PROMPT_PREFIX)
        if len(body["messages"]) > 1:
            assert body["messages"][-1]["tool_call_id"] == "call_0"
    assert "action_json" not in json.dumps(report)
    assert service.inference.budgets.get("fixture-budget")["held_usd"] == "0.040000"


@pytest.mark.parametrize(
    "mutation",
    ["parallel", "truncated", "wrong-result", "wrong-args", "wrong-final", "coverage-gap"],
)
def test_training_reward_rejects_protocol_failures_and_matches_benchmark(environment, mutation):
    service, manifest, _, _ = environment
    task = service.artifacts.tasks(manifest["id"], "train")[0]
    session = NativeReplaySession(task)
    env = ReplayTools([task])
    assert session.messages[0]["content"] == NATIVE_PROMPT_PREFIX + env.reset(task["id"])
    actions = [{"tool": c["name"], "arguments": c["arguments"]} for c in task["calls"]]
    actions.append({"final": task["expected"]})
    for i, action in enumerate(actions):
        session.step(native_action(action, f"call_{i}"))
    assert session.status == "passed"
    transcript = copy.deepcopy(session.messages[1:])
    for message in transcript:
        for call in message.get("tool_calls", []):
            call["function"]["arguments"] = json.loads(call["function"]["arguments"])
    assert native_rollout_reward(task, transcript) == 1.0
    if mutation == "parallel":
        transcript[0]["tool_calls"] *= 2
    elif mutation == "truncated":
        transcript.pop()
    elif mutation == "wrong-result":
        transcript[1]["content"] = "invented result"
    elif mutation == "wrong-args":
        transcript[0]["tool_calls"][0]["function"]["arguments"] = {"unknown": "field"}
    elif mutation == "wrong-final":
        transcript[-2]["tool_calls"][0]["function"]["arguments"]["action_json"] = (
            '{"final":"wrong"}'
        )
    else:
        transcript[0]["tool_calls"][0]["function"]["arguments"]["action_json"] = (
            '{"tool":"unknown","arguments":{}}'
        )
    assert native_rollout_reward(task, transcript) == 0.0


def test_native_benchmark_text_and_parallel_are_explicit_failures(environment, wire):
    service, manifest, _, _ = environment
    service.inference.register(native_config(wire, limits={"max_requests": 4}))
    wire["payload"] = payload({"role": "assistant", "content": '{"final":"wrong"}'})
    report = service.run(manifest["id"], EnvironmentBenchmark(models=["test-model"], max_cases=1))
    assert report["cases"][0]["status"] == "invalid_tool_call"
    assert report["summary"][0]["passed"] == 0
    malformed = native_action({"final": "wrong"}, "call_1")
    malformed["tool_calls"] *= 2
    wire["payload"] = payload(malformed)
    report = service.run(manifest["id"], EnvironmentBenchmark(models=["test-model"], max_cases=1))
    assert report["status"] == "stopped" and report["request_accounting"]["failed"] == 1


def test_native_plan_blocker_and_legacy_protocol(environment, wire):
    service, manifest, _, _ = environment
    service.inference.register(config(wire, limits={"max_requests": 10}))
    native = service.plan(manifest["id"], EnvironmentBenchmark(models=["test-model"]))
    assert any("native tool support" in b for b in native["blockers"])
    legacy = service.plan(
        manifest["id"], EnvironmentBenchmark(models=["test-model"], protocol="json_actions")
    )
    assert not legacy["blockers"] and legacy["protocol_contract"]["version"] == "workflow-json-v1"
    assert not wire["requests"]


def test_tool_schema_matches_installed_training_adapter():
    pytest.importorskip("transformers")
    from transformers.utils import get_json_schema

    assert get_json_schema(ReplayTools([]).act) == act_tool()
    with pytest.raises(ValidationError):
        ChatRequest(
            model="model", messages=[{"role": "user", "content": "x"}], parallel_tool_calls=True
        )
