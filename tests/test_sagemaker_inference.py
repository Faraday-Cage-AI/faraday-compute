import io
import json
import urllib.error
from datetime import UTC, datetime, timedelta

import pytest
from fastapi.testclient import TestClient
from pydantic import ValidationError
from test_aws_inference import ACCOUNT, aws, chat  # noqa: F401

from faraday_compute.api import create_app
from faraday_compute.aws_inference import readiness
from faraday_compute.inference import InferenceError, InferenceService
from faraday_compute.inference_models import InferenceEndpoint, InferenceSetup


def endpoint(digest=None, private=False):
    config = {
        "name": "aws-model",
        "budget": "fixture-budget",
        "provider": "custom",
        "model": "owned-model",
        "model_revision": "synthetic-test",
        "data_policy_ref": "Synthetic fixtures only",
        "aws": {
            "region": "us-east-1",
            "account_id": ACCOUNT,
            "service": "sagemaker",
            "deployment": {
                "endpoint_name": "owned-endpoint",
                "endpoint_config_name": "owned-config",
                "model_name": "owned-model",
                "deployment_sha256": digest,
            },
        },
    }
    if private:
        from test_aws_inference import POLICY

        from faraday_compute.aws_inference import policy_digest

        config["aws"]["private_route"] = {
            "vpc_id": "vpc-12345678",
            "endpoint_id": "vpce-12345678",
            "policy_sha256": policy_digest(POLICY),
        }
    return InferenceSetup.model_validate(config).endpoint()


@pytest.fixture
def hosted(aws):  # noqa: F811
    prefix = f"arn:aws:sagemaker:us-east-1:{ACCOUNT}:"
    aws.sagemaker = {
        "describe_endpoint": {
            "EndpointName": "owned-endpoint",
            "EndpointArn": prefix + "endpoint/owned-endpoint",
            "EndpointConfigName": "owned-config",
            "EndpointStatus": "InService",
            "CreationTime": datetime(2026, 12, 10, tzinfo=UTC),
            "ProductionVariants": [
                {"VariantName": "model", "CurrentWeight": 1.0, "CurrentInstanceCount": 1}
            ],
        },
        "describe_endpoint_config": {
            "EndpointConfigName": "owned-config",
            "EndpointConfigArn": prefix + "endpoint-config/owned-config",
            "ProductionVariants": [{"VariantName": "model", "ModelName": "owned-model"}],
        },
        "describe_model": {
            "ModelName": "owned-model",
            "ModelArn": prefix + "model/owned-model",
            "EnableNetworkIsolation": True,
            "PrimaryContainer": {
                "Image": "owned@sha256:" + "a" * 64,
                "Environment": {"PRIVATE_CANARY": "sensitive-environment-canary"},
            },
        },
    }
    aws.endpoint["ServiceName"] = "com.amazonaws.us-east-1.sagemaker.runtime"
    return aws


def reviewed(hosted):
    result = readiness(endpoint())
    assert result["model_access"]["status"] == "review_required"
    return endpoint(result["model_access"]["deployment_sha256"])


@pytest.mark.parametrize(
    "status,kind",
    [(408, "timeout"), (504, "timeout"), (503, "request_failed"), (None, "incomplete_batch")],
)
def test_signed_runtime_failures_are_counted_once_per_case(
    hosted, monkeypatch, tmp_path, status, kind
):
    from hashlib import sha256

    from faraday_compute.aws_inference import AwsCompleter
    from faraday_compute.evaluator import evaluate
    from faraday_compute.portability import CompletionSettings

    config = reviewed(hosted)
    client = AwsCompleter(CompletionSettings((config,), 12, 30))
    sent = []

    class Stub:
        def open(self, request, *, timeout):
            assert request.get_header("Authorization").startswith("AWS4-HMAC-SHA256")
            sent.append(request)
            if status:
                raise urllib.error.HTTPError(
                    "private-url", status, "private-message", {}, io.BytesIO(b"private-body")
                )
            return io.BytesIO(b'{"results":[]}')

    monkeypatch.setattr(urllib.request, "build_opener", lambda *_: Stub())
    path = tmp_path / "dev.jsonl"
    path.write_text(
        "".join(
            json.dumps({"id": str(i), "input": "private-" + str(i), "expected": "yes"}) + "\n"
            for i in range(2)
        )
    )
    result = evaluate(
        path,
        sha256(path.read_bytes()).hexdigest(),
        config.base_url,
        config.model,
        "",
        min_score=0,
        batch_size=2,
        completion=lambda bodies: client.evaluate_batch(config, bodies, explicit=True),
    )
    assert len(sent) == 1 and result["failure_counts"] == {kind: 2}
    assert result["errors"] == 2 and not result["gate_passed"]
    assert "private-" not in json.dumps(result)


