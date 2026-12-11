import copy
import io
import json
from types import SimpleNamespace

import pytest
from pydantic import ValidationError

from faraday_compute.aws_inference import (
    AwsCompleter,
    AwsConnection,
    AwsFailure,
    access_plan,
    aws_request_url,
)
from faraday_compute.bedrock_converse import parse_response, payload, profile_access
from faraday_compute.inference import InferenceError, InferenceService
from faraday_compute.inference_budget import InferenceBudget
from faraday_compute.inference_models import ChatRequest, InferenceSetup
from faraday_compute.portability import CompletionSettings

MODEL = "anthropic.claude-sonnet-4-6"
ACCOUNT = "123456789012"
REGIONS = ["us-east-1", "us-east-2", "us-west-2"]


def endpoint(profile=True):
    config = {"region": "us-east-1", "account_id": ACCOUNT, "bedrock_api": "converse"}
    if profile:
        config["inference_profile"] = {"identifier": "us." + MODEL, "destination_regions": REGIONS}
    return InferenceSetup(
        name="claude",
        provider="bedrock",
        model=MODEL,
        model_revision=MODEL,
        data_policy_ref="Synthetic qualification only",
        aws=config,
        budget="pilot",
        pricing={
            "input_usd_per_million": 3.3,
            "output_usd_per_million": 16.5,
            "cached_input_usd_per_million": 0.33,
            "reviewed_on": "2026-12-11",
            "source": "Fixture",
        },
    ).endpoint()


def profile():
    return {
        "inferenceProfileId": "us." + MODEL,
        "inferenceProfileArn": f"arn:aws:bedrock:us-east-1:{ACCOUNT}:inference-profile/us.{MODEL}",
        "type": "SYSTEM_DEFINED",
        "status": "ACTIVE",
        "models": [{"modelArn": f"arn:aws:bedrock:{r}::foundation-model/{MODEL}"} for r in REGIONS],
    }


def connection(target, response):
    client = SimpleNamespace(
        close=lambda: None, get_inference_profile=lambda **kw: copy.deepcopy(response)
    )
    return SimpleNamespace(endpoint=target, aws=target.aws, client=lambda service: client)


def response(**changes):
    return {
        "output": {"message": {"role": "assistant", "content": [{"text": "READY"}]}},
        "stopReason": "end_turn",
        "usage": {"inputTokens": 10, "outputTokens": 3},
        **changes,
    }


def test_profile_requires_review_and_blocks_route_drift():
    target = endpoint()
    result = profile_access(connection(target, profile()))
    assert result["status"] == "review_required"
    target.aws.inference_profile.reviewed_sha256 = result["profile_sha256"]
    assert profile_access(connection(target, profile()))["status"] == "available"
    changed = profile()
    changed["models"].append({"modelArn": f"arn:aws:bedrock:eu-west-1::foundation-model/{MODEL}"})
    with pytest.raises(AwsFailure, match="routing"):
        profile_access(connection(target, changed))
    assert result["destination_regions"] == sorted(REGIONS)


@pytest.mark.parametrize(
    "change",
    [
        {"status": "INACTIVE"},
        {"type": "APPLICATION"},
        {"inferenceProfileId": "global." + MODEL},
        {
            "inferenceProfileArn": (
                f"arn:aws:bedrock:us-east-1:999999999999:inference-profile/us.{MODEL}"
            )
        },
        {
            "models": [
                {"modelArn": "arn:aws:bedrock:us-east-1::foundation-model/openai.gpt-oss-20b"}
            ]
        },
    ],
)
def test_wrong_profile_fails_closed(change):
    with pytest.raises(AwsFailure):
        profile_access(connection(endpoint(), {**profile(), **change}))


def test_payload_keeps_system_and_generation_limit():
    target = endpoint()
    value = payload(
        target,
        [
            {"role": "system", "content": "Rules"},
            {"role": "user", "content": "First"},
            {"role": "user", "content": "Second"},
        ],
        256,
    )
    assert value == {
        "system": [{"text": "Rules"}],
        "messages": [{"role": "user", "content": [{"text": "First"}, {"text": "Second"}]}],
        "inferenceConfig": {"maxTokens": 256, "temperature": 0.0},
    }
    assert (
        aws_request_url(target)
        == f"https://bedrock-runtime.us-east-1.amazonaws.com/model/us.{MODEL}/converse"
    )
    assert aws_request_url(endpoint(False)).endswith("/model/" + MODEL + "/converse")


def test_normalized_usage_preserves_cached_cost_and_unknown_model():
    value = response(usage={"inputTokens": 10, "outputTokens": 3, "cacheReadInputTokens": 5})
    result = parse_response(value, "request-id")
    assert result.prompt_tokens == 15 and result.cached_prompt_tokens == 5
    assert result.completion_tokens == 3 and result.usage_reported
    assert result.text == "READY" and result.finish_reason == "stop"
    assert result.response_model is None
    assert parse_response(response(usage={}), None).usage_reported is False
    assert parse_response(response(stopReason="max_tokens"), None).finish_reason == "length"


