"""Customer accounts have independent regional SageMaker training and hosting limits."""

import asyncio
import json
from dataclasses import replace
from typing import get_args

import pytest
from botocore.exceptions import ClientError
from botocore.stub import Stubber
from test_access import access as access
from test_customer_compute import connect
from test_customer_verification import PIN, READS, ROOT, VERIFY
from test_customer_verification import bound as bound
from test_managed_sagemaker import ACCOUNT
from test_managed_sagemaker import aws_managed as aws_managed
from test_workspace_mcp import operator, refused, stdio, tool
from typer.testing import CliRunner

from faraday_compute.managed_cli import managed
from faraday_compute.managed_sagemaker_models import SageMakerInstance

# Training job usage, then endpoint usage. Never use Spot or notebook quotas.
CODES = ["L-56AE9D73", "L-D470D954", "L-B6D80D9C", "L-1928E07B"]
ARN = f"arn:aws:servicequotas:us-east-1:{ACCOUNT}:sagemaker/"
EXPECTED = {
    "region": "us-east-1",
    "instances": [
        {"instance_type": "ml.g6.xlarge", "training": 0, "serving": 2},
        {"instance_type": "ml.g5.xlarge", "training": "access_denied", "serving": "unavailable"},
    ],
}


def answer(code, value):
    return {
        "Quota": {
            "QuotaArn": ARN + code,
            "ServiceCode": "sagemaker",
            "QuotaCode": code,
            "GlobalQuota": False,
            "Value": value,
        }
    }


def simulate(cloud, monkeypatch):
    def read(**kwargs):
        cloud.calls.append(("get_service_quota", kwargs))
        code = kwargs["QuotaCode"]
        index = CODES.index(code)
        if index < 2:
            return answer(code, (0.0, 2.0)[index])
        raise ClientError(
            {
                "Error": {
                    "Code": "AccessDeniedException" if index == 2 else "NoSuchResourceException",
                    "Message": "private details " + ACCOUNT,
                }
            },
            "GetServiceQuota",
        )

    monkeypatch.setattr(cloud, "get_service_quota", read)


def assert_reads(cloud):
    assert [op for op, _ in cloud.calls] == READS + ["get_service_quota"] * 4
    assert [request for _, request in cloud.calls[4:]] == [
        {"ServiceCode": "sagemaker", "QuotaCode": code} for code in CODES
    ]


def test_quota_check_is_optional_and_read_only(bound, monkeypatch):
    _, runs, api, cloud, request = bound
    simulate(cloud, monkeypatch)
    headers = {PIN: runs.profile_sha256()}
    before = api.get(ROOT + "/catalog").json()
    plain = api.post(VERIFY, headers=headers, json={"model": request.model})
    assert plain.status_code == 200 and "gpu_quotas" not in plain.json()
    assert [op for op, _ in cloud.calls] == READS
    cloud.calls.clear()
    for extra in (
        {"region": "us-west-2"},
        {"instance_type": "ml.p5.48xlarge"},
        {"gpu_quotas": "false"},
        {"gpu_quotas": 1},
    ):
        assert (
            api.post(VERIFY, headers=headers, json={"gpu_quotas": True, **extra}).status_code == 422
        )
    assert api.post(VERIFY, headers={PIN: "0" * 64}, json={"gpu_quotas": True}).status_code == 409
    assert not cloud.calls
    reply = api.post(VERIFY, headers=headers, json={"gpu_quotas": True, "model": request.model})
    assert reply.status_code == 200, reply.text
    assert reply.headers["cache-control"] == "no-store"
    assert reply.json()["gpu_quotas"] == EXPECTED
    assert reply.json()["model_files"]["status"] == "present"
    assert "private" not in reply.text and ACCOUNT not in reply.text
    assert_reads(cloud)
    assert before == api.get(ROOT + "/catalog").json()
    assert not runs.list()["items"]


def test_quota_policy_is_offline_and_scoped_to_approved_types(bound, monkeypatch):
    _, runs, _, cloud, _ = bound
    runner = CliRunner()
    base = [str(runs.settings.managed_profile), "--workspace", "home", "--profile-sha256"]
    args = [*base, runs.profile_sha256()]
    assert runner.invoke(managed, ["quota-policy", *base, "0" * 64]).exit_code == 1
    policy = runner.invoke(managed, ["quota-policy", *args])
    assert policy.exit_code == 0, policy.output
    assert json.loads(policy.output) == {
        "Version": "2012-10-17",
        "Statement": [
            {
                "Action": "servicequotas:GetServiceQuota",
                "Effect": "Allow",
                "Resource": [ARN + code for code in CODES],
            }
        ],
    }
    assert not cloud.calls
    simulate(cloud, monkeypatch)
    result = runner.invoke(managed, ["verify-connection", *args, "--gpu-quotas"])
    assert result.exit_code == 0, result.output
    assert json.loads(result.output)["gpu_quotas"] == EXPECTED
    assert_reads(cloud)