@pytest.mark.parametrize("enabled", [True, False])
@pytest.mark.parametrize("explicit", [True, False])
def test_prefix_reuse_requires_both_pinned_deployment_and_explicit_batch(
    hosted, monkeypatch, enabled, explicit
):
    from faraday_compute.aws_inference import AwsCompleter
    from faraday_compute.portability import CompletionSettings

    config = reviewed(hosted)
    config.aws.deployment.reuse_batch_prefix = enabled
    assert ("reuse_batch_prefix" in config.model_dump()["aws"]["deployment"]) == enabled
    client = AwsCompleter(CompletionSettings((config,), 12, 30))
    sent = []

    def inspect(request):
        assert request.get_header("Authorization").startswith("AWS4-HMAC-SHA256")
        sent.append(json.loads(request.data))
        return io.BytesIO(b'{"results":[]}')

    monkeypatch.setattr(client, "open_request", inspect)
    bodies = [{"messages": [{"role": "user", "content": "test"}]}] * 4
    with pytest.raises(ValueError, match="Incomplete evaluation batch"):
        client.evaluate_batch(config, bodies, explicit=explicit)
    assert len(sent) == 1
    sent[0].pop("cases")
    assert sent[0] == ({"reuse_prefix": True} if enabled and explicit else {})


@pytest.mark.parametrize(
    "change",
    ["none", "reorder", "wrong-model", "partial", "duplicate", "oversize", "usage", "missing"],
)
def test_signed_batch_pins_one_deployment_and_matches_each_reply(hosted, monkeypatch, change):
    from faraday_compute.aws_inference import AwsCompleter, AwsFailure
    from faraday_compute.evaluator import MAX_RESPONSE_BYTES
    from faraday_compute.portability import CompletionSettings

    config = reviewed(hosted)
    client = AwsCompleter(CompletionSettings((config,), 12, 30))
    bodies = [{"messages": [{"role": "user", "content": s}]} for s in ("red", "green")]
    sent = []

    def invoke(request):
        sent.append(request)
        assert request.full_url == config.base_url + "/invocations"
        assert request.get_header("Authorization").startswith("AWS4-HMAC-SHA256")
        rows = json.loads(request.data)["cases"]
        assert len({r["id"] for r in rows}) == 2
        assert [r["request"]["messages"] for r in rows] == [b["messages"] for b in bodies]
        assert all(r["request"]["max_tokens"] == 12 for r in rows)
        replies = [
            {
                "id": r["id"],
                "response": {
                    "model": config.model,
                    "ordinal": i,
                    "usage": {"prompt_tokens": 7, "completion_tokens": 2, "total_tokens": 9},
                },
            }
            for i, r in enumerate(rows)
        ]
        if change == "usage":
            replies[0]["response"]["usage"]["total_tokens"] = 10
        if change == "missing":
            del replies[0]["response"]["usage"]
        if change == "reorder":
            replies.reverse()
        if change == "wrong-model":
            replies[1]["response"]["model"] = "other"
        if change == "partial":
            replies.pop()
        if change == "duplicate":
            replies[0] = replies[1]
        if change == "oversize":
            return io.BytesIO(b"X" * (MAX_RESPONSE_BYTES + 1))
        return io.BytesIO(json.dumps({"results": replies}).encode())

    monkeypatch.setattr(client, "open_request", invoke)
    if change == "none":
        assert [r["ordinal"] for r in client.evaluate_batch(config, bodies)] == [0, 1]
    else:
        with pytest.raises(ValueError):
            client.evaluate_batch(config, bodies)
    hosted.sagemaker["describe_model"]["EnableNetworkIsolation"] = False
    with pytest.raises(AwsFailure):
        client.evaluate_batch(config, bodies)
    assert len(sent) == 1