@pytest.mark.parametrize(
    "usage",
    [
        {"inputTokens": True},
        {"inputTokens": -1},
        {"outputTokens": "3"},
        {"inputTokens": 10**13},
        {"cacheWriteInputTokens": 1},
        {"cacheReadInputTokens": None},
    ],
)
def test_bad_or_unpriced_usage_fails_without_estimate(usage):
    with pytest.raises(ValueError):
        parse_response(response(usage=usage), None)


@pytest.mark.parametrize("content", [[], [{"toolUse": {}}], [{"image": {}}], [{"text": None}]])
def test_non_text_responses_fail(content):
    with pytest.raises(ValueError):
        parse_response(
            response(output={"message": {"role": "assistant", "content": content}}), None
        )


def test_signed_converse_dispatch_uses_reviewed_destination_once(monkeypatch):
    target = endpoint()
    target.aws.inference_profile.reviewed_sha256 = profile_access(connection(target, profile()))[
        "profile_sha256"
    ]
    transport = AwsCompleter(CompletionSettings((target,), 256, 30))
    calls = []
    monkeypatch.setattr(AwsConnection, "identity", lambda self: calls.append("identity"))
    monkeypatch.setattr(
        AwsConnection, "model_access", lambda self: profile_access(connection(target, profile()))
    )

    def sign(self, data):
        calls.append(json.loads(data))
        return {"Authorization": "synthetic-signature"}

    monkeypatch.setattr(AwsConnection, "signed_headers", sign)

    class Reply(io.BytesIO):
        headers = {"x-amzn-requestid": "synthetic-response"}

    def open_request(request):
        calls.append(request.full_url)
        assert request.get_header("Authorization") == "synthetic-signature"
        return Reply(json.dumps(response()).encode())

    monkeypatch.setattr(transport, "open_request", open_request)
    result = transport(target, [{"role": "user", "content": "Synthetic task"}])
    assert len(calls) == 3 and result.request_id == "synthetic-response"
    target.aws.inference_profile.reviewed_sha256 = "0" * 64
    with pytest.raises(AwsFailure):
        transport(target, [{"role": "user", "content": "Do not send"}])
    assert len(calls) == 4  # Only identity; no second signed request or provider call.


def test_streaming_and_unsupported_messages_rejected_before_holds(settings):
    service = InferenceService(settings)
    service.budgets.create(
        InferenceBudget(
            name="pilot",
            project="pilot",
            max_usd="1",
            reserve_per_request_usd=".01",
            approval_ref="Synthetic tests",
        )
    )
    service.register(endpoint())
    for body in [
        {"stream": True, "messages": [{"role": "user", "content": "hello"}]},
        {"messages": [{"role": "system", "content": "Instructions only"}]},
    ]:
        with pytest.raises((InferenceError, ValidationError)) as error:
            service.preview(ChatRequest(model="claude", **body))
        if isinstance(error.value, InferenceError):
            assert error.value.status == 422
    assert service.requests() == []


def test_access_plan_names_only_reviewed_model_profile_and_regions():
    target = endpoint()
    plan = access_plan(target)
    assert plan["destination_regions"] == REGIONS
    profile, models = plan["runtime_policy"]["Statement"]
    resources = profile["Resource"] + models["Resource"]
    assert len(resources) == 4 and all(MODEL in r and "*" not in r for r in resources)
    assert models["Condition"]["StringEquals"] == {
        "bedrock:InferenceProfileArn": profile["Resource"][0]
    }
    assert profile["Condition"]["StringEquals"]["aws:RequestedRegion"] == "us-east-1"
    assert plan["model_requests_made"] == plan["resources_changed"] == 0


def test_invalid_profile_and_capabilities_are_rejected():
    raw = endpoint().model_dump()
    for changes in [
        {"tool_calling": "native", "chat_template_ref": "example"},
        {"reasoning_effort": "high"},
        {"model": "openai.gpt-oss-120b-1:0"},
    ]:
        with pytest.raises(ValidationError):
            type(endpoint()).model_validate({**raw, **changes})
    for config in [
        {"identifier": "global." + MODEL, "destination_regions": REGIONS},
        {"identifier": "us." + MODEL, "destination_regions": ["us-east-1", "us-east-1"]},
    ]:
        with pytest.raises(ValidationError):
            type(endpoint()).model_validate(
                {**raw, "aws": {**raw["aws"], "inference_profile": config}}
            )


def test_private_profile_policy_keeps_account_and_profile_restrictions():
    raw = endpoint().model_dump()
    raw["aws"]["private_route"] = {
        "vpc_id": "vpc-12345678",
        "endpoint_id": "vpce-12345678",
        "policy_sha256": "a" * 64,
    }
    plan = access_plan(type(endpoint()).model_validate(raw))
    profile, models = plan["runtime_policy"]["Statement"]
    assert profile["Condition"]["StringEquals"]["aws:SourceVpce"] == "vpce-12345678"
    for statement in plan["vpc_endpoint_policy"]["Statement"]:
        assert statement["Condition"]["StringEquals"]["aws:PrincipalAccount"] == ACCOUNT
    assert (
        plan["vpc_endpoint_policy"]["Statement"][1]["Condition"]["StringEquals"][
            "bedrock:InferenceProfileArn"
        ]
        == profile["Resource"][0]
    )
    assert (
        models["Condition"]["StringEquals"]["bedrock:InferenceProfileArn"] == profile["Resource"][0]
    )
