"""Checks for the hosted Studio release. No network or operator credentials required."""

import base64
import io
import json
import time
from pathlib import Path
from types import SimpleNamespace

import pytest
from botocore.exceptions import ClientError

USER = "operator@example.invalid"
SUB = "a" * 36
DOMAIN = "studio.example.invalid"
ROLE = "arn:aws:sts::123456789012:assumed-role/Compute"


@pytest.fixture
def cloud(monkeypatch):
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[1]))
    from deploy.aws.cloud import gateway

    for k, v in dict(
        OPERATORS=json.dumps({SUB: USER}),
        DOMAIN=DOMAIN,
        POOL="us-east-1_pool",
        CLIENT="client",
        TENANT="test",
        AWS_REGION="us-east-1",
        MCP_ROLE=ROLE,
    ).items():
        monkeypatch.setenv(k, v)

    def unexpected(*args, **kw):
        raise AssertionError("Unexpected access")

    monkeypatch.setattr(gateway.access, "aws", unexpected)
    monkeypatch.setattr(gateway, "invoke", unexpected)
    return gateway


def event(path, method="GET", body="", **headers):
    return dict(
        requestContext=dict(domainName=DOMAIN, http={"method": method}),
        rawPath=path,
        headers={
            "host": DOMAIN,
            "origin": "https://" + DOMAIN,
            "x-faraday-csrf": "1",
            "content-type": "application/json",
            **headers,
        },
        body=body,
    )


def decoded(response):
    return base64.b64decode(response["body"], validate=True)


def actor(monkeypatch, cloud):
    monkeypatch.setattr(
        cloud.access,
        "identify",
        lambda _: dict(email=USER, role="operator", expires_at=1 + int(time.time())),
    )


def test_login_and_session_binding(cloud, monkeypatch):
    auth = cloud.access
    claims = dict(
        sub=SUB,
        iss="https://cognito-idp.us-east-1.amazonaws.com/us-east-1_pool",
        token_use="access",
        client_id="client",
        exp=int(time.time()) + 300,
    )

    def token(**kw):
        return "header." + auth.pack(json.dumps({**claims, **kw}).encode()) + ".sig"

    monkeypatch.setattr(auth, "secret", lambda: b"test-only")
    calls = []

    class Cognito:
        def initiate_auth(self, **args):
            calls.append("start")
            assert args["AuthParameters"]["PREFERRED_CHALLENGE"] == "EMAIL_OTP"
            return dict(Session="opaque", ChallengeName="EMAIL_OTP")

        def respond_to_auth_challenge(self, **args):
            calls.append("verify")
            assert args["Session"] == "opaque"
            return {"AuthenticationResult": {"AccessToken": token(), "RefreshToken": "refresh"}}

        def get_user(self, AccessToken):
            assert AccessToken == token()
            calls.append("verify-token")
            return {
                "UserAttributes": [
                    {"Name": k, "Value": v}
                    for k, v in dict(sub=SUB, email_verified="true", email=USER).items()
                ]
            }

    monkeypatch.setattr(auth, "aws", lambda _: Cognito())
    auth.begin("elsewhere@example.invalid")
    assert not calls
    cookie = auth.begin(USER)
    challenge = auth.cookies([cookie])[auth.CHALLENGE]
    assert auth.finish(challenge + "x", "123456") is None
    session, renewal = auth.finish(challenge, "123456")
    assert "HttpOnly" in renewal and "Secure" in renewal
    assert all(s in session for s in ("HttpOnly", "Secure", "Path=/", "SameSite=Lax"))
    assert auth.cookies([session, session]) == {}
    assert calls == ["start", "verify", "verify-token"]
    for params in [
        dict(token_use="id"),
        dict(client_id="other"),
        dict(iss="wrong"),
        dict(exp=1),
        dict(sub="wrong"),
    ]:
        assert auth.identify(token(**params)) is None
    assert len(calls) == 3
    monkeypatch.setenv("OPERATORS", json.dumps({SUB: "new@example.invalid"}))
    assert auth.identify(token()) is None