def test_offline_configuration_and_narrow_access_plan(hosted, settings):
    service = InferenceService(settings)
    config = endpoint(private=True)
    assert config.completion_limit_parameter == "max_tokens"
    service.register(config)
    assert service.preview(chat())["provider_requests_made"] == 0
    plan = service.aws_access_plan("aws-model")
    runtime = plan["runtime_policy"]["Statement"][0]
    assert runtime["Action"] == "sagemaker:InvokeEndpoint"
    assert runtime["Resource"].endswith(":endpoint/owned-endpoint")
    assert runtime["Condition"]["StringEquals"]["aws:SourceVpce"] == "vpce-12345678"
    assert [s["Action"] for s in plan["readiness_policy"]["Statement"]][:3] == [
        "sagemaker:DescribeEndpoint",
        "sagemaker:DescribeEndpointConfig",
        "sagemaker:DescribeModel",
    ]
    assert not hosted.calls and not hosted.http and not hosted.profiles
    assert service.requests() == []


def test_warm_sdk_keeps_identity_and_deployment_checks_per_request(hosted, settings):
    from botocore.credentials import Credentials

    config = reviewed(hosted)
    hosted.calls.clear()
    hosted.clients.clear()
    hosted.loaders.clear()
    service = InferenceService(settings)
    try:
        service.register(config)
        service.complete(chat())
        hosted.credentials = Credentials("ASIASECOND", "test-only", "rotated")
        hosted.sagemaker["describe_model"]["EnableNetworkIsolation"] = False
        with pytest.raises(InferenceError):
            service.complete(chat())
        assert len(hosted.http) == 1
        assert len(hosted.loaders) == 2 and hosted.loaders[0] is hosted.loaders[1]
        assert [kw["aws_access_key_id"] for svc, kw in hosted.clients if svc == "sts"] == [
            "ASIAFIRST",
            "ASIASECOND",
        ]
        for op in (
            "get_caller_identity",
            "describe_endpoint",
            "describe_endpoint_config",
            "describe_model",
        ):
            assert sum(name == op for _, name, _ in hosted.calls) == 2
    finally:
        service.close()


def test_custom_data_path_uses_session_loader(hosted):
    hosted.data_path = "/custom/sdk/definitions"
    reviewed(hosted)
    assert not hosted.loaders


def test_sdk_model_cache_is_bounded_and_process_local():
    from faraday_compute.aws_inference import _sdk_models

    first = _sdk_models(1, 1)
    assert _sdk_models(1, 1) is first
    assert _sdk_models(2, 1) is not first and _sdk_models(1, 2) is not first
    for i in range(8):
        _sdk_models(2, i)
    assert _sdk_models.cache_info().currsize <= 4


def test_loader_leases_are_exclusive_across_threads_and_return_after_failure():
    from concurrent.futures import ThreadPoolExecutor
    from contextlib import ExitStack

    from faraday_compute.aws_inference import _loader_slot

    config = endpoint().aws

    def attempt():
        with _loader_slot(config) as other:
            return other

    with ThreadPoolExecutor(max_workers=1) as pool:
        with ExitStack() as stack:
            slots = [stack.enter_context(_loader_slot(config)) for _ in range(4)]
            assert len(set(slots)) == 4 and None not in slots
            assert pool.submit(attempt).result(timeout=2) is None
        with pytest.raises(RuntimeError, match="unavailable"), _loader_slot(config) as first:
            assert first in slots
            assert pool.submit(attempt).result(timeout=2) != first
            raise RuntimeError("unavailable")
        assert pool.submit(attempt).result(timeout=2) is first
        with _loader_slot(config.model_copy(update={"profile": "other"})) as separate:
            assert separate is None


def test_review_without_prompt_then_authenticated_api_dispatch(hosted, settings):
    config = reviewed(hosted)
    assert not hosted.http
    result = readiness(config)
    assert result["ready_for_smoke_test"]
    assert "sensitive-environment-canary" not in json.dumps(result)
    service = InferenceService(settings)
    service.register(config)
    with TestClient(create_app(settings)) as client:
        assert client.post("/v1/chat/completions", json=chat().model_dump()).status_code == 401
        client.headers["Authorization"] = f"Bearer {settings.token}"
        response = client.post("/v1/chat/completions", json=chat().model_dump())
        assert response.status_code == 200
        assert response.json()["usage"]["total_tokens"] == 7
    request = hosted.http[0][0]
    assert request.full_url == (
        "https://runtime.sagemaker.us-east-1.amazonaws.com/endpoints/owned-endpoint/invocations"
    )
    assert "/us-east-1/sagemaker/aws4_request" in request.get_header("Authorization")
    assert json.loads(request.data)["model"] == "owned-model"
    assert json.loads(request.data)["max_tokens"] == 512
    assert service.requests()[0]["status"] == "completed"
    for name, kwargs in hosted.clients:
        if name == "sagemaker":
            assert kwargs["endpoint_url"] == "https://api.sagemaker.us-east-1.amazonaws.com"
            assert kwargs["config"].retries == {"total_max_attempts": 1}
            assert kwargs["config"].proxies == {}


