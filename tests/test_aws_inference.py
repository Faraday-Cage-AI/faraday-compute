import copy
import io
import json
import socket
import ssl
import urllib.error
import urllib.request
from contextlib import closing
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import pytest
from botocore.credentials import Credentials, RefreshableCredentials
from botocore.exceptions import ClientError, CredentialRetrievalError
from botocore.stub import Stubber
from fastapi.testclient import TestClient
from pydantic import ValidationError
from typer.testing import CliRunner

from faraday_compute import aws_inference
from faraday_compute.api import create_app
from faraday_compute.aws_inference import AwsConnection, policy_digest, readiness
from faraday_compute.cli import app
from faraday_compute.inference import InferenceError, InferenceService
from faraday_compute.inference_budget import InferenceBudget
from faraday_compute.inference_models import ChatRequest, InferenceEndpoint, InferenceSetup

ACCOUNT = "123456789012"
MODEL = "openai.gpt-oss-120b-1:0"
POLICY = {
    "Version": "2012-10-17",
    "Statement": [
        {"Effect": "Allow", "Action": "bedrock:InvokeModel", "Resource": "*", "Principal": "*"}
    ],
}


def endpoint(private=False, **changes):
    aws = {"region": "us-east-1", "account_id": ACCOUNT}
    if private:
        aws["private_route"] = {
            "vpc_id": "vpc-12345678",
            "endpoint_id": "vpce-12345678",
            "policy_sha256": policy_digest(POLICY),
        }
    return InferenceEndpoint.model_validate(
        {
            "name": "aws-model",
            "budget": "fixture-budget",
            "provider": "bedrock",
            "base_url": "https://bedrock-runtime.us-east-1.amazonaws.com/openai/v1",
            "model": MODEL,
            "model_revision": "synthetic-test",
            "aws": aws,
            "completion_limit_parameter": "max_completion_tokens",
            "data_policy_ref": "Synthetic fixtures only",
            "limits": {"max_requests": 3},
            **changes,
        }
    )


def chat():
    return ChatRequest(model="aws-model", messages=[{"role": "user", "content": "prompt-canary"}])


