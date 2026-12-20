import json
import threading
import uuid
from concurrent.futures import ThreadPoolExecutor
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest
from fastapi.testclient import TestClient
from typer.testing import CliRunner

from faraday_compute.api import create_app
from faraday_compute.cli import app
from faraday_compute.inference import InferenceError, InferenceService
from faraday_compute.inference_budget import InferenceBudget
from faraday_compute.inference_models import ChatRequest, InferenceEndpoint
from faraday_compute.store import Conflict
from faraday_compute.trace_context import TraceContext
from faraday_compute.traces import TraceService


@pytest.fixture
def wire(monkeypatch, settings):
    InferenceService(settings).budgets.create(
        InferenceBudget(
            name="fixture-budget",
            project="fixture",
            max_usd="100",
            reserve_per_request_usd="0.01",
            max_concurrency=128,
            approval_ref="Synthetic tests only",
        )
    )
    state = {
        "requests": [],
        "headers": [],
        "status": 200,
        "usage": {"prompt_tokens": 10, "completion_tokens": 5},
    }
    entered, release = threading.Event(), threading.Event()
    release.set()

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *_):
            pass

        def do_POST(self):
            body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            state["requests"].append((self.path, body, self.headers["Authorization"]))
            state["headers"].append(dict(self.headers))
            entered.set()
            release.wait(5)
            status = state["status"]
            if "response_status" in state:
                status = state["response_status"](body)
            self.send_response(status)
            if state["status"] == 302:
                self.send_header("Location", state["url"] + "/redirect")
            self.send_header("Content-Type", "application/json")
            self.send_header("x-request-id", "fixture-request")
            self.end_headers()
            payload = state.get(
                "payload",
                {
                    "choices": [
                        {
                            "message": {"content": "private-answer-canary"},
                            "finish_reason": state.get("finish_reason", "stop"),
                        }
                    ],
                    "usage": state["usage"],
                    "error": "provider-error-secret-canary",
                },
            )
            if "responder" in state:
                payload = state["responder"](body)
            self.wfile.write(json.dumps(payload).encode())

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    state.update(url=f"http://127.0.0.1:{server.server_port}/v1", entered=entered, release=release)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    monkeypatch.setenv("INFERENCE_TEST_KEY", "credential-secret-canary")
    try:
        yield state
    finally:
        release.set()
        server.shutdown()
        server.server_close()
        thread.join(timeout=2)


def config(wire, **changes):
    return InferenceEndpoint.model_validate(
        {
            "name": "test-model",
            "budget": "fixture-budget",
            "provider": "custom",
            "base_url": wire["url"],
            "model": "model-under-test",
            "model_revision": "fixture-v1",
            "api_key_env": "INFERENCE_TEST_KEY",
            "data_policy_ref": "Synthetic test only",
            "limits": {"max_requests": 2, "max_output_tokens": 64},
            "pricing": {
                "input_usd_per_million": 1,
                "output_usd_per_million": 2,
                "reviewed_on": "2026-12-07",
                "source": "Synthetic fixture rates",
            },
            **changes,
        }
    )


def request(**changes):
    return ChatRequest.model_validate(
        {
            "model": "test-model",
            "messages": [{"role": "user", "content": "  private-prompt-canary\n"}],
            **changes,
        }
    )


def capture_policy(content=False):
    policy = {
        "project": "synthetic",
        "workflow": "model-check",
        "evidence_kind": "synthetic",
        "source_ref": "synthetic:inference-test",
        "code_revision": "test-revision",
    }
    if content:
        policy["consent"] = {
            "fields": ["input", "output", "calls"],
            "retention_days": 1,
            "redaction_ref": "Synthetic fixture",
            "policy": {
                "tenant": "demo",
                "project": "synthetic",
                "principals": ["operator"],
                "rights_ref": "Synthetic test",
                "approved_by": "fixture-owner",
                "allowed_uses": ["training", "evaluation"],
            },
        }
    return policy


