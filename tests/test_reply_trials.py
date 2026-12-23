"""Ephemeral comparisons still use the ordinary inference ledger and policy."""

from uuid import uuid4

import pytest
from test_inference import capture_policy, config
from test_inference import wire as wire
from test_synthetic_suites import client

from faraday_compute.inference import InferenceService
from faraday_compute.portability import Completion
from faraday_compute.provider_config import PROVIDERS

PATH = "/v1/data/reply-trials"
QUESTIONS = ["When can I collect the parcel?", "Can I switch to store credit?"]


def setup(settings, wire, **changes):
    service = InferenceService(settings)
    try:
        for i, name in enumerate(["writer", "helper"]):
            service.register(
                config(wire, name=name, model=f"variant-{i}", **(changes if i == 1 else {}))
            )
    finally:
        service.close()
    return {
        "run_id": str(uuid4()),
        "prompts": QUESTIONS,
        "models": ["writer", "helper"],
        "evidence_kind": "synthetic",
    }


def quote(api, spec):
    response = api.post(PATH + "/preview", json=spec)
    assert response.status_code == 200, response.text
    assert QUESTIONS[0] not in response.text
    return response.json()


def request(spec, plan, position):
    return {
        "run_id": spec["run_id"],
        "models": spec["models"],
        "evidence_kind": spec["evidence_kind"],
        "position": position,
        "prompt": spec["prompts"][position // 2],
        "approve_one_request": True,
        "approval_digest": plan["approval_digest"],
        "prompt_digests": plan["prompt_digests"],
        "personal_provider": plan["endpoints"][position % 2]["personal_provider"],
    }


def test_private_pairs_do_not_create_saved_runs_or_captures(settings, wire):
    spec = setup(settings, wire)
    with client(settings) as api:
        plan = quote(api, spec)
        assert not wire["requests"] and plan["hold_usd"] == "0.040000"
        assert plan["mode"] == "tab" and plan["max_tokens"] == 64
        for position in range(4):
            body = request(spec, plan, position)
            result = api.post(PATH + "/requests", json=body)
            assert result.status_code == 200, result.text
            assert result.headers["cache-control"] == "no-store"
            receipt = result.json()
            assert receipt["position"] == position and receipt["id"] == spec["run_id"]
            assert receipt["reply"] == "private-answer-canary"
            assert receipt["elapsed_ms"] >= 0 and float(
                receipt["estimated_token_cost_usd"]
            ) == pytest.approx(0.00002)
            ledger = api.get("/v1/inference/requests/" + receipt["request_id"])
            assert ledger.json()["status"] == "completed"
            assert "private-answer-canary" not in ledger.text and body["prompt"] not in ledger.text
            if position == 0:
                assert api.post(PATH + "/requests", json=body).status_code == 409
        assert api.get("/v1/data/prompt-comparisons").json()["items"] == []
        assert api.get("/v1/traces").json()["items"] == []
        assert len(wire["requests"]) == 4
        for i, (_, sent, _) in enumerate(wire["requests"]):
            assert sent["messages"] == [{"role": "user", "content": QUESTIONS[i // 2]}]
            assert sent["model"] == f"variant-{i % 2}"


def test_review_matches_prompts_endpoints_kind_and_operator(settings, wire, monkeypatch):
    spec = setup(settings, wire)
    with client(settings) as api:
        plan = quote(api, spec)
        body = request(spec, plan, 0)
        for changes in [
            {"approve_one_request": False},
            {"position": 2},
            {"position": 4},
            {"prompt": "changed"},
            {"models": ["helper", "writer"]},
            {"approval_digest": "0" * 64},
            {"prompt_digests": plan["prompt_digests"][:1]},
            {"evidence_kind": "customer"},
            {"run_id": str(uuid4())},
        ]:
            assert api.post(PATH + "/requests", json=body | changes).status_code in (409, 422)
        response = api.post(
            PATH + "/preview", json=spec | {"prompts": ["Email me at private@example.org"]}
        )
        assert response.status_code == 422 and "private@example" not in response.text
        monkeypatch.setattr(
            "faraday_compute.source_api.review_actor", lambda request: "another-operator"
        )
        assert api.post(PATH + "/requests", json=body).status_code == 409
        assert not wire["requests"]


@pytest.mark.parametrize("trace", [capture_policy(True), capture_policy(False)])
def test_trial_cannot_change_an_endpoints_capture_rules(settings, wire, trace):
    spec = setup(settings, wire, trace=trace)
    with client(settings) as api:
        assert api.post(PATH + "/preview", json=spec).status_code == 409
        assert not wire["requests"]


def test_budget_and_credentials_checked_before_sending(settings, wire, monkeypatch):
    spec = setup(settings, wire)
    with client(settings) as api:
        assert (
            api.post(
                PATH + "/preview", json=spec | {"prompts": [*QUESTIONS, "Can I cancel?"]}
            ).status_code
            == 409
        )
        plan = quote(api, spec)
        monkeypatch.delenv("INFERENCE_TEST_KEY")
        assert api.post(PATH + "/preview", json=spec).status_code == 409
        assert api.post(PATH + "/requests", json=request(spec, plan, 0)).status_code == 409
        assert not wire["requests"]


@pytest.mark.parametrize("provider", ["openai", "anthropic"])
def test_one_key_one_destination(settings, wire, monkeypatch, provider):
    preset = PROVIDERS[provider]
    monkeypatch.delenv(preset["api_key_env"], raising=False)
    spec = setup(
        settings,
        wire,
        provider=provider,
        base_url=preset["base_url"],
        api_key_env=preset["api_key_env"],
        completion_limit_parameter=preset["completion_limit_parameter"],
        temperature=None,
    )
    dispatched = []
    secret = "only-this-run-" + provider

    class Local:
        def __init__(self, config, *, request_key=None):
            assert (
                config.targets[0].provider == provider and request_key.get_secret_value() == secret
            )

        def __call__(self, target, messages):
            dispatched.append(target.provider)
            return Completion("answer " + secret, 10, 5, True, finish_reason="stop")

    monkeypatch.setattr("faraday_compute.inference.HTTPCompleter", Local)
    headers = {f"X-Faraday-{provider}-Key": secret}
    with client(settings) as api:
        assert api.post(PATH + "/preview", json=spec, headers=headers).status_code == 422
        plan = quote(api, spec)
        assert [e["personal_provider"] for e in plan["endpoints"]] == [None, provider]
        assert (
            api.post(PATH + "/requests", json=request(spec, plan, 0), headers=headers).status_code
            == 422
        )
        body = request(spec, plan, 1)
        assert api.post(PATH + "/requests", json=body).status_code == 422
        assert (
            api.post(PATH + "/requests", json=body | {"personal_provider": None}).status_code == 409
        )
        response = api.post(PATH + "/requests", json=body, headers=headers)
        assert response.status_code == 200, response.text
        assert secret not in response.text and response.json()["reply"] is None
        assert secret not in api.get("/v1/inference/requests/" + response.json()["request_id"]).text
        assert dispatched == [provider]
        monkeypatch.setenv(preset["api_key_env"], "workspace-credential")
        assert (
            api.post(PATH + "/requests", json=request(spec, plan, 3), headers=headers).status_code
            == 409
        )
        assert dispatched == [provider]


def test_trial_schema_and_upload_restrictions(settings, wire):
    spec = setup(settings, wire)
    with client(settings) as api:
        document = api.get("/openapi.json").json()
        operation = document["paths"][PATH + "/requests"]["post"]
        assert operation["requestBody"]["content"]["application/json"]["schema"] == {
            "$ref": "#/components/schemas/ReplyTrialRequest"
        }
        assert {p["name"] for p in operation["parameters"]} == {
            "X-Faraday-Profile-SHA256",
            "X-Faraday-OpenAI-Key",
            "X-Faraday-Anthropic-Key",
        }
        assert document["components"]["schemas"]["ReplyTrialRequest"]["properties"][
            "approve_one_request"
        ]["const"]
        plan = quote(api, spec)
        api.app.state.synthetic_only = True
        assert api.post(PATH + "/preview", json=spec).status_code == 403
        assert api.post(PATH + "/requests", json=request(spec, plan, 0)).status_code == 403
        assert not wire["requests"]


def test_filtered_and_truncated_replies_still_cost_money(settings, wire):
    spec = setup(settings, wire)
    with client(settings) as api:
        plan = quote(api, spec)
        for i, (text, reason) in enumerate(
            [("not the whole reply", "length"), ("Email private@example.com", "stop")]
        ):
            wire["payload"] = {
                "choices": [{"message": {"content": text}, "finish_reason": reason}],
                "usage": wire["usage"],
            }
            response = api.post(PATH + "/requests", json=request(spec, plan, i))
            assert response.status_code == 200 and text not in response.text
            assert (
                response.json()["reply"] is None and response.json()["estimated_token_cost_usd"] > 0
            )
        assert len(wire["requests"]) == 2