@pytest.fixture
def aws(monkeypatch, settings):
    """No AWS credentials, network or real model calls can be used by these tests."""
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
    state = SimpleNamespace(
        calls=[],
        profiles=[],
        clients=[],
        http=[],
        probes=[],
        configs=[],
        loaders=[],
        transports=[],
        errors={},
        credentials=Credentials("ASIAFIRST", "secret-canary", "token-canary"),
        identity={"Account": ACCOUNT, "Arn": f"arn:aws:sts::{ACCOUNT}:assumed-role/inference/test"},
        availability={
            "modelId": MODEL,
            "authorizationStatus": "AUTHORIZED",
            "regionAvailability": "AVAILABLE",
            "entitlementAvailability": "AVAILABLE",
            "agreementAvailability": {"status": "AVAILABLE"},
        },
        model_details={
            "modelId": MODEL,
            "modelArn": f"arn:aws:bedrock:us-east-1::foundation-model/{MODEL}",
            "inferenceTypesSupported": ["ON_DEMAND"],
        },
        endpoint={
            "VpcEndpointId": "vpce-12345678",
            "VpcId": "vpc-12345678",
            "OwnerId": ACCOUNT,
            "State": "available",
            "VpcEndpointType": "Interface",
            "ServiceName": "com.amazonaws.us-east-1.bedrock-runtime",
            "PrivateDnsEnabled": True,
            "PolicyDocument": json.dumps(POLICY),
            "NetworkInterfaceIds": ["eni-12345678"],
        },
        interfaces=[
            {
                "NetworkInterfaceId": "eni-12345678",
                "VpcId": "vpc-12345678",
                "OwnerId": ACCOUNT,
                "PrivateIpAddresses": [{"PrivateIpAddress": "10.1.2.3"}],
            }
        ],
        dns=["10.1.2.3"],
        tls_error=False,
        http_error=None,
    )

    class Client:
        def __init__(self, service):
            self.service = service
            self.meta = SimpleNamespace(
                events=SimpleNamespace(
                    register=lambda name, fn: state.transports.append((name, fn))
                )
            )

        def close(self):
            pass

        def __getattr__(self, operation):
            # An unexpected AWS write, inference or discovery API fails the test.
            responses = {
                "get_caller_identity": state.identity,
                "get_foundation_model_availability": state.availability,
                "get_foundation_model": {"modelDetails": state.model_details},
                "describe_vpc_endpoints": {"VpcEndpoints": [state.endpoint]},
                "describe_network_interfaces": {"NetworkInterfaces": state.interfaces},
                **getattr(state, "sagemaker", {}),
            }
            assert operation in responses

            def call(**kwargs):
                state.calls.append((self.service, operation, kwargs))
                if operation in state.errors:
                    raise ClientError(
                        {
                            "Error": {
                                "Code": state.errors[operation],
                                "Message": "sensitive-aws-error-canary",
                            }
                        },
                        operation,
                    )
                return copy.deepcopy(responses[operation])

            return call

    class Session:
        def __init__(self, profile=None):
            state.profiles.append(profile)

        def set_config_variable(self, name, value):
            state.configs.append((name, value))

        def get_config_variable(self, name):
            if name == "ca_bundle":
                return getattr(state, "ca_bundle", None)
            assert name == "data_path"
            return getattr(state, "data_path", None)

        def register_component(self, name, component):
            assert name == "data_loader"
            state.loaders.append(component)

        def get_credentials(self):
            return state.credentials

        def create_client(self, service, **kwargs):
            state.clients.append((service, kwargs))
            return Client(service)

    class Response(io.BytesIO):
        headers = {"x-amzn-requestid": "synthetic-request"}

    def open_request(opener, request, **kwargs):
        state.http.append((request, opener.handlers, kwargs))
        if state.http_error:
            raise state.http_error
        return Response(
            json.dumps(
                {
                    "choices": [
                        {
                            "message": getattr(state, "message", {"content": "answer-canary"}),
                            "finish_reason": "stop",
                        }
                    ],
                    "usage": {"prompt_tokens": 5, "completion_tokens": 2},
                }
            ).encode()
        )

    def probe(self, address=None):
        state.probes.append((self.host, address))
        if state.tls_error:
            raise aws_inference.AwsFailure("tls")

    monkeypatch.setattr(aws_inference.botocore.session, "Session", Session)
    monkeypatch.setattr(urllib.request.OpenerDirector, "open", open_request)
    monkeypatch.setattr(AwsConnection, "tls_probe", probe)
    monkeypatch.setattr(
        socket,
        "getaddrinfo",
        lambda *a, **kw: [
            (socket.AF_INET, socket.SOCK_STREAM, 6, "", (ip, 443)) for ip in state.dns
        ],
    )
    return state


def test_offline_registration_preview_access_plan_and_authenticated_api(aws, settings):
    service = InferenceService(settings)
    service.register(endpoint(private=True))
    assert service.endpoints()[0]["credential_configured"] is None
    assert service.preview(chat())["provider_requests_made"] == 0
    plan = service.aws_access_plan("aws-model")
    assert plan["resources_changed"] == 0
    statement = plan["runtime_policy"]["Statement"][0]
    assert statement["Resource"] == f"arn:aws:bedrock:us-east-1::foundation-model/{MODEL}"
    assert statement["Condition"]["StringEquals"]["aws:SourceVpce"] == "vpce-12345678"
    assert plan["readiness_policy"]["Statement"][0]["Resource"] == "*"
    assert plan["readiness_policy"]["Statement"][1] == {
        "Effect": "Allow",
        "Action": "bedrock:GetFoundationModel",
        "Resource": f"arn:aws:bedrock:us-east-1::foundation-model/{MODEL}",
        "Condition": {"StringEquals": {"aws:RequestedRegion": "us-east-1"}},
    }
    with TestClient(create_app(settings)) as client:
        assert client.post("/v1/inference/endpoints/aws-model/readiness").status_code == 401
        client.headers["Authorization"] = f"Bearer {settings.token}"
        assert client.get("/v1/inference/endpoints/aws-model/access-plan").json() == plan
        assert (
            client.post(
                "/v1/inference/access-plan", json=endpoint(private=True).model_dump()
            ).json()
            == plan
        )
        assert not aws.profiles and not aws.calls and not aws.http
        result = client.post("/v1/inference/endpoints/aws-model/readiness")
        assert result.status_code == 200
        assert result.headers["Cache-Control"] == "no-store"
        assert result.json()["state"] == "privately_verified"
    assert service.requests() == []
    assert service.endpoint("aws-model")["requests_remaining"] == 3
    assert not aws.http