@pytest.mark.parametrize(
    "change",
    [
        "missing-review",
        "recreated",
        "config",
        "model",
        "pool-model",
        "network",
        "capture",
        "shadow",
        "weights",
        "multiple",
        "updating",
        "environment",
        "account",
        "region",
    ],
)
def test_changed_or_unreviewed_destination_never_receives_prompt(hosted, settings, change):
    config = reviewed(hosted)
    ep = hosted.sagemaker["describe_endpoint"]
    cfg = hosted.sagemaker["describe_endpoint_config"]
    model = hosted.sagemaker["describe_model"]
    if change == "missing-review":
        config = endpoint()
    elif change == "recreated":
        ep["CreationTime"] += timedelta(minutes=1)
    elif change == "config":
        ep["EndpointConfigName"] = "changed"
    elif change == "model":
        cfg["ProductionVariants"][0]["ModelName"] = "changed"
    elif change == "pool-model":
        cfg["ProductionVariants"][0]["InstancePools"] = [
            {"InstanceType": "ml.g5.xlarge", "Priority": 1, "ModelNameOverride": "changed"}
        ]
    elif change == "network":
        model["EnableNetworkIsolation"] = False
    elif change == "capture":
        cfg["DataCaptureConfig"] = {"EnableCapture": True}
    elif change == "shadow":
        cfg["ShadowProductionVariants"] = [{"ModelName": "shadow"}]
    elif change == "weights":
        ep["ProductionVariants"][0]["CurrentWeight"] = 0.5
    elif change == "multiple":
        cfg["ProductionVariants"].append({"ModelName": "another"})
    elif change == "updating":
        ep["EndpointStatus"] = "Updating"
    elif change == "environment":
        model["PrimaryContainer"]["Environment"]["PRIVATE_CANARY"] = "changed"
    elif change == "account":
        hosted.identity["Account"] = "999999999999"
    elif change == "region":
        model["ModelArn"] = model["ModelArn"].replace("us-east-1", "us-west-2")
    service = InferenceService(settings)
    service.register(config)
    with pytest.raises(InferenceError):
        service.complete(chat())
    assert not hosted.http
    assert service.requests()[0]["status"] == "failed"


def test_private_route_requires_sagemaker_service(hosted):
    config = reviewed(hosted)
    private = endpoint(config.aws.deployment.deployment_sha256, private=True)
    assert readiness(private)["ready_for_smoke_test"]
    hosted.endpoint["ServiceName"] = "com.amazonaws.us-east-1.bedrock-runtime"
    assert not readiness(private)["ready_for_smoke_test"]


def test_streaming_rejected_before_budget_hold_or_network(hosted, settings):
    service = InferenceService(settings)
    service.register(endpoint())
    with pytest.raises(InferenceError, match="stream=false") as error:
        service.streams.start(chat().model_copy(update={"stream": True}))
    assert error.value.before_reservation
    assert service.requests() == [] and not hosted.http and not hosted.calls


def test_timeout_is_not_retried_and_keeps_unknown_usage(hosted, settings):
    service = InferenceService(settings)
    service.register(reviewed(hosted))
    hosted.http_error = urllib.error.URLError("timeout")
    with pytest.raises(InferenceError):
        service.complete(chat())
    assert len(hosted.http) == 1
    record = service.requests()[0]
    assert record["status"] == "failed" and record.get("usage") is None


@pytest.mark.parametrize("field", ["base_url", "provider", "completion_limit_parameter"])
def test_invalid_destination_overrides_are_rejected(field):
    values = {
        "base_url": "https://attacker.invalid",
        "provider": "bedrock",
        "completion_limit_parameter": "max_completion_tokens",
    }
    data = endpoint().model_dump()
    data[field] = values[field]
    with pytest.raises(ValidationError):
        InferenceEndpoint.model_validate(data)