def test_inference_capture_is_opt_in_and_metadata_first(settings, wire):
    service = InferenceService(settings)
    try:
        service.register(config(wire, trace=capture_policy()))
        identifier = str(uuid.uuid4())
        result = service.complete(request(), identifier)
        assert result["choices"][0]["message"]["content"] == "private-answer-canary"
        assert service.traces.client.flush()
        record = TraceService(settings).list()["items"][0]
        record = TraceService(settings).get(record["id"])
        assert record["body"]["request_id"] == record["trace_id"] == identifier
        assert record["body"]["content"] is None and record["status"] == "metadata_only"
        assert record["body"]["input_tokens"] == 10
        assert record["body"]["source_kind"] == "inference"
        assert record["body"]["model"] == "fixture-v1"
        assert record["body"]["release"] == "test-model"
        assert "private-prompt-canary" not in json.dumps(record)
        assert "private-answer-canary" not in json.dumps(record)
    finally:
        service.close()


def test_inference_content_capture_and_error_state(settings, wire):
    service = InferenceService(settings)
    try:
        service.register(config(wire, trace=capture_policy(True)))
        service.complete(request())
        wire["status"] = 503
        with pytest.raises(InferenceError):
            service.complete(request())
        assert service.traces.client.flush()
        records = TraceService(settings).list()["items"]
        detail = [TraceService(settings).get(r["id"]) for r in records]
        assert [r["body"]["outcome"] for r in detail] == ["error", "completed"]
        assert detail[0]["body"]["content"]["output"] is None
        assert detail[1]["body"]["content"]["input"] == "private-prompt-canary"
        assert detail[1]["body"]["content"]["output"] == "private-answer-canary"
        assert detail[1]["events"][0]["actor"] == "host-inference"
        assert len(wire["requests"]) == 2
    finally:
        service.close()


def test_trace_failure_never_retries_or_fails_provider_work(settings, wire):
    service = InferenceService(settings)
    try:
        service.register(config(wire, trace=capture_policy(True)))

        def unavailable(_):
            raise RuntimeError("private-storage-error-canary")

        service.traces.client._send = unavailable
        result = service.complete(request())
        assert result["choices"][0]["message"]["content"] == "private-answer-canary"
        assert service.traces.client.flush()
        assert service.traces.status()["failed"] == 1
        assert len(wire["requests"]) == 1
        assert result["faraday"]["status"] == "completed"
    finally:
        service.close()


def test_capture_policy_tenant_and_secret_metadata_are_validated_before_registration(
    settings, wire
):
    service = InferenceService(settings)
    policy = capture_policy(True)
    policy["consent"]["policy"]["tenant"] = "another-tenant"
    with pytest.raises(ValueError, match="another tenant"):
        service.register(config(wire, trace=policy))
    policy = capture_policy()
    policy["source_ref"] = "Bearer private-canary"
    with pytest.raises(ValueError, match="Remove secrets"):
        service.register(config(wire, trace=policy))
    assert service.endpoints() == []


def test_api_drains_inference_capture_on_shutdown_and_protects_counters(settings, wire):
    service = InferenceService(settings)
    service.register(config(wire, trace=capture_policy()))
    with TestClient(create_app(settings)) as client:
        assert client.get("/v1/inference/trace-delivery").status_code == 401
        client.headers["Authorization"] = f"Bearer {settings.token}"
        assert client.post("/v1/chat/completions", json=request().model_dump()).status_code == 200
        counters = client.get("/v1/inference/trace-delivery").json()
        assert counters["scope"] == "this_process" and counters["accepted"] == 1
    assert len(TraceService(settings).list()["items"]) == 1


