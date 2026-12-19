"""The same SDK and stateless Lambda path as the deployed service, with in-memory S3."""

import datetime
import hashlib
import io
import json
import time
from types import SimpleNamespace

import pytest
from botocore.exceptions import ClientError, NoCredentialsError, TokenRetrievalError
from pydantic import ValidationError

from faraday_compute.mcp import lambda_transport
from faraday_compute.mcp.comparison import Comparison, Heartbeat, Plan


def error(code):
    return ClientError({"Error": {"Code": code}}, "comparison")


class Storage(dict):
    def get_object(self, *, Bucket, Key):
        if Key not in self:
            raise error("AccessDenied")
        return {
            "Body": io.BytesIO(self[Key]),
            "ETag": hashlib.sha256(self[Key]).hexdigest(),
            "LastModified": datetime.datetime.fromtimestamp(1, datetime.UTC),
        }

    def list_objects_v2(self, *, Bucket, Prefix, MaxKeys):
        return {"Contents": [{"Key": k} for k in self if k.startswith(Prefix)][:MaxKeys]}

    def put_object(
        self, *, Bucket, Key, IfNoneMatch=None, IfMatch=None, ServerSideEncryption, Body
    ):
        assert (
            Bucket == "private"
            and (IfNoneMatch == "*" or IfMatch)
            and ServerSideEncryption == "AES256"
        )
        if (IfNoneMatch and Key in self) or (
            IfMatch and IfMatch != hashlib.sha256(self[Key]).hexdigest()
        ):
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
    assert len(results[1]["tools"]) == 4
    assert results[2]["structuredContent"]["quote_sha256"] == study.plan.digest
    assert results[3]["isError"]
    assert results[4]["structuredContent"]["new"]
    assert results[5]["structuredContent"]["requested"]
    with pytest.raises(ValueError):
        lambda_transport.relay(arn[:-2], [], output)


def test_reconnect_keeps_claim_and_detects_worker_loss(study, monkeypatch):
    study.handle("start_comparison", study.ticket)
    reconnected = Comparison(study.s3, study.bucket, study.prefix, study.plan)
    assert study.claim("aws")
    assert not reconnected.claim("aws")
    rec = dict(
        quote_sha256=study.plan.digest,
        arm="aws",
        phase="starting",
        test_sha256=study.plan.test_sha256,
    )
    study.s3[study.prefix + "results/aws.json"] = json.dumps(rec).encode()
    beat = Heartbeat(
        quote_sha256=study.plan.digest,
        arm="aws",
        phase="capacity",
        observed_at=int(time.time()) - 2,
        job_sha256="f" * 64,
    )
    assert study.heartbeat(beat)
    assert not reconnected.heartbeat(beat)
    with pytest.raises(ValueError):
        study.heartbeat(beat.model_copy(update={"job_sha256": "d" * 64}))
    assert reconnected.status()["arms"]["aws"]["phase"] == "capacity"
    assert reconnected.heartbeat(
        beat.model_copy(update={"phase": "training", "observed_at": beat.observed_at + 1})
    )
    assert not study.heartbeat(beat)
    assert study.status()["arms"]["aws"]["phase"] == "training"
    with monkeypatch.context() as m:
        m.setattr(time, "time", lambda: beat.observed_at + 125)
        health = study.handle("comparison_health", {})
        assert health["arms"]["aws"]["heartbeat"] == "stale"
        assert set(health["needs_attention"]) == {"aws", "shade"}
        assert not study.claim("aws")
    bad_key = study.prefix + "results/shade.json"
    study.s3[bad_key] = b'{"raw":"private"}'
    with pytest.raises(ValueError):
        study.handle("comparison_status", {})
    health = study.handle("comparison_health", {})
    assert health["arms"]["shade"] == {"phase": "unverified"}
    assert "private" not in json.dumps(health)
    assert health["arms"]["aws"]["phase"] == "training"
    stopped = beat.model_copy(
        update=dict(observed_at=beat.observed_at + 2, phase="failed", reason="stopped")
    )
    assert reconnected.heartbeat(stopped)
    assert not study.heartbeat(beat.model_copy(update={"observed_at": beat.observed_at + 4}))
    assert study.status(health=True)["arms"]["aws"]["reason"] == "stopped"