def test_fresh_signatures_and_parallel_reads_over_the_same_control_sockets(monkeypatch):
    import threading

    from botocore.awsrequest import AWSResponse
    from botocore.httpsession import URLLib3Session

    from faraday_compute.aws_inference import AwsConnection, AwsFailure, _loader_slot

    target = endpoint()
    gate = threading.Barrier(3, timeout=5)
    sent = []

    def send(pool, request):
        signed = request.headers["Authorization"]
        sent.append((pool, signed))
        if request.url == "https://sts.us-east-1.amazonaws.com/":
            raw = f"""<GetCallerIdentityResponse><GetCallerIdentityResult>
            <Account>{ACCOUNT}</Account><Arn>arn:aws:sts::{ACCOUNT}:assumed-role/test/worker</Arn>
            </GetCallerIdentityResult></GetCallerIdentityResponse>""".encode()
        else:
            assert request.url == "https://api.sagemaker.us-east-1.amazonaws.com/"
            gate.wait()
            raw = b"{}"
        response = AWSResponse(request.url, 200, {}, None)
        response._content = raw
        return response

    monkeypatch.setattr(URLLib3Session, "send", send)
    for name in ("AWS_DATA_PATH", "AWS_CA_BUNDLE", "AWS_PROFILE", "AWS_DEFAULT_PROFILE"):
        monkeypatch.delenv(name, raising=False)
    for name in ("AWS_CONFIG_FILE", "AWS_SHARED_CREDENTIALS_FILE"):
        monkeypatch.setenv(name, "/dev/null")
    monkeypatch.setenv("AWS_SECRET_ACCESS_KEY", "fixture")
    for key in ("FIRST", "SECOND"):
        monkeypatch.setenv("AWS_ACCESS_KEY_ID", key)
        with _loader_slot(target.aws) as slot:
            connection = AwsConnection(target, loader_slot=slot)
            connection.identity()
            # Even a warm connection must reject an incomplete description.
            with pytest.raises(AwsFailure, match="deployment"):
                connection.model_access()
            assert all(
                pool is slot.transport and key.encode() + b"/" in signed
                for pool, signed in sent[-4:]
            )
    assert len(sent) == 8 and sent[0][0] is sent[-1][0]


def test_warm_control_pool_is_bounded_and_never_handles_prompts_or_other_hosts(monkeypatch):
    from types import SimpleNamespace
    from unittest.mock import Mock

    from faraday_compute import aws_inference as iam

    constructor = Mock(side_effect=lambda **kw: Mock())
    monkeypatch.setattr(iam, "URLLib3Session", constructor)
    slot = iam._ControlSlot()
    target_aws = endpoint().aws
    slot.prepare(target_aws, 6)
    first = slot.transport
    slot.prepare(target_aws, 6)
    assert slot.transport is first
    for event, url in [
        ("before-send.sts.GetCallerIdentity", "https://sts.us-east-1.amazonaws.com.example/"),
        ("before-send.sagemaker.DescribeModel", "https://api.sagemaker.eu-west-2.amazonaws.com/"),
        ("before-send.sagemaker.InvokeEndpoint", "https://api.sagemaker.us-east-1.amazonaws.com/"),
    ]:
        with pytest.raises(iam.AwsFailure):
            slot.send(SimpleNamespace(url=url), event)
    first.send.assert_not_called()
    slot.prepare(target_aws.model_copy(update={"account_id": "999999999998"}), 6)
    first.close.assert_called_once()
    second = slot.transport
    slot.expires = 0
    slot.prepare(target_aws.model_copy(update={"account_id": "999999999998"}), 6)
    second.close.assert_called_once()
    assert constructor.call_count == 3
    assert constructor.call_args.kwargs["verify"] is True
    assert constructor.call_args.kwargs["proxies"] == {}


def test_custom_ca_keeps_original_sdk_transport(hosted, settings):
    hosted.ca_bundle = "/custom/ca.pem"
    config = reviewed(hosted)
    service = InferenceService(settings)
    try:
        service.register(config)
        service.complete(chat())
        assert len(hosted.http) == 1 and not hosted.transports
    finally:
        service.close()