def test_auth_and_request_boundaries(cloud, monkeypatch):
    for path in ["/", "/studio/training", "/reports/benchmark"]:
        result = cloud.dispatch(event(path))
        assert b"Sign in to Studio" in decoded(result)
        assert result["headers"]["cache-control"] == "private, no-store"
    for path in ["/v1/data/workspace", "/v1/session", "/cloud/targets", "/cloud/snapshot"]:
        assert cloud.dispatch(event(path))["statusCode"] == 401
    actor(monkeypatch, cloud)
    for request in [
        event("/studio/_app/../200.html"),
        event("/studio/%2e%2e/secret"),
        event("/v1/session", host="other.example"),
        event("/v1/session", authorization="Bearer x"),
        event("/v1/data/demo", "POST", origin="https://evil.invalid"),
        event("/v1/data/demo", "POST", **{"x-faraday-csrf": "0"}),
        event("/v1/data/demo", "POST", **{"content-type": "text/plain"}),
        event("/v1/improvements", "POST"),
        event("/v1/training-jobs", "POST"),
        event("/v1/inference/requests", "POST"),
        event("/v1/data/demo", "DELETE"),
        event("/login/start", "POST", origin="null"),
        event("/sign-out", **{"sec-fetch-site": "cross-site"}),
    ]:
        assert cloud.dispatch(request)["statusCode"] in (403, 405)


def test_writes_require_recoverable_state_and_never_retry(cloud, monkeypatch):
    actor(monkeypatch, cloud)
    calls = []

    def invoke(target, payload):
        calls.append(target)
        if target == "BACKUP":
            return {"verified": len(calls) > 1, "source_etag": '"old"'}
        assert payload["if_match"] == '"old"'
        return dict(status=409, body="e30=")

    monkeypatch.setattr(cloud, "invoke", invoke)
    request = event("/v1/data/demo", "POST", "{}")
    assert cloud.dispatch(request)["statusCode"] == 503
    assert calls == ["BACKUP"]
    assert cloud.dispatch(request)["statusCode"] == 409
    assert calls == ["BACKUP", "BACKUP", "STUDIO"]


def test_snapshot_contains_only_synthetic_workspace(cloud, monkeypatch):
    actor(monkeypatch, cloud)
    for flag, code in [(False, 503), (True, 200)]:
        body = base64.b64encode(json.dumps({"synthetic_only": flag}).encode()).decode()
        monkeypatch.setattr(
            cloud,
            "invoke",
            lambda *_, body=body: dict(initial={"/v1/data/workspace": dict(status=200, body=body)}),
        )
        assert cloud.dispatch(event("/cloud/snapshot"))["statusCode"] == code


def test_backup_checks_version_integrity(cloud, monkeypatch):
    from deploy.aws.cloud import backup

    for name in ("RECOVERY", "SOURCE", "WORKSPACE"):
        monkeypatch.setenv(name, name)

    class Storage:
        restore = b"corrupt"

        def get_object(self, **kwargs):
            if kwargs["Bucket"] == "RECOVERY":
                assert kwargs["VersionId"] == "saved"
                body = self.restore
            else:
                body = b"workspace"
            return dict(Body=io.BytesIO(body), ServerSideEncryption="AES256", ETag="e")

        def put_object(self, **kwargs):
            assert kwargs["Bucket"] == "RECOVERY" and kwargs["Body"] == b"workspace"
            return dict(VersionId="saved")

    s = Storage()
    monkeypatch.setattr(backup, "aws", lambda _: s)
    assert not backup.handler({"action": "snapshot"}, None)["verified"]
    s.restore = b"workspace"
    assert backup.handler({"action": "snapshot"}, None)["verified"]


def test_mcp_requires_exact_iam_role_even_on_default_route(cloud, monkeypatch):
    payload = {"jsonrpc": "2.0", "id": 1, "method": "tools/list"}
    req = event("/mcp", "POST")
    req["headers"].pop("origin")

    def call():
        req["body"] = json.dumps(payload)
        return cloud.dispatch(req)

    ctx = req["requestContext"]
    ctx["authorizer"] = {"iam": {"userArn": ROLE + "/session"}}
    assert call()["statusCode"] == 403
    ctx["routeKey"] = "POST /mcp"
    tools = json.loads(decoded(call()))["result"]["tools"]
    assert len(tools) == 9
    assert not next(t for t in tools if t["name"] == "submit_job")["annotations"]["readOnlyHint"]
    monkeypatch.setenv("SERVICE_ROLE", ROLE + "-service")
    ctx["authorizer"]["iam"]["userArn"] = ROLE + "-service/session"
    assert len(json.loads(decoded(call()))["result"]["tools"]) == 4
    payload.update(
        method="tools/call",
        params={"name": "submit_job", "arguments": {"workload": "work", "quote": "a" * 64}},
    )
    assert json.loads(decoded(call()))["error"]["code"] == -32602
    ctx["authorizer"]["iam"]["userArn"] = ROLE + "/session"
    payload.update(method="tools/call", params={"name": "start_training"})
    assert json.loads(decoded(call()))["error"]["code"] == -32602
    ctx["authorizer"]["iam"]["userArn"] = ROLE + "Other/session"
    assert call()["statusCode"] == 403