@pytest.mark.parametrize("capture,valid", [(True, True), (True, False), (False, True)])
def test_inference_parent_links_require_opt_in_and_do_not_reach_provider(
    settings, wire, capture, valid
):
    service = InferenceService(settings)
    service.register(config(wire, trace=capture_policy() if capture else None))
    parent = TraceContext.new()
    identifier = str(uuid.uuid4())
    headers = {
        **parent.headers(),
        "Idempotency-Key": identifier,
        "baggage": "private-canary",
        "tracestate": "private-canary",
    }
    if not valid:
        headers["traceparent"] = "invalid-header"
    with TestClient(create_app(settings)) as client:
        assert (
            client.post(
                "/v1/chat/completions", json=request().model_dump(), headers=headers
            ).status_code
            == 401
        )
        assert wire["requests"] == []
        client.headers["Authorization"] = f"Bearer {settings.token}"
        result = client.post("/v1/chat/completions", json=request().model_dump(), headers=headers)
        assert result.status_code == 200
        assert result.headers["X-Faraday-Request-ID"] == identifier
        assert (
            client.post(
                "/v1/chat/completions", json=request().model_dump(), headers=headers
            ).status_code
            == 409
        )
    records = TraceService(settings).list()["items"]
    assert len(records) == int(capture)
    if capture:
        context = records[0]["body"]["context"]
        assert context["parent_span_id"] == (parent.span_id if valid else None)
        assert (context["trace_id"] == parent.trace_id) is valid
        assert TraceService(settings).get(records[0]["id"])["body"]["content"] is None
    assert len(wire["requests"]) == 1
    sent = {key.lower(): value for key, value in wire["headers"][0].items()}
    assert not {"traceparent", "tracestate", "baggage"}.intersection(sent)


def test_native_inference_capture_preserves_recorded_tool_arguments_and_results(settings, wire):
    service = InferenceService(settings)
    try:
        service.register(
            config(
                wire,
                trace=capture_policy(True),
                tool_calling="native",
                chat_template_ref="Synthetic provider contract",
            )
        )
        conversation = request(
            tools=[
                {
                    "type": "function",
                    "function": {
                        "name": "erp.order",
                        "description": "Read an order",
                        "parameters": {"type": "object", "properties": {"id": {"type": "string"}}},
                    },
                }
            ],
            messages=[
                {"role": "user", "content": "Can order 1 ship?"},
                {
                    "role": "assistant",
                    "tool_calls": [
                        {
                            "id": "call_1",
                            "type": "function",
                            "function": {"name": "erp.order", "arguments": '{"id":"1"}'},
                        }
                    ],
                },
                {"role": "tool", "tool_call_id": "call_1", "content": '{"hold":true}'},
            ],
        )
        service.complete(conversation)
        assert service.traces.client.flush()
        svc = TraceService(settings)
        item = svc.get(svc.list()["items"][0]["id"])
        content = item["body"]["content"]
        assert content["calls"] == [
            {
                "name": "erp.order",
                "description": "Read an order",
                "arguments": {"id": "1"},
                "result": {"hold": True},
            }
        ]
        assert json.loads(content["input"])[2]["tool_call_id"] == "call_1"
    finally:
        service.close()


@pytest.fixture
def connected(settings, wire):
    service = InferenceService(settings)
    service.register(config(wire))
    with TestClient(create_app(settings)) as client:
        client.headers["Authorization"] = f"Bearer {settings.token}"
        yield service, client


def test_text_inference_wire_usage_and_no_conversation_persistence(connected, wire, settings):
    service, client = connected
    key = str(uuid.uuid4())
    response = client.post(
        "/v1/chat/completions", json=request().model_dump(), headers={"Idempotency-Key": key}
    )
    assert response.status_code == 200
    result = response.json()
    assert result["id"] == response.headers["X-Faraday-Request-ID"] == key
    assert response.headers["Cache-Control"] == "no-store"
    assert result["choices"][0]["message"]["content"] == "private-answer-canary"
    assert result["usage"]["total_tokens"] == 15
    assert result["faraday"]["estimated_token_cost_usd"] == 0.00002
    assert result["faraday"]["provider_request_id"] == "fixture-request"
    route, body, authorization = wire["requests"][0]
    assert route == "/v1/chat/completions"
    assert body["model"] == "model-under-test" and body["max_tokens"] == 64
    assert body["messages"][0]["content"] == "  private-prompt-canary\n"
    assert authorization == "Bearer credential-secret-canary"
    assert client.get(f"/v1/inference/requests/{key}").json()["status"] == "completed"
    assert service.endpoint("test-model")["requests_remaining"] == 1
    for file in settings.data_dir.rglob("*"):
        if file.is_file():
            contents = file.read_bytes()
            for secret in (
                b"private-prompt-canary",
                b"private-answer-canary",
                b"credential-secret-canary",
                b"provider-error-secret-canary",
            ):
                assert secret not in contents