def test_relay_isolates_bad_frames_and_does_not_retry_writes(monkeypatch):
    counts = []

    def invoke(**params):
        rpc = json.loads(params["Payload"])["rpc"]
        counts.append(rpc["id"])
        if len(counts) <= 2:
            raise error("sensitive-detail")
        return {
            "Payload": io.BytesIO(json.dumps(dict(jsonrpc="2.0", id=rpc["id"], result={})).encode())
        }

    monkeypatch.setattr(
        lambda_transport.botocore.session,
        "get_session",
        lambda: SimpleNamespace(create_client=lambda *a, **kw: SimpleNamespace(invoke=invoke)),
    )

    def call(i, name):
        return (
            json.dumps(
                dict(
                    jsonrpc="2.0", id=i, method="tools/call", params={"name": name, "arguments": {}}
                )
            ).encode()
            + b"\n"
        )

    stream = io.BytesIO(
        b"bad\n"
        + b"!" * 90000
        + b"\n[]\n"
        + call(1, "start_comparison")
        + call(2, "comparison_health")
    )
    out = io.StringIO()
    lambda_transport.relay("arn:aws:lambda:us-east-1:123456789012:function:test:3", stream, out)
    assert counts == [1, 2, 2]
    assert "sensitive-detail" not in out.getvalue()
    replies = [json.loads(row) for row in out.getvalue().splitlines()]
    assert [r["error"]["code"] for r in replies[:-1]] == [-32700, -32700, -32600, -32000]
    assert replies[-1]["id"] == 2 and replies[-1]["result"] == {}


def test_training_observer_cannot_mark_a_job_successful(study):
    import runpy
    from pathlib import Path

    observe = runpy.run_path(str(Path(__file__).parents[1] / "examples/mcp_training_watch.py"))[
        "observe"
    ]
    running = dict(
        TrainingJobName=study.plan.run,
        TrainingJobArn="test-job",
        EnableNetworkIsolation=True,
        TrainingJobStatus="InProgress",
        SecondaryStatus="Pending",
        ResourceConfig=dict(InstanceCount=1, InstancePreferences=[{"InstanceType": "gpu"}]),
    )

    def get(**changes):
        return observe(study, "aws", {**running, **changes}, {"gpu"})

    assert get().phase == "capacity"
    assert get(SecondaryStatus="Training").phase == "training"
    assert get(TrainingJobStatus="Completed").phase == "verifying"
    assert get(TrainingJobStatus="Stopped").reason == "stopped"
    with pytest.raises(ValueError):
        get(TrainingJobName="unrelated")
    with pytest.raises(ValueError):
        get(EnableNetworkIsolation=False)
    with pytest.raises(ValueError):
        get(ResourceConfig=dict(SelectedInstanceType="other", InstanceCount=1))
    with pytest.raises(ValueError):
        get(ResourceConfig=dict(SelectedInstanceType="gpu", InstanceCount=2))


def test_observer_reports_without_a_separate_worker_receipt(study):
    study.handle("start_comparison", study.ticket)
    assert study.claim("aws")
    beat = Heartbeat(
        arm="aws",
        job_sha256="a" * 64,
        quote_sha256=study.plan.digest,
        observed_at=int(time.time()) - 1,
        phase="capacity",
    )
    assert study.heartbeat(beat)
    assert study.status()["arms"]["aws"]["phase"] == "capacity"
    health = study.status(health=True)
    assert health["needs_attention"] == ["shade"]
    assert not health["complete"]
    assert study.heartbeat(
        beat.model_copy(
            update={
                "observed_at": beat.observed_at + 1,
                "phase": "failed",
                "reason": "provider_failed",
            }
        )
    )
    assert study.status(health=True)["arms"]["aws"]["reason"] == "provider_failed"


@pytest.mark.parametrize(
    ("exc", "hint", "reads"),
    [
        (TokenRetrievalError(provider="sso", error_msg="sensitive-detail"), "AWS sign-in", 1),
        (NoCredentialsError(), "AWS credentials unavailable", 1),
        (error("ExpiredTokenException"), "AWS sign-in", 1),
        (error("AccessDeniedException"), "AWS denied", 1),
        (error("ResourceNotFoundException"), "Lambda version", 1),
        (TimeoutError("sensitive-detail"), "retry this read", 2),
    ],
)
def test_health_failure_never_redirects_back_to_health(monkeypatch, exc, hint, reads):
    invoked = []

    def invoke(**kwargs):
        invoked.append(json.loads(kwargs["Payload"])["rpc"]["id"])
        raise exc

    monkeypatch.setattr(
        lambda_transport.botocore.session,
        "get_session",
        lambda: SimpleNamespace(create_client=lambda *a, **kw: SimpleNamespace(invoke=invoke)),
    )
    arn = "arn:aws:lambda:us-east-1:123456789012:function:test:3"
    names = ["comparison_health", "start_comparison", "comparison_status"]
    stream = io.BytesIO(
        b"".join(
            json.dumps(
                dict(jsonrpc="2.0", id=i, method="tools/call", params={"name": name})
            ).encode()
            + b"\n"
            for i, name in enumerate(names)
        )
    )
    out = io.StringIO()
    lambda_transport.relay(arn, stream, out)
    assert invoked == [0] * reads + [1] + [2] * reads
    frames = [json.loads(line) for line in out.getvalue().splitlines()]
    assert [frame["id"] for frame in frames] == [0, 1, 2]
    assert "sensitive-detail" not in out.getvalue() and arn not in out.getvalue()
    health, start, status = [frame["error"]["message"] for frame in frames]
    assert hint in health and status == health
    assert "check comparison_health" not in health.lower()
    assert "unconfirmed" in start and "comparison_health" in start
    if reads == 1:
        assert hint in start