def test_provider_detection_never_returns_keys(cloud, monkeypatch):
    targets = cloud.targets

    def missing(**kwargs):
        raise ClientError({"Error": {"Code": "ParameterNotFound"}}, "read")

    monkeypatch.setattr(targets, "aws", lambda _: SimpleNamespace(get_parameter=missing))
    assert targets.check("shadeform")["status"] == "missing"
    cfg = dict(host="wrong.invalid", key="never-return-me", secret="proxy-secret")
    monkeypatch.setattr(targets, "parameter", lambda _: cfg)
    calls = []

    def read(host, path, headers):
        calls.append(host)
        if not headers:
            return 401, {}
        if host == "api.shadeform.ai":
            return 200, {
                "instance_types": [
                    {
                        "configuration": {
                            "gpu_type": "A10",
                            "num_gpus": 1,
                            "gpu_manufacturer": "NVIDIA",
                        },
                        "availability": [dict(available=True, rental_type="on_demand")],
                    }
                ]
            }
        return 200, dict(service="faraday-probe", version=1, gpu=False)

    monkeypatch.setattr(targets, "read", read)
    assert targets.check("modal", True)["status"] == "unverified"
    assert not calls
    for suffix in ["us-east.modal.run.example.org", "us-east.invalid", "unknown.modal.run"]:
        cfg["host"] = "test--faraday-probe-check." + suffix
        assert targets.check("modal", True)["status"] == "unverified"
    assert not calls
    cfg["host"] = "test--faraday-probe-check.us-east.modal.run"
    assert targets.check("modal", True)["status"] == "authenticated"
    assert calls == [cfg["host"], cfg["host"]]
    calls.clear()
    cfg["host"] = "test--faraday-probe-check.modal.run"
    output = targets.check("modal", True)
    assert output["status"] == "authenticated" and len(calls) == 2
    assert targets.check("shadeform", True)["gpus"] == ["A10"]
    assert cfg["key"] not in str(output) and cfg["secret"] not in str(output)
    monkeypatch.setattr(targets, "read", lambda *_: (302, {}))
    assert targets.check("modal", True)["status"] == "unverified"
    assert targets.check("shadeform", True)["status"] == "unverified"


def test_gateway_roles_and_api_routes(cloud):
    from deploy.aws.cloud_stack import template

    arn = "arn:aws:lambda:us-east-1:123456789012:function:faraday-studio-aabbccddeeff:1"
    plan = dict(arn=arn, asset="c" * 64, key="one/workspace.zip", bucket="private")

    def build():
        return template(
            plan,
            dict(Pool="us-east-1_pool", Client="client"),
            {SUB: USER},
            "lab",
            "Reader",
            "a" * 64,
        )

    resources = build()["Resources"]
    assert resources["Mcp"]["Properties"]["AuthorizationType"] == "AWS_IAM"
    assert resources["Recovery"]["DeletionPolicy"] == "Retain"
    assert resources["Recovery"]["Properties"]["VersioningConfiguration"]["Status"] == "Enabled"
    assert "s3:" not in str(resources["GatewayRole"])
    assert "lambda:InvokeFunction" not in str(resources["BackupRole"])
    assert all(i["Type"] != "AWS::Lambda::Url" for i in resources.values())
    assert "sagemaker:" not in str(resources)
    plan["arn"] = arn[:-1] + "$LATEST"
    with pytest.raises(ValueError):
        build()