def test_duplicate_ids_and_lifetime_allowance_survive_new_service(connected, wire, settings):
    service, client = connected
    key = str(uuid.uuid4())
    service.complete(request(), key)
    duplicate = client.post(
        "/v1/chat/completions", json=request().model_dump(), headers={"Idempotency-Key": key}
    )
    assert duplicate.status_code == 409 and len(wire["requests"]) == 1
    fresh = InferenceService(settings)
    fresh.complete(request())
    response = client.post("/v1/chat/completions", json=request().model_dump())
    assert response.status_code == 429 and len(wire["requests"]) == 2
    assert fresh.endpoint("test-model")["requests_remaining"] == 0


def test_concurrent_reservation_across_service_instances(connected, wire, settings):
    service, _ = connected
    wire["release"].clear()
    other = InferenceService(settings)
    with ThreadPoolExecutor(max_workers=2) as pool:
        future = pool.submit(service.complete, request())
        try:
            assert wire["entered"].wait(3)
            with pytest.raises(InferenceError, match="in flight") as error:
                other.complete(request())
            assert error.value.status == 429
            assert len(wire["requests"]) == 1
            assert other.endpoint("test-model")["pending"] == 1
        finally:
            wire["release"].set()
        assert future.result()["faraday"]["status"] == "completed"


@pytest.mark.parametrize(
    "status,payload",
    [
        (500, None),
        (302, None),
        (200, {"choices": []}),
        (
            200,
            {
                "choices": [{"message": {"content": "secret-canary"}}],
                "usage": {"prompt_tokens": -1},
            },
        ),
    ],
)
def test_failed_attempt_is_counted_once_and_errors_redacted(connected, wire, status, payload):
    service, client = connected
    wire["status"] = status
    if payload is not None:
        wire["payload"] = payload
    response = client.post("/v1/chat/completions", json=request().model_dump())
    assert response.status_code == 502 and "canary" not in response.text
    record = service.request(response.json()["request_id"])
    assert record["status"] == "failed" and record["usage"] is None
    assert record["estimated_token_cost_usd"] is None
    assert service.endpoint("test-model")["requests_remaining"] == 1
    assert len(wire["requests"]) == 1


@pytest.mark.parametrize("usage", [None, {}, {"prompt_tokens": 10}])
def test_missing_usage_never_looks_free(connected, wire, usage):
    service, _ = connected
    wire["usage"] = usage
    result = service.complete(request())
    assert result["usage"] is None and result["faraday"]["estimated_token_cost_usd"] is None


def test_output_truncation_is_preserved(connected, wire):
    wire["finish_reason"] = "length"
    result = connected[0].complete(request())
    assert result["choices"][0]["finish_reason"] == "length"
    assert result["faraday"]["finish_reason"] == "length"


def test_missing_key_and_disabled_endpoints_do_not_dispatch(connected, wire, monkeypatch):
    service, client = connected
    monkeypatch.delenv("INFERENCE_TEST_KEY")
    response = client.post("/v1/chat/completions", json=request().model_dump())
    assert response.status_code == 503
    assert service.requests() == []
    monkeypatch.setenv("INFERENCE_TEST_KEY", "credential-secret-canary")
    service.set_enabled("test-model", False)
    assert client.get("/v1/models").json()["data"] == []
    assert client.post("/v1/chat/completions", json=request().model_dump()).status_code == 403
    service.set_enabled("test-model", True)
    assert service.endpoint("test-model")["requests_remaining"] == 2
    assert not wire["requests"]


@pytest.mark.parametrize(
    "changes",
    [
        {"stream": "true"},
        {"tools": []},
        {"base_url": "http://unapproved.test/v1"},
        {"api_key_env": "OTHER_SECRET"},
        {"max_tokens": 65},
        {"messages": [{"role": "assistant", "content": "private-prompt-canary"}]},
        {"messages": [{"role": "user", "content": "x"}] * 21},
        {"messages": [{"role": "user", "content": "x" * 16001}]},
    ],
)
def test_input_contract_rejected_before_dispatch(connected, wire, changes):
    service, client = connected
    response = client.post("/v1/chat/completions", json={**request().model_dump(), **changes})
    assert response.status_code == 422
    assert "private-prompt-canary" not in response.text
    assert service.requests() == [] and not wire["requests"]