def test_setup_mcp_uses_selected_aws_profile_before_activation(aws_managed, tmp_path, monkeypatch):
    seed, _, cloud, request = aws_managed
    path, result = connect(seed, cloud, monkeypatch, tmp_path)
    assert result.exit_code == 0
    settings = replace(seed.settings, managed_profile=path, apply_enabled=False)
    cloud.calls.clear()
    simulate(cloud, monkeypatch)

    async def exercise(remote):
        async with stdio(remote, settings) as client:
            catalog = await tool(client, "training_catalog")
            guide = await tool(client, "next_step", goal="train")
            assert guide["studio_path"] == "/studio/training?workspace=home"
            name = "verify_compute_connection"
            await refused(client, name, profile_sha256="0" * 64, gpu_quotas=True)
            assert not cloud.calls
            reply = await tool(
                client,
                name,
                model=request.model,
                gpu_quotas=True,
                profile_sha256=catalog["compute"]["profile_sha256"],
            )
            assert reply["customer_setup_only"] and reply["model_files"]["status"] == "present"
            assert reply["gpu_quotas"] == EXPECTED and ACCOUNT not in str(reply)
            assert not (await tool(client, "list_runs", kind="training"))["items"]

    with operator(settings) as remote:
        asyncio.run(exercise(remote))
    assert_reads(cloud)


def test_quota_client_uses_regional_endpoint_and_exact_sagemaker_codes(aws_managed, monkeypatch):
    from faraday_compute.managed_quotas import gpu_limits

    runs, _, cloud, _ = aws_managed
    backend = runs.controller.backend
    # Use the installed SDK's request and response schema without network access.
    cloud.session.set_credentials("local-test", "local-test")
    backend.session = cloud.session
    monkeypatch.setenv("AWS_ENDPOINT_URL_SERVICE_QUOTAS", "https://example.invalid")
    client = backend.client("service-quotas")
    assert client.meta.endpoint_url == "https://servicequotas.us-east-1.amazonaws.com"
    assert client.meta.config.retries["total_max_attempts"] == 1
    assert client.meta.config.proxies == {}
    assert client.meta.config.read_timeout <= 4
    codes = {
        "ml.g6.xlarge": CODES[:2],
        "ml.g5.xlarge": CODES[2:],
        "ml.g5.2xlarge": ["L-2D6DEB3C", "L-9614C779"],
        "ml.g6.2xlarge": ["L-A1025C0C", "L-98BDE811"],
        "ml.g5.4xlarge": ["L-FE869B40", "L-C1B9A48D"],
        "ml.g6.4xlarge": ["L-07B51BA0", "L-DFB10FDE"],
        "ml.g6e.2xlarge": ["L-D1AFBF6F", "L-F8D7F460"],
        "ml.g6e.4xlarge": ["L-945D83D8", "L-93531071"],
        "ml.g6e.8xlarge": ["L-812CA1D8", "L-96A28D02"],
        "ml.g5.8xlarge": ["L-43F5FC95", "L-065D610E"],
        "ml.g5.12xlarge": ["L-C6383286", "L-65C4BD00"],
        "ml.g6.12xlarge": ["L-50B5B169", "L-0A29AACF"],
        "ml.g6e.12xlarge": ["L-F70A2467", "L-60313EA3"],
        "ml.g7e.12xlarge": ["L-99850E94", "L-545CE6C9"],
        "ml.g7e.2xlarge": ["L-4BCBE0A9", "L-5AA715AC"],
        "ml.g7e.4xlarge": ["L-086A0843", "L-E0B29A94"],
        "ml.g7e.8xlarge": ["L-64ACD16E", "L-DFC87F45"],
        "ml.p5.4xlarge": ["L-C2764A80", "L-F19FE9CF"],
    }
    assert set(codes) == set(get_args(SageMakerInstance))
    # Each reviewed pool still observes the provider's five-choice limit.
    for pos in range(0, len(codes), 5):
        types = list(codes)[pos : pos + 5]
        backend.aws.instance_types = types
        with Stubber(client) as stub:
            for i, name in enumerate(types):
                for j, code in enumerate(codes[name]):
                    stub.add_response(
                        "get_service_quota",
                        answer(code, float(2 * i + j)),
                        {"ServiceCode": "sagemaker", "QuotaCode": code},
                    )
            report = gpu_limits(backend)
            stub.assert_no_pending_responses()
        assert report["instances"] == [
            {"instance_type": name, "training": 2 * i, "serving": 2 * i + 1}
            for i, name in enumerate(types)
        ]