def test_cloud_refresh_revalidates_identity_with_rotation(cloud, monkeypatch):
    auth = cloud.access
    actor = dict(email=USER, expires_at=int(time.time()) + 3600)
    monkeypatch.setattr(auth, "identify", lambda token: actor if token == "renewed" else None)
    monkeypatch.setattr(auth, "secret", lambda: b"test-only")
    calls = []

    def rotate(**args):
        calls.append(args["RefreshToken"])
        return dict(AuthenticationResult=dict(AccessToken="renewed", RefreshToken="new-token"))

    monkeypatch.setattr(
        auth, "aws", lambda _: SimpleNamespace(get_tokens_from_refresh_token=rotate)
    )
    cookies = [auth.cookie(auth.REFRESH, "before")]
    request = event("/v1/session")
    request["cookies"] = cookies
    result = cloud.dispatch(request)
    assert result["statusCode"] == 200
    assert auth.cookies(result["cookies"]) == {auth.SESSION: "renewed", auth.REFRESH: "new-token"}
    assert b"new-token" not in decoded(result)
    submit = event("/v1/data/demo", "POST")
    submit["cookies"] = cookies
    assert cloud.dispatch(submit)["statusCode"] == 401
    assert calls == ["before"]
    assert auth.renew("before", {"email": "someone-else@example.invalid"}) == (None, [])


def test_measured_route_respects_cost_quality_and_expiry(cloud):
    from datetime import date

    from deploy.aws.cloud.routing import select

    day = date(2026, 12, 18)
    baseline = dict(
        id="fixed",
        region="us-east-1",
        measured_on="2026-12-17",
        workload_id="qwen",
        provider="aws",
        sku="one",
        qualified=True,
        isolated=True,
        failures=0,
        hourly_usd=2,
        seconds=20,
        billing_increment_s=1,
        minimum_s=60,
        transfer_usd=0,
        other_usd=0,
        overhead_s=120,
        batching="fixed",
        p95_ms=500,
        correct=90,
        unsafe=1,
    )
    option = dict(
        baseline,
        id="continuous",
        provider="modal",
        seconds=10,
        hourly_usd=1,
        overhead_s=300,
        batching="continuous",
    )
    work = dict(
        id="qwen",
        label="test",
        operation="inference",
        samples=100,
        regions=["us-east-1"],
        min_correct=90,
        max_unsafe=1,
        max_p95_ms=500,
        options=[baseline, option],
    )

    def choose(**kw):
        return select(work, {"aws", "modal"}, today=day, **kw)["choice"]

    assert choose()["profile"] == "fixed"
    assert choose(windows=10)["profile"] == "continuous"
    for field in ("rental_type", "capacity_type"):
        for rejected in ("spot", "reserved", None):
            option[field] = rejected
            assert choose(windows=10)["profile"] == "fixed"
        del option[field]
    assert choose(idle=60)["profile"] == "continuous"
    assert select(work, {"aws"}, today=day, windows=10)["choice"]["profile"] == "fixed"
    assert select(work, {"aws", "modal"}, today=date(2026, 12, 25))["choice"] is None
    for changes in [
        dict(correct=89),
        dict(unsafe=2),
        dict(p95_ms=501),
        dict(isolated=False),
        dict(qualified=False),
        dict(region="other"),
        dict(workload_id="other"),
        dict(failures=1),
        dict(transfer_usd=1),
        dict(hourly_usd=-1),
        dict(seconds=float("nan")),
    ]:
        work["options"] = [baseline, dict(option, **changes)]
        assert choose(windows=10)["profile"] == "fixed"
    training = dict(
        work,
        operation="train",
        deadline_s=300,
        options=[dict(baseline, best_correct=79), dict(option, best_correct=89, overhead_s=0)],
    )
    choice = select(training, {"aws", "modal"}, today=day)["choice"]
    assert choice["provider"] == "modal" and not choice["passed_eval"]
    training["options"][0]["best_correct"] = 90
    choice = select(training, {"aws", "modal"}, today=day)["choice"]
    assert choice["provider"] == "aws" and choice["passed_eval"]
    training["options"][1]["best_correct"] = 91
    choice = select(training, {"aws", "modal"}, today=day)["choice"]
    assert choice["provider"] == "modal" and choice["passed_eval"]
    for changes in (dict(unsafe=2), dict(unsafe=0.5), dict(p95_ms=501), dict(p95_ms=None)):
        trial = dict(
            training, options=[training["options"][0], dict(training["options"][1], **changes)]
        )
        assert select(trial, {"aws", "modal"}, today=day)["choice"]["provider"] == "aws"
    training["options"] = [dict(baseline, best_correct=79, seconds=290)]
    assert select(training, {"aws"}, today=day)["choice"] is None
    training["options"] = [dict(baseline, best_correct=79, seconds=170)]
    assert select(training, {"aws"}, today=day, idle=20)["choice"] is None
    with pytest.raises(ValueError):
        select(training, {"aws"}, today=day, idle=-1)