def test_configuration_is_preview_only_and_auth_required(connected, wire, settings):
    service, client = connected
    setup = {
        "name": "new-model",
        "provider": "custom",
        "model": "fixture",
        "model_revision": "v1",
        "base_url": wire["url"],
        "api_key_env": "INFERENCE_TEST_KEY",
        "data_policy_ref": "synthetic",
    }
    response = client.post("/v1/inference/configuration", json=setup)
    assert response.status_code == 200 and response.json()["limits"]["max_requests"] == 20
    assert len(service.endpoints()) == 1 and not wire["requests"]
    assert "credential-secret-canary" not in response.text
    assert client.post("/v1/inference/endpoints", json=response.json()).status_code == 405
    client.headers.pop("Authorization")
    for route in ("/v1/models", "/v1/inference/endpoints", "/v1/inference/requests"):
        assert client.get(route).status_code == 401
    for route, body in (
        ("/v1/chat/completions", request().model_dump()),
        ("/v1/inference/configuration", setup),
    ):
        assert client.post(route, json=body).status_code == 401
    assert not wire["requests"]


def test_oversized_body_and_bad_request_id_prevent_dispatch(connected, wire):
    _, client = connected
    response = client.post("/v1/chat/completions", content=b"x" * 2097153)
    assert response.status_code == 413
    assert (
        client.post(
            "/v1/chat/completions",
            json=request().model_dump(),
            headers={"Idempotency-Key": "secret-canary"},
        ).status_code
        == 422
    )
    assert not wire["requests"]


def test_bedrock_configuration_uses_explicit_region_and_native_contract(connected, wire):
    service, client = connected
    setup = {
        "name": "bedrock-trial",
        "provider": "bedrock",
        "region": "us-east-1",
        "model": "operator-selected-model",
        "model_revision": "reviewed-v1",
        "data_policy_ref": "Synthetic configuration review",
        "temperature": None,
    }
    response = client.post("/v1/inference/configuration", json=setup)
    assert response.status_code == 200
    endpoint = InferenceEndpoint.model_validate(response.json())
    assert endpoint.base_url == "https://bedrock-runtime.us-east-1.amazonaws.com/openai/v1"
    assert endpoint.api_key_env == "AWS_BEARER_TOKEN_BEDROCK"
    assert endpoint.completion_limit_parameter == "max_completion_tokens"
    assert endpoint.temperature is None
    setup.pop("region")
    assert client.post("/v1/inference/configuration", json=setup).status_code == 422
    assert len(service.endpoints()) == 1 and not wire["requests"]


def test_pending_recovery_never_refunds_allowance(connected, wire, settings):
    service, _ = connected
    key = str(uuid.uuid4())
    service._reserve(config(wire), key, 64)
    recovered = InferenceService(settings)
    assert recovered.endpoint("test-model")["pending"] == 1
    result = recovered.acknowledge_unknown(key)
    assert result["status"] == "unknown" and result["usage"] is None
    assert recovered.endpoint("test-model")["pending"] == 0
    assert recovered.endpoint("test-model")["requests_remaining"] == 1
    with pytest.raises(Conflict):
        recovered.acknowledge_unknown(key)
    with pytest.raises(InferenceError, match="already used"):
        recovered.complete(request(), key)
    assert not wire["requests"]


def test_immutable_configuration_and_digest(connected, wire):
    service, _ = connected
    with pytest.raises(Conflict, match="immutable"):
        service.register(config(wire))
    with service.store.connection() as db:
        row = db.execute("SELECT body FROM inference_endpoints").fetchone()
        body = json.loads(row["body"])
        body["config"]["limits"]["max_requests"] = 100
        db.execute("UPDATE inference_endpoints SET body=?", (json.dumps(body),))
    with pytest.raises(Conflict, match="integrity"):
        service.complete(request())
    assert not wire["requests"]