def test_sigv4_account_snapshot_rotation_and_no_secret_storage(aws, settings):
    config = endpoint(aws={"region": "us-east-1", "account_id": ACCOUNT, "profile": "dev-sso"})
    service = InferenceService(settings)
    service.register(config)
    for key in ["ASIAFIRST", "ASIASECOND"]:
        aws.credentials = Credentials(key, "secret-canary", "token-canary")
        assert service.complete(chat())["usage"]["total_tokens"] == 7
        request, handlers, _ = aws.http[-1]
        assert request.full_url == config.base_url + "/chat/completions"
        auth = request.get_header("Authorization")
        assert f"Credential={key}/" in auth and "/us-east-1/bedrock/aws4_request" in auth
        assert "SignedHeaders=content-type;host;x-amz-date;x-amz-security-token" in auth
        assert request.get_header("X-amz-security-token") == "token-canary"
        assert request.get_header("Host") == "bedrock-runtime.us-east-1.amazonaws.com"
        assert json.loads(request.data)["max_completion_tokens"] == 512
        assert not any(type(h) is urllib.request.HTTPRedirectHandler for h in handlers)
        assert aws.clients[-1][1]["aws_access_key_id"] == key
    assert aws.profiles == ["dev-sso", "dev-sso"]
    for service_name, kwargs in aws.clients:
        assert service_name in {"sts", "bedrock"}
        assert kwargs["endpoint_url"] == f"https://{service_name}.us-east-1.amazonaws.com"
        assert kwargs["region_name"] == "us-east-1"
        assert kwargs["config"].signature_version == "v4"
        assert kwargs["config"].proxies == {}
        assert kwargs["config"].retries == {"total_max_attempts": 1}
    data = json.dumps(service.requests() + service.endpoints())
    for secret in (
        "ASIAFIRST",
        "ASIASECOND",
        "secret-canary",
        "token-canary",
        "prompt-canary",
        "answer-canary",
    ):
        assert secret not in data
    assert len(aws.http) == 2


def test_temporary_credentials_refresh_and_expiry_fail_closed(aws, settings):
    refreshed = []

    def renew():
        refreshed.append(True)
        return {
            "access_key": "ASIAREFRESHED",
            "secret_key": "refreshed-secret",
            "token": "refreshed-token",
            "expiry_time": (datetime.now(UTC) + timedelta(hours=1)).isoformat(),
        }

    aws.credentials = RefreshableCredentials.create_from_metadata(
        metadata={
            "access_key": "ASIAEXPIRED",
            "secret_key": "old-secret",
            "token": "old-token",
            "expiry_time": (datetime.now(UTC) - timedelta(hours=1)).isoformat(),
        },
        refresh_using=renew,
        method="assume-role",
    )
    service = InferenceService(settings)
    service.register(endpoint())
    service.complete(chat())
    assert refreshed == [True]
    assert "ASIAREFRESHED/" in aws.http[0][0].get_header("Authorization")
    assert aws.clients[0][1]["aws_access_key_id"] == "ASIAREFRESHED"
    aws.errors["get_caller_identity"] = "ExpiredToken"
    with pytest.raises(InferenceError, match="expired"):
        service.complete(chat())
    assert len(aws.http) == 1
    assert service.requests()[0]["status"] == "failed"