def test_check_uses_scoped_service_identity_and_keeps_audit_version(cloud, monkeypatch):
    from deploy.aws.cloud import recheck

    role = ROLE + "-service"
    monkeypatch.setenv("SERVICE_ROLE", role)
    monkeypatch.setenv("RECOVERY", "archive")
    call = event("/mcp", "POST", json.dumps(dict(jsonrpc="2.0", id=1, method="ping")))
    call["headers"].pop("origin")
    call["requestContext"].update(
        routeKey="POST /mcp", authorizer=dict(iam=dict(userArn=role + "/lambda"))
    )
    assert cloud.dispatch(call)["statusCode"] == 200
    receipts = []

    def put(**args):
        receipts.append(args)
        return dict(VersionId="copy")

    def read(method, params):
        assert method == "tools/call" and params["name"] == "recommend_compute"
        return dict(
            structuredContent=dict(
                routes=[{"choice": None}], synthetic_only=True, launch_enabled=False
            )
        )

    monkeypatch.setattr(recheck, "rpc", read)
    monkeypatch.setattr(recheck, "aws", lambda _: SimpleNamespace(put_object=put))
    with pytest.raises(ValueError):
        recheck.handler({"action": "start_training"}, None)
    assert recheck.handler({"action": "recheck"}, None) == dict(
        checked=1, quoted=0, launch_enabled=False
    )
    assert len(receipts) == 1 and receipts[0]["Key"] == "routing/latest.json"


def test_import_locks_repeats_to_the_same_gpu_and_counts_overhead_once(cloud):
    from deploy.aws.study_import import extract

    arm = dict(requests=8, errors=0, seconds=4, correct=6, p95_ms=200, unsafe=1)
    job = dict(
        name="job",
        model="4b",
        status="Completed",
        network_isolation=True,
        instance="gpu",
        usd_hour=2.5,
        cases=8,
        passes=1,
        test_s=7,
        bill_s=30,
        fixed=arm,
        continuous=dict(arm, seconds=3),
    )
    data = {"models": {}, "repeat8": {"4b": job}, "repeat15": {"4b": job}}
    routes = extract(data, {"jobs": []}, "2026-12-17", "2026-12-18")
    assert len(routes) == 2 and routes[0]["options"][0]["overhead_s"] == 16
    assert {r["concurrency"] for r in routes} == {8, 15}
    for route in routes:
        for option in route["options"]:
            assert option["model"] == route["model"] == "4b"
            assert option["concurrency"] == route["concurrency"]
    data["models"]["4b"] = dict(job, name="different", instance="other")
    with pytest.raises(ValueError, match="Incompatible"):
        extract(data, {"jobs": []}, "2026-12-17", "2026-12-18")