def test_cli_register_preview_and_ask(settings, wire, tmp_path, monkeypatch):
    monkeypatch.setenv("FARADAY_DATA_DIR", str(settings.data_dir))
    runner = CliRunner()
    file = tmp_path / "endpoint.json"
    file.write_text(config(wire).model_dump_json())
    assert runner.invoke(app, ["inference", "register", str(file)]).exit_code == 0
    prompt = tmp_path / "prompt.txt"
    prompt.write_text("private-prompt-canary")
    args = ["inference", "ask", "test-model", "--input-file", str(prompt)]
    preview = runner.invoke(app, [*args, "--dry-run"])
    assert preview.exit_code == 0 and not wire["requests"]
    assert "private-prompt-canary" not in preview.output
    result = runner.invoke(app, args)
    assert result.exit_code == 0 and len(wire["requests"]) == 1
    assert json.loads(result.output)["choices"][0]["message"]["content"] == "private-answer-canary"
    assert runner.invoke(app, ["inference", "disable", "test-model"]).exit_code == 0
    assert runner.invoke(app, args).exit_code == 1 and len(wire["requests"]) == 1
    file.write_text('{"name": "private-prompt-canary!"}')
    invalid = runner.invoke(app, ["inference", "register", str(file)])
    assert invalid.exit_code == 1 and "private-prompt-canary" not in invalid.output


@pytest.mark.parametrize("provider", ["openai", "anthropic"])
def test_one_reply_key_is_bound_and_not_persisted(connected, wire, settings, provider, monkeypatch):
    import io

    from faraday_compute.portability import HTTPCompleter
    from faraday_compute.provider_config import PROVIDERS

    service, client = connected
    preset = PROVIDERS[provider]
    monkeypatch.delenv(preset["api_key_env"], raising=False)
    service.register(
        config(
            wire,
            name="own-key",
            provider=provider,
            base_url=preset["base_url"],
            api_key_env=preset["api_key_env"],
            completion_limit_parameter=preset["completion_limit_parameter"],
        )
    )
    seen = []

    def send(self, req):
        assert req.full_url == preset["base_url"] + "/chat/completions"
        seen.append(req.get_header("Authorization"))
        assert b"private-provider-canary" not in req.data
        assert not any("faraday-provider" in key.lower() for key in req.headers)
        return io.BytesIO(
            json.dumps(
                {
                    "choices": [
                        {"finish_reason": "stop", "message": {"role": "assistant", "content": "ok"}}
                    ],
                    "usage": {"prompt_tokens": 4, "completion_tokens": 1},
                }
            ).encode()
        )

    monkeypatch.setattr(HTTPCompleter, "open_request", send)
    body = request(model="own-key").model_dump(mode="json")
    key = "private-provider-canary"
    headers = {"X-Faraday-Provider": provider, "X-Faraday-Provider-Key": key}
    path = "/v1/chat/completions"
    other = "openai" if provider == "anthropic" else "anthropic"
    for b, h in [
        (body, {"X-Faraday-Provider-Key": key}),
        (body, {"X-Faraday-Provider": provider}),
        (body, headers | {"X-Faraday-Provider": other}),
        (body, headers | {"X-Faraday-Provider-Key": key + ",other"}),
        (body | {"stream": True}, headers),
        (body | {"model": "test-model"}, headers),
    ]:
        rejected = client.post(path, headers=h, json=b)
        assert rejected.status_code == 422 and key not in rejected.text
    assert not seen and not service.requests()
    answer = client.post(path, headers=headers, json=body)
    assert answer.status_code == 200 and key not in answer.text
    assert seen == ["Bearer " + key]
    assert client.post(path, json=body).status_code == 503
    assert len(service.requests()) == 1
    monkeypatch.setenv(preset["api_key_env"], "host-fixture")
    assert client.post(path, json=body).status_code == 200
    assert seen == ["Bearer " + key, "Bearer host-fixture"]
    assert client.post(path, headers=headers, json=body).status_code != 200
    assert len(seen) == 2 and len(service.requests()) == 2
    assert all(
        key.encode() not in p.read_bytes() for p in settings.data_dir.rglob("*") if p.is_file()
    )


def test_wide_batches_do_not_expand_external_provider_concurrency(wire):
    assert config(wire, limits={"max_concurrency": 8}).limits.max_concurrency == 8
    with pytest.raises(ValueError, match="SageMaker endpoint"):
        config(wire, limits={"max_concurrency": 9})