@pytest.mark.parametrize(
    "kind",
    ["wrong-account", "missing", "denied", "refresh-error", "expired-refresh", "denied-refresh"],
)
def test_identity_failures_do_not_dispatch_or_echo_aws_errors(aws, settings, kind):
    if kind == "wrong-account":
        aws.identity["Account"] = "999999999999"
    elif kind == "missing":
        aws.credentials = None
    elif kind == "denied":
        aws.errors["get_caller_identity"] = "AccessDenied"
    else:

        def fail():
            if kind == "expired-refresh":
                raise RuntimeError("Credentials were refreshed but remain expired: secret-canary")
            if kind == "denied-refresh":
                raise ClientError(
                    {"Error": {"Code": "ExpiredToken", "Message": "secret-canary"}}, "AssumeRole"
                )
            raise CredentialRetrievalError(provider="test", error_msg="secret-canary")

        aws.credentials = SimpleNamespace(get_frozen_credentials=fail)
    service = InferenceService(settings)
    service.register(endpoint())
    with pytest.raises(InferenceError) as error:
        service.complete(chat())
    assert "canary" not in str(error.value)
    assert not aws.http
    assert service.requests()[0]["status"] == "failed"
    assert service.endpoint("aws-model")["requests_remaining"] == 2
    result = service.aws_readiness("aws-model")
    assert result["state"] == "configured"
    assert result["identity"]["status"] == "blocked"
    assert result["model_access"]["status"] == "not_checked"
    assert "canary" not in json.dumps(result)


@pytest.mark.parametrize(
    "change", ["region", "entitlement", "authorization", "agreement", "denied", "missing-model"]
)
def test_model_access_checks_are_not_paid_probes_or_fallbacks(aws, change):
    if change == "region":
        aws.availability["regionAvailability"] = "NOT_AVAILABLE"
    elif change == "entitlement":
        aws.availability["entitlementAvailability"] = "NOT_AVAILABLE"
    elif change == "authorization":
        aws.availability["authorizationStatus"] = "NOT_AUTHORIZED"
    elif change == "agreement":
        aws.availability["agreementAvailability"] = {
            "status": "PENDING",
            "errorMessage": "secret-canary",
        }
    else:
        aws.errors["get_foundation_model_availability"] = (
            "AccessDeniedException" if change == "denied" else "ResourceNotFoundException"
        )
    result = readiness(endpoint())
    assert result["state"] == "reachable"
    assert not result["ready_for_smoke_test"]
    assert result["model_access"]["status"] == "blocked"
    assert result["model_requests_made"] == 0
    assert result["route"]["private"] is False
    assert not aws.http
    assert "canary" not in json.dumps(result)
    assert aws.calls[-1] == ("bedrock", "get_foundation_model_availability", {"modelId": MODEL})


def test_canonical_bedrock_availability_preserves_the_exact_invocation_model(aws, settings):
    # Observed from AWS on 2026-12-10: availability omits :0 while the catalog retains it.
    aws.availability["modelId"] = MODEL.removesuffix(":0")
    result = readiness(endpoint())
    assert result["ready_for_smoke_test"] and result["model_requests_made"] == 0
    assert not aws.http
    assert aws.calls[-1] == ("bedrock", "get_foundation_model", {"modelIdentifier": MODEL})
    service = InferenceService(settings)
    service.register(endpoint())
    service.complete(chat())
    assert len(aws.http) == 1
    assert json.loads(aws.http[0][0].data)["model"] == MODEL


def test_bedrock_answer_excludes_reasoning_and_keeps_provider_usage(aws, settings):
    aws.message = {"content": "<reasoning>synthetic-canary</reasoning>4"}
    service = InferenceService(settings)
    service.register(endpoint())
    try:
        result = service.complete(chat())
        assert result["choices"][0]["message"]["content"] == "4"
        assert result["usage"] == {"prompt_tokens": 5, "completion_tokens": 2, "total_tokens": 7}
        assert result["faraday"]["budget"]["held_usd"] == "0.010000"
    finally:
        service.close()