def test_modal_identity_only(cloud, monkeypatch):
    from deploy.aws.cloud import modalcheck, targets
    from deploy.aws.cloud_stack import template

    monkeypatch.setenv("WORKSPACE", "team")

    def get_parameter(**kwargs):
        assert kwargs == {"Name": "/faraday/studio/modal-team-deploy", "WithDecryption": True}
        return {"Parameter": {"Type": "SecureString", "Value": '{"token_secret":"never-return"}'}}

    monkeypatch.setattr(modalcheck, "aws", lambda _: SimpleNamespace(get_parameter=get_parameter))
    monkeypatch.setattr(modalcheck, "workspace", lambda _: "other")
    assert modalcheck.handler({"action": "identity"}, None) == {"verified": False}
    monkeypatch.setattr(modalcheck, "workspace", lambda _: "team")
    assert modalcheck.handler({"action": "identity", "workspace": "team"}, None) == {
        "verified": False
    }
    assert modalcheck.handler({"action": "identity"}, None) == {"verified": True}
    monkeypatch.setenv("MODAL_CHECK", "private:2")

    responses = [{"verified": 1}, {"verified": False}, {"verified": True, "key": "bad"}]
    queue = iter([*responses, {"verified": True}])

    def invoke(**kwargs):
        assert kwargs == dict(FunctionName="private:2", Payload=b'{"action":"identity"}')
        return {"Payload": io.BytesIO(json.dumps(next(queue)).encode())}

    monkeypatch.setattr(targets, "aws", lambda _: SimpleNamespace(invoke=invoke))
    assert targets.check("modal")["status"] == "configured"
    for _ in responses:
        assert targets.check("modal", True)["status"] == "unverified"
    assert targets.check("modal", True)["status"] == "authenticated"
    arn = "arn:aws:lambda:us-east-1:123456789012:function:faraday-studio-aabbccddeeff:1"
    layer = "arn:aws:lambda:us-east-1:123456789012:layer:faraday-modal-sdk:1"
    plan = dict(arn=arn, asset="c" * 64, key="one/workspace.zip", bucket="private")

    def build(layer_arn):
        plan["modal_sdk"] = dict(workspace="team", layer=layer_arn)
        return template(
            plan,
            dict(Pool="us-east-1_pool", Client="client"),
            {SUB: USER},
            "lab",
            "Reader",
            "a" * 64,
        )["Resources"]

    resources = build(layer)
    assert resources["ModalCheck"]["Properties"]["Layers"] == [layer]
    assert "modal-team-deploy" in str(resources["ModalCheckRole"])
    for name in ("TargetsRole", "GatewayRole", "ExecutionRole"):
        assert "modal-team-deploy" not in str(resources[name])
    assert "ssm:" not in str(resources["GatewayRole"])
    with pytest.raises(ValueError):
        build(layer.replace("123456789012", "000000000000"))


def test_rank_only_comparable_gpu_measurements(cloud):
    from datetime import date

    from deploy.aws.cloud.routing import select

    day = date(2026, 12, 19)
    known = dict(
        id="good",
        provider="aws",
        sku="L40S",
        workload_id="orders",
        model="adapter-v2",
        concurrency=8,
        memory_gib=48,
        region="us-east-1",
        measured_on=day.isoformat(),
        isolated=True,
        qualified=True,
        failures=0,
        hourly_usd=2,
        seconds=60,
        billing_increment_s=1,
        minimum_s=60,
        transfer_usd=0,
        other_usd=0,
        overhead_s=60,
        batching="fixed",
        p95_ms=200,
        correct=98,
        unsafe=1,
    )
    work = dict(
        id="orders",
        label="test",
        operation="inference",
        samples=100,
        model="adapter-v2",
        concurrency=8,
        min_memory_gib=48,
        min_window_s=60,
        regions=["us-east-1"],
        min_correct=90,
        max_unsafe=1,
        max_p95_ms=500,
    )

    def rank(*options, policy=work):
        return select(
            dict(policy, options=options), {"aws", "modal"}, today=day, windows=2, idle=30
        )

    cheap = dict(known, id="candidate", provider="modal", hourly_usd=1)
    assert rank(known, cheap)["choice"]["profile"] == "candidate"
    for delta in (
        {"seconds": 0},
        {"seconds": 59.99},
        {"correct": 94.5},
        {"correct": 100},
        {"correct": True},
        {"unsafe": 0.5},
        {"failures": False},
        {"batching": None},
        {"sku": None},
        {"concurrency": True},
        {"concurrency": 4},
        {"memory_gib": 24},
        {"model": "adapter-v1"},
        {"region": "us-west-2"},
        {"measured_on": "2026-12-11"},
    ):
        bad = dict(cheap, **delta)
        result = rank(bad, known)
        assert result["eligible"] == 1 and result["choice"]["profile"] == "good", delta
        assert rank(bad)["choice"] is None
    for field in ("model", "concurrency", "memory_gib", "id", "seconds", "sku", "batching"):
        assert rank({k: v for k, v in cheap.items() if k != field})["choice"] is None
    # Repeating a short measurement or adding idle time cannot meet a sustained floor.
    assert rank(dict(cheap, seconds=30))["choice"] is None
    # A legacy study without a duration requirement still needs measured work.
    legacy = {k: v for k, v in work.items() if k != "min_window_s"}
    assert rank(dict(cheap, seconds=0), policy=legacy)["choice"] is None
    assert rank(None, known)["choice"]["profile"] == "good"
    chosen = rank(known)["choice"]
    assert chosen["total_usd"] == pytest.approx(210 * 2 / 3600)
    assert chosen["warm_usd_per_1k_correct"] == pytest.approx((60 * 2 / 3600) * 1000 / 98)
    assert chosen["cold_usd_per_1k_correct"] == pytest.approx((210 * 2 / 3600) * 1000 / 196)

    # The cheaper GPU loses on delivered cost when each window incurs an extra fee.
    priced = dict(work, require_window_cost=True)
    free = dict(known, per_window_usd=0)
    fees = dict(cheap, per_window_usd=0.04)
    assert rank(free, fees, policy=priced)["choice"]["profile"] == "good"
    assert rank(cheap, policy=priced)["choice"] is None
    for missing in (None, False, -1, float("inf"), float("nan")):
        assert rank(dict(cheap, per_window_usd=missing))["choice"] is None

    plan = dict(fees, minimum_s=250, billing_increment_s=60, transfer_usd=0.02, other_usd=0.01)
    chosen = rank(plan)["choice"]
    assert chosen["costs"] == pytest.approx(
        dict(
            billable_seconds=250,
            work_usd=120 / 3600,
            overhead_usd=60 / 3600,
            idle_usd=30 / 3600,
            billing_floor_usd=40 / 3600,
            fixed_usd=0.03,
            usage_usd=0.08,
        )
    )
    assert chosen["total_usd"] == pytest.approx(250 / 3600 + 0.03 + 0.08)
    assert chosen["warm_usd_per_1k_correct"] == pytest.approx((60 / 3600 + 0.04) * 1000 / 98)
    assert chosen["cold_usd_per_1k_correct"] == pytest.approx(chosen["total_usd"] * 1000 / 196)
    assert rank(dict(plan, minimum_s=60))["choice"]["costs"]["billable_seconds"] == 240

    from deploy.aws.cloud import views

    html = views.recommendations([rank(plan)], {})
    assert "Estimated bill" in html and "250 seconds billed" in html
    assert "Usage fees $0.080000" in html and "One-time fees $0.030000" in html


