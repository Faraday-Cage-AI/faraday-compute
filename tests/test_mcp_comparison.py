"""The same SDK and stateless Lambda path as the deployed service, with in-memory S3."""

import io
import json
import time
from types import SimpleNamespace

import pytest
from botocore.exceptions import ClientError
from pydantic import ValidationError

from faraday_compute.mcp import lambda_transport
from faraday_compute.mcp.comparison import Comparison, Plan


def error(code):
    return ClientError({"Error": {"Code": code}}, "comparison")


class Storage(dict):
    def get_object(self, *, Bucket, Key):
        if Key not in self:
            raise error("AccessDenied")
        return {"Body": io.BytesIO(self[Key])}

    def list_objects_v2(self, *, Bucket, Prefix, MaxKeys):
        return {"Contents": [{"Key": k} for k in self if k.startswith(Prefix)][:MaxKeys]}

    def put_object(self, *, Bucket, Key, IfNoneMatch, ServerSideEncryption, Body):
        assert Bucket == "private" and IfNoneMatch == "*" and ServerSideEncryption == "AES256"
        if Key in self:
            raise error("PreconditionFailed")
        self[Key] = Body


@pytest.fixture()
def study(monkeypatch):
    plan = Plan(
        workspace="one",
        run="abc",
        train_rows=287,
        test_rows=128,
        manifest_sha256="b" * 64,
        test_sha256="c" * 64,
        expires_at=int(time.time()) + 3600,
        ceiling_cents=100,
        arms={
            key: dict(provider=key, compute="gpu", model="Qwen/Qwen3-14B", ceiling_cents=50)
            for key in ["aws", "shade"]
        },
    )
    store = Storage()
    comparison = Comparison(store, "private", f"jobs/{plan.digest}/", plan)
    monkeypatch.setattr(lambda_transport, "deployed", lambda: comparison)
    return comparison


def test_quote_binds_all_providers_and_budget(study):
    values = study.plan.model_dump()
    with pytest.raises(ValidationError):
        Plan.model_validate({**values, "ceiling_cents": 99})
    values["arms"]["aws"]["compute"] = "other"
    assert Plan.model_validate(values).digest != study.plan.digest
    for update in (
        {"ceiling_cents": 101},
        {"approve": False},
        {"approve": "true"},
        {"run": "def"},
        {"quote_sha256": "a" * 64},
        {"script": "not supported"},
    ):
        with pytest.raises(ValueError):
            study.handle("start_comparison", {**study.ticket, **update})
    assert not study.s3


def test_claim_once_expire_and_mismatch(study, monkeypatch):
    assert not study.claim("aws")
    assert study.handle("start_comparison", study.ticket)["new"]
    assert not study.handle("start_comparison", study.ticket)["new"]
    assert not study.claim("unknown")
    assert study.claim("aws")
    assert not study.claim("aws")
    assert study.status()["requested"]
    with monkeypatch.context() as m:
        m.setattr(time, "time", lambda: study.plan.expires_at)
        assert not study.claim("shade")
        with pytest.raises(ValueError):
            study.handle("start_comparison", study.ticket)
        assert study.status()["expired"]
    study.s3[study.prefix + "request.json"] = b"{}"
    with pytest.raises(ValueError):
        study.claim("shade")


def test_results_must_match_all_rows_and_budget(study):
    study.handle("start_comparison", study.ticket)
    key = study.prefix + "results/aws.json"
    metrics = dict(
        correct=120,
        total=128,
        p50_ms=20.0,
        p95_ms=50.0,
        inference_usd=0.003,
        total_usd=0.2,
        basis="gpu_active",
        evidence_sha256="d" * 64,
    )
    receipt = dict(
        quote_sha256=study.plan.digest,
        test_sha256=study.plan.test_sha256,
        arm="aws",
        phase="completed",
        metrics=metrics,
    )
    study.s3[key] = json.dumps(receipt).encode()
    assert study.status()["arms"] == {"aws": receipt, "shade": {"phase": "queued"}}
    for patch in (
        {"test_sha256": "e" * 64},
        {"arm": "shade"},
        {"metrics": None},
        {"phase": "training"},
        {"raw": "private"},
        *(
            {"metrics": {**metrics, **bad}}
            for bad in (
                {"correct": 129},
                {"total": 127},
                {"p50_ms": 51.0},
                {"total_usd": 0.51},
                {"inference_usd": 0.21},
                {"total_usd": float("nan")},
            )
        ),
    ):
        study.s3[key] = json.dumps({**receipt, **patch}).encode()
        with pytest.raises(ValueError):
            study.status()
    study.s3[key] = b" " * 65537
    with pytest.raises(ValueError):
        study.status()


def test_real_sdk_over_invoke_transport(study, monkeypatch):
    arn = "arn:aws:lambda:us-east-1:123456789012:function:faraday:1"

    def invoke(*, FunctionName, InvocationType, Payload):
        assert FunctionName == arn and InvocationType == "RequestResponse"
        result = lambda_transport.handler(json.loads(Payload), None)
        return {"Payload": io.BytesIO(json.dumps(result).encode())}

    def client(service, region_name, config):
        assert config.retries["total_max_attempts"] == 1
        assert service == "lambda" and region_name == "us-east-1"
        return SimpleNamespace(invoke=invoke)

    monkeypatch.setattr(
        lambda_transport.botocore.session,
        "get_session",
        lambda: SimpleNamespace(create_client=client),
    )
    requests = [
        (
            "initialize",
            dict(
                protocolVersion="2025-11-25",
                capabilities={},
                clientInfo={"name": "client", "version": "1"},
            ),
        ),
        ("tools/list", {}),
        ("tools/call", dict(name="quote_comparison", arguments={})),
        ("tools/call", dict(name="start_comparison", arguments={"secret": "never-echo"})),
        ("tools/call", dict(name="start_comparison", arguments=study.ticket)),
        ("tools/call", dict(name="comparison_status", arguments={})),
    ]
    stream = [
        json.dumps(dict(jsonrpc="2.0", id=i, method=m, params=p)).encode()
        for i, (m, p) in enumerate(requests)
    ]
    output = io.StringIO()
    lambda_transport.relay(arn, stream, output)
    assert "never-echo" not in output.getvalue()
    results = [json.loads(row)["result"] for row in output.getvalue().splitlines()]
    assert len(results[1]["tools"]) == 3
    assert results[2]["structuredContent"]["quote_sha256"] == study.plan.digest
    assert results[3]["isError"]
    assert results[4]["structuredContent"]["new"]
    assert results[5]["structuredContent"]["requested"]
    with pytest.raises(ValueError):
        lambda_transport.relay(arn[:-2], [], output)