def test_incomplete_bedrock_reasoning_fails_and_retains_the_budget_hold(aws, settings):
    aws.message = {"content": "<reasoning>synthetic-canary</reas"}
    service = InferenceService(settings)
    service.register(endpoint())
    try:
        with pytest.raises(InferenceError, match="valid response") as error:
            service.complete(chat())
        receipt = service.request(error.value.request_id)
        assert receipt["status"] == "failed" and receipt["usage"] is None
        assert receipt["budget"]["held_usd"] == "0.010000"
        assert "synthetic-canary" not in json.dumps(receipt)
    finally:
        service.close()


@pytest.mark.parametrize("change", ["id", "region", "model-arn", "profile-only", "denied"])
def test_bedrock_catalog_must_confirm_exact_regional_on_demand_model(aws, change):
    if change == "id":
        aws.model_details["modelId"] = "openai.other-model:0"
    elif change == "region":
        aws.model_details["modelArn"] = f"arn:aws:bedrock:us-east-2::foundation-model/{MODEL}"
    elif change == "model-arn":
        aws.model_details["modelArn"] = "arn:aws:bedrock:us-east-1::foundation-model/other.model:0"
    elif change == "profile-only":
        aws.model_details["inferenceTypesSupported"] = ["INFERENCE_PROFILE"]
    else:
        aws.errors["get_foundation_model"] = "AccessDeniedException"
    result = readiness(endpoint())
    assert result["model_access"]["status"] == "blocked"
    assert not result["ready_for_smoke_test"] and result["model_requests_made"] == 0
    assert not aws.http


@pytest.mark.parametrize("returned_id", ["openai.other-model", MODEL[:-1] + "1", "us." + MODEL])
def test_bedrock_availability_does_not_alias_other_models_or_profiles(aws, returned_id):
    aws.availability["modelId"] = returned_id
    result = readiness(endpoint())
    assert result["model_access"]["status"] == "blocked"
    assert not result["ready_for_smoke_test"] and not aws.http
    assert not any(call[1] == "get_foundation_model" for call in aws.calls)


def test_private_route_observation_and_dispatch_are_pinned(aws, settings):
    config = endpoint(private=True)
    result = readiness(config)
    assert result["state"] == "privately_verified"
    assert result["ready_for_smoke_test"]
    assert aws.probes == [("bedrock-runtime.us-east-1.amazonaws.com", "10.1.2.3")]
    service = InferenceService(settings)
    service.register(config)
    service.complete(chat())
    handler = next(h for h in aws.http[0][1] if isinstance(h, aws_inference.PinnedHTTPSHandler))
    assert handler.address == "10.1.2.3"
    assert handler._context.verify_mode == ssl.CERT_REQUIRED
    assert handler._context.check_hostname


@pytest.mark.parametrize(
    "field,value",
    [
        ("PrivateDnsEnabled", False),
        ("VpcId", "vpc-87654321"),
        ("OwnerId", "999999999999"),
        ("ServiceName", "com.amazonaws.us-west-2.bedrock-runtime"),
        ("State", "pending"),
        ("VpcEndpointType", "Gateway"),
        ("NetworkInterfaceIds", []),
        ("PolicyDocument", "not-json"),
    ],
)
def test_invalid_private_endpoint_blocks_without_public_fallback(aws, settings, field, value):
    aws.endpoint[field] = value
    service = InferenceService(settings)
    service.register(endpoint(private=True))
    assert service.aws_readiness("aws-model")["route"]["status"] == "blocked"
    with pytest.raises(InferenceError):
        service.complete(chat())
    assert not aws.http and not aws.probes


@pytest.mark.parametrize("dns", [["10.1.2.3", "54.1.2.3"], []])
def test_dns_must_match_only_selected_endpoint_interfaces(aws, settings, dns):
    aws.dns = dns
    service = InferenceService(settings)
    service.register(endpoint(private=True))
    assert service.aws_readiness("aws-model")["route"]["code"] == "dns"
    with pytest.raises(InferenceError, match="DNS"):
        service.complete(chat())
    assert not aws.http and not aws.probes