def test_media_assets_are_scoped_and_bounded(cloud, tmp_path, monkeypatch):
    monkeypatch.setattr(cloud, "STATIC", tmp_path)
    media = tmp_path / "media/v1"
    media.mkdir(parents=True)
    for name, mime in cloud.MEDIA.items():
        asset = media / name
        asset.parent.mkdir(parents=True, exist_ok=True)
        asset.write_bytes(b"reader")
        out = cloud.dispatch(event("/studio/media/v1/" + name))
        assert out["statusCode"] == 200 and out["headers"]["content-type"] == mime
        worker = name in {"speech-worker.js", "ocr-worker.js"}
        assert ("'wasm-unsafe-eval'" in out["headers"]["content-security-policy"]) == worker
    (media / "extra.js").write_bytes(b"private")
    assert cloud.static("/studio/media/v1/extra.js")["statusCode"] == 404
    (media / "speech-0.bin").write_bytes(bytes(4 * 1024 * 1024 + 1))
    assert cloud.static("/studio/media/v1/speech-0.bin")["statusCode"] == 404


def test_shadeform_reports_only_consistent_single_gpu_offers(cloud, monkeypatch):
    from deploy.aws.cloud import targets

    def row(device, count=1, manufacturer="nvidia", **other):
        return dict(
            configuration=dict(gpu_type=device, num_gpus=count, gpu_manufacturer=manufacturer),
            availability=[dict(available=True, rental_type="on_demand")],
            **other,
        )

    rows = [
        row("L4"),
        row("L4"),
        row("A10", num_gpus=1, gpu_type="A10"),
        row("CPU", 0),
        row("GAUDI2", manufacturer="Intel"),
        row("A100", 2),
        row("H200", True),
        row("L40S", num_gpus=2),
        row("H100", gpu_type="A100"),
        row("V100", manufacturer=None),
        row("unlisted", manufacturer="AMD"),
        {"configuration": None},
    ]
    monkeypatch.setattr(targets, "read", lambda *_: (200, dict(instance_types=rows)))
    report = targets.shadeform({"key": "fixture-only"})
    assert report["gpus"] == ["A10", "L4"]
    assert report["status"] == "catalog" and "Rental test pending" in report["detail"]