def test_invalid_or_partial_limits_are_never_reported_as_capacity(bound, monkeypatch):
    _, runs, api, cloud, _ = bound
    from faraday_compute.managed_quotas import _limit

    backend = runs.controller.backend
    code = CODES[0]
    for fields in [
        {"QuotaArn": ARN.replace("us-east-1", "us-west-1") + code},
        {"QuotaArn": ARN.replace(ACCOUNT, "000000000000") + code},
        {"QuotaCode": CODES[1]},
        {"ServiceCode": "ec2"},
        {"QuotaAppliedAtLevel": "RESOURCE"},
        {"GlobalQuota": True},
        {"ErrorReason": {"ErrorMessage": "private"}},
        *(
            {"Value": value}
            for value in [True, None, -1, 2**31, 0.5, float("nan"), float("inf"), "2"]
        ),
    ]:
        item = answer(code, 3)
        item["Quota"].update(fields)
        monkeypatch.setattr(cloud, "get_service_quota", lambda item=item, **kwargs: item)
        assert _limit(backend, code) == "unavailable"

    def offline(**kwargs):
        raise OSError("private details")

    monkeypatch.setattr(cloud, "get_service_quota", offline)
    headers = {PIN: runs.profile_sha256()}
    result = api.post(VERIFY, headers=headers, json={"gpu_quotas": True})
    assert result.json()["status"] == "verified"
    assert "private" not in result.text
    assert all(
        row["training"] == row["serving"] == "unavailable"
        for row in result.json()["gpu_quotas"]["instances"]
    )
    cloud.calls.clear()
    simulate(cloud, monkeypatch)
    monkeypatch.setattr(cloud, "get_caller_identity", lambda: {"Account": "changed"})
    assert api.post(VERIFY, headers=headers, json={"gpu_quotas": True}).status_code == 409
    assert not cloud.calls


def test_mcp_rejects_missing_stale_or_unexpected_quota_data(bound, monkeypatch):
    from faraday_compute.mcp import compute
    from faraday_compute.mcp.operator import Problem

    _, runs, api, cloud, _ = bound
    simulate(cloud, monkeypatch)
    pin = runs.profile_sha256()
    receipt = api.post(VERIFY, headers={PIN: pin}, json={"gpu_quotas": True}).json()
    args = compute.VerifyConnection(profile_sha256=pin, gpu_quotas=True)

    async def catalog(*args):
        return {
            "available": True,
            "project": receipt["project"],
            "customer_compute": receipt["customer_compute"],
            "compute": {"profile_sha256": pin},
            "instance_choices": ["auto", "ml.g6.xlarge", "ml.g5.xlarge"],
            "compute_rate": {"gpu_rates": {"region": "us-east-1"}},
        }

    class Operator:
        async def request(self, *args, **kwargs):
            return receipt

    monkeypatch.setattr(compute.training, "training_catalog", catalog)
    for data in [
        None,
        {**EXPECTED, "account": ACCOUNT},
        {**EXPECTED, "region": "us-west-2"},
        {**EXPECTED, "instances": EXPECTED["instances"][::-1]},
        {
            **EXPECTED,
            "instances": [{**EXPECTED["instances"][0], "training": True}, EXPECTED["instances"][1]],
        },
    ]:
        receipt["gpu_quotas"] = data
        with pytest.raises(Problem):
            asyncio.run(compute.verify_compute_connection(Operator(), args))


def test_company_mcp_links_and_checks_only_the_bound_workspace(
    access, aws_managed, tmp_path, monkeypatch
):
    from fastapi.testclient import TestClient
    from test_mcp_budgets import read, session
    from test_workspaces import login

    from faraday_compute.api import create_app

    root = access[0]
    with TestClient(create_app(root), headers=login(access)) as api:
        space = api.post("/v1/workspaces", json={"name": "Approved AWS"}).json()["id"]
    runs, _, cloud, _ = aws_managed
    runs.profile.compute.aws.synthetic_only = True
    path, result = connect(runs, cloud, monkeypatch, tmp_path, space=space)
    assert result.exit_code == 0
    cloud.calls.clear()
    simulate(cloud, monkeypatch)
    app = create_app(replace(root, managed_profile=path, apply_enabled=False))

    async def exercise():
        async with session(access, app=app, read_only=True) as client:
            await read(client, "list_workspaces")
            plan = await read(client, "next_step", goal="train", workspace_id=space)
            assert plan["studio_path"] == f"/studio/training?workspace={space}"
            step = next(c for c in plan["calls"] if c["tool"] == "verify_compute_connection")
            assert step["arguments"]["workspace_id"] == space
            args = dict(step["arguments"], gpu_quotas=True)
            assert (await client.call(step["tool"], {**args, "workspace_id": "home"})).is_error
            assert not cloud.calls
            report = await read(client, step["tool"], **args)
            assert report["gpu_quotas"] == EXPECTED
            assert report["customer_compute"]["workspace"] == space
            assert ACCOUNT not in str(report)

    with TestClient(app):
        asyncio.run(exercise())
    assert_reads(cloud)