def test_policy_review_and_tls_are_distinct_from_configuration(aws, settings):
    data = endpoint(private=True).model_dump()
    data["aws"]["private_route"]["policy_sha256"] = None
    config = InferenceEndpoint.model_validate(data)
    result = readiness(config)
    assert result["state"] == "reachable"
    assert result["route"]["policy_review"] == "required"
    assert result["route"]["policy_sha256"] == policy_digest(POLICY)
    assert not result["ready_for_smoke_test"]
    service = InferenceService(settings)
    service.register(config)
    with pytest.raises(InferenceError, match="policy"):
        service.complete(chat())
    assert not aws.http
    aws.tls_error = True
    result = readiness(endpoint(private=True))
    assert result["state"] == "configured"
    assert result["route"]["code"] == "tls"


def test_private_tls_preserves_hostname_and_does_not_resolve_again(monkeypatch):
    calls = []
    sock = SimpleNamespace(close=lambda: calls.append("closed"))
    monkeypatch.setattr(
        socket, "create_connection", lambda address, **kw: calls.append(address) or sock
    )
    connection = aws_inference.PinnedHTTPSConnection(
        "bedrock-runtime.us-east-1.amazonaws.com", address="10.1.2.3", timeout=3
    )

    class Context:
        def wrap_socket(self, actual, *, server_hostname):
            assert actual is sock
            calls.append(server_hostname)
            raise ssl.SSLCertVerificationError("untrusted fixture")

    connection._context = Context()
    with pytest.raises(ssl.SSLCertVerificationError):
        connection.connect()
    assert calls == [("10.1.2.3", 443), "bedrock-runtime.us-east-1.amazonaws.com", "closed"]


@pytest.mark.parametrize(
    ("private", "status", "code"),
    [
        (False, 429, "aws_throttled"),
        (False, 408, "aws_runtime_timeout"),
        (False, 504, "aws_runtime_timeout"),
        (False, 503, "aws_runtime_busy"),
        (False, 500, "aws_runtime_error"),
        (False, 400, "aws_runtime_rejected"),
        (False, 302, "aws_runtime_http"),
        (True, 503, "aws_runtime_busy"),
    ],
)
def test_runtime_http_error_is_classified_without_retry_or_data(
    aws, settings, private, status, code
):
    service = InferenceService(settings)
    service.register(endpoint(private=private))
    body = io.BytesIO(b"secret-body-canary")
    aws.http_error = urllib.error.HTTPError(
        "https://secret-canary", status, "message-canary", {"x-error": "header-canary"}, body
    )
    with pytest.raises(InferenceError) as error:
        service.complete(chat())
    assert error.value.status == 502 and error.value.code == code
    receipt = service.request(error.value.request_id)
    assert receipt["failure_code"] == code and receipt["status"] == "failed"
    assert "canary" not in str(error.value) + str(receipt)
    assert body.closed and len(aws.http) == 1 and len(service.requests()) == 1


def test_aws_attempt_limits_and_ambiguous_errors_still_count_once(aws, settings):
    service = InferenceService(settings)
    service.register(endpoint(limits={"max_requests": 1}))
    aws.http_error = urllib.error.HTTPError("url", 302, "secret-canary", {}, None)
    with pytest.raises(InferenceError) as error:
        service.complete(chat())
    assert "canary" not in str(error.value)
    assert len(aws.http) == 1
    with pytest.raises(InferenceError, match="allowance"):
        service.complete(chat())
    assert len(aws.http) == 1
    assert len(aws.calls) == 3  # Identity, availability and exact catalog model; one attempt.


@pytest.mark.parametrize(
    "changes",
    [
        {"api_key_env": "KEY"},
        {"provider": "custom"},
        {"base_url": "https://bedrock-runtime.us-west-2.amazonaws.com/openai/v1"},
        {"model": "us.anthropic.test-v1:0"},
        {"model": "arn:aws:bedrock:us-east-1:123456789012:inference-profile/test"},
        {
            "aws": {
                "region": "us-east-1",
                "account_id": ACCOUNT,
                "aws_secret_access_key": "secret-canary",
            }
        },
    ],
)
def test_iam_contract_rejects_ambiguous_credentials_and_destinations(changes):
    with pytest.raises(ValidationError):
        endpoint(**changes)