def test_mcp_filters_qualified_options_before_ranking_inference(cloud, monkeypatch):
    from datetime import UTC, datetime

    today = datetime.now(UTC).date().isoformat()
    option = dict(
        id="fast",
        provider="aws",
        region="us-east-1",
        sku="a",
        measured_on=today,
        qualified=True,
        isolated=True,
        workload_id="orders",
        failures=0,
        hourly_usd=1,
        seconds=4,
        billing_increment_s=1,
        minimum_s=60,
        transfer_usd=0,
        other_usd=0,
        overhead_s=90,
        batching="continuous",
        p95_ms=150,
        correct=9,
        unsafe=1,
    )
    precise = dict(option, id="precise", sku="b", correct=10, unsafe=0, hourly_usd=3, p95_ms=240)
    study = dict(
        id="orders",
        label="Orders",
        operation="inference",
        samples=10,
        regions=["us-east-1"],
        min_correct=9,
        max_unsafe=1,
        max_p95_ms=250,
        options=[option, precise],
    )
    monkeypatch.setattr(
        cloud.routing, "study", lambda: [study, dict(study, operation="train", options=[])]
    )
    monkeypatch.setattr(cloud.routing, "warm_comparison", lambda: {"id": "retired"})
    monkeypatch.setattr(
        cloud,
        "api",
        lambda path: {"statusCode": 200, "body": base64.b64encode(b'{"items":[]}').decode()},
    )
    monkeypatch.setattr(cloud, "invoke", lambda target, event: {})

    def request(**args):
        message = dict(
            jsonrpc="2.0",
            id=1,
            method="tools/call",
            params={"name": "recommend_compute", "arguments": args},
        )
        req = event("/mcp", "POST", json.dumps(message))
        req["headers"].pop("origin")
        req["requestContext"].update(
            routeKey="POST /mcp", authorizer=dict(iam=dict(userArn=ROLE + "/session"))
        )
        return json.loads(decoded(cloud.dispatch(req)))

    def filtered(**kw):
        content = request(windows=1000, **kw)["result"]["structuredContent"]
        assert "warm_comparison" not in content
        assert not content["launch_enabled"] and content["synthetic_only"]
        (row,) = content["routes"]
        assert row["samples_per_window"] == 10 and row["inference_limits"] == kw
        return row

    original = request()["result"]["structuredContent"]
    assert len(original["routes"]) == 2 and original["warm_comparison"] == {"id": "retired"}
    assert original["routes"][0]["choice"]["profile"] == "fast"
    assert filtered(min_accuracy_bps=9000)["choice"]["profile"] == "fast"
    assert filtered(min_accuracy_bps=9001)["choice"]["profile"] == "precise"
    assert filtered(max_false_releases=0)["choice"]["profile"] == "precise"
    assert filtered(max_false_releases=0, max_p95_ms=240)["choice"]["profile"] == "precise"
    blocked = filtered(max_false_releases=0, max_p95_ms=239)
    assert blocked["choice"] is None and blocked["eligible"] == 0
    assert [r["reason"] for r in blocked["rejected"]] == [
        "Above requested false release limit",
        "Above requested p95 limit",
    ]
    for key, value in (
        ("min_accuracy_bps", 10001),
        ("max_false_releases", False),
        ("max_false_releases", -1),
        ("max_p95_ms", 0),
        ("min_accuracy_bps", 90.5),
    ):
        assert request(**{key: value})["error"]["code"] == -32602
    # The request can never loosen the operator's baseline or override qualification.
    study["min_correct"] = 10
    precise["qualified"] = False
    assert filtered(min_accuracy_bps=0, max_false_releases=100)["choice"] is None


def test_fractional_accuracy_is_never_rounded_up_for_an_inference_target(cloud):
    option = {"correct": 2, "unsafe": 0, "p95_ms": 1}
    assert cloud.routing.misses_target(option, 3, {"min_accuracy_bps": 6667})
    assert not cloud.routing.misses_target(option, 3, {"min_accuracy_bps": 6666})
    with pytest.raises(ValueError):
        cloud.routing.routes({}, inference_limits={"max_p95_ms": float("nan")})