def test_configuration_and_cli_are_offline_until_explicit_check(
    aws, settings, monkeypatch, tmp_path
):
    setup = InferenceSetup(
        name="aws-model",
        provider="bedrock",
        model=MODEL,
        model_revision="test",
        aws={"region": "us-east-1", "account_id": ACCOUNT},
        data_policy_ref="synthetic",
    )
    assert setup.endpoint().api_key_env is None
    monkeypatch.setenv("FARADAY_DATA_DIR", str(settings.data_dir))
    file = tmp_path / "endpoint.json"
    file.write_text(setup.endpoint().model_dump_json())
    runner = CliRunner()
    assert runner.invoke(app, ["inference", "register", str(file)]).exit_code == 0
    plan = runner.invoke(app, ["inference", "access-plan", "aws-model"])
    assert plan.exit_code == 0 and json.loads(plan.stdout)["resources_changed"] == 0
    assert not aws.calls and not aws.http
    result = runner.invoke(app, ["inference", "check-aws", "aws-model"])
    assert result.exit_code == 0 and json.loads(result.stdout)["state"] == "reachable"
    aws.errors["get_caller_identity"] = "AccessDenied"
    result = runner.invoke(app, ["inference", "check-aws", "aws-model"])
    assert result.exit_code == 1 and json.loads(result.stdout)["identity"]["code"] == "denied"
    assert not aws.http


def test_actual_sdk_clients_use_fixed_regional_routes_and_modeled_read_calls(monkeypatch):
    # Exercise installed SDK configuration and operation shapes without reading host credentials.
    session = aws_inference.botocore.session.Session()
    session.set_credentials("ASIAFIXTURE", "fixture-secret", "fixture-token")
    monkeypatch.setenv("AWS_ENDPOINT_URL", "https://must-not-be-used.invalid")
    monkeypatch.setenv("AWS_BEARER_TOKEN_BEDROCK", "must-not-be-used")
    connection = AwsConnection(endpoint())
    connection.session = session
    connection.credentials = session.get_credentials().get_frozen_credentials()
    with closing(connection.client("sts")) as sts, closing(connection.client("bedrock")) as bedrock:
        assert sts.meta.endpoint_url == "https://sts.us-east-1.amazonaws.com"
        assert bedrock.meta.endpoint_url == "https://bedrock.us-east-1.amazonaws.com"
        assert bedrock.meta.config.signature_version == "v4"
        with Stubber(sts) as sts_stub, Stubber(bedrock) as model_stub:
            sts_stub.add_response(
                "get_caller_identity",
                {
                    "Account": ACCOUNT,
                    "Arn": f"arn:aws:sts::{ACCOUNT}:assumed-role/inference/test",
                    "UserId": "TEST",
                },
                {},
            )
            model_stub.add_response(
                "get_foundation_model_availability",
                {
                    "modelId": MODEL,
                    "authorizationStatus": "AUTHORIZED",
                    "regionAvailability": "AVAILABLE",
                    "entitlementAvailability": "AVAILABLE",
                    "agreementAvailability": {"status": "AVAILABLE"},
                },
                {"modelId": MODEL},
            )
            model_stub.add_response(
                "get_foundation_model",
                {
                    "modelDetails": {
                        "modelId": MODEL,
                        "modelArn": f"arn:aws:bedrock:us-east-1::foundation-model/{MODEL}",
                        "inferenceTypesSupported": ["ON_DEMAND"],
                    }
                },
                {"modelIdentifier": MODEL},
            )
            monkeypatch.setattr(aws_inference.botocore.session, "Session", lambda **kw: session)
            monkeypatch.setattr(
                connection, "client", lambda name: sts if name == "sts" else bedrock
            )
            assert connection.identity()["account_id"] == ACCOUNT
            assert connection.model_access()["status"] == "available"
            sts_stub.assert_no_pending_responses()
            model_stub.assert_no_pending_responses()
