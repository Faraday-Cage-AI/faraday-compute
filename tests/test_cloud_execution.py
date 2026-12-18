"""Private cloud execution contracts. The tests never rent compute."""

import base64
import copy
import io
import json
import time
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace

import pytest
from botocore.exceptions import ClientError

IMAGE = "ghcr.io/example/batch@sha256:" + "a" * 64
HOST = "example--faraday-batch-control.modal.run"


class Store:
    def __init__(self):
        self.raw = b'{"jobs":{},"version":1}'
        self.revision = 1

    def get_object(self, **kwargs):
        return dict(
            ETag=str(self.revision), Body=io.BytesIO(self.raw), VersionId=str(self.revision)
        )

    def put_object(self, **kwargs):
        assert kwargs["ServerSideEncryption"] == "AES256"
        if kwargs["IfMatch"] != str(self.revision):
            raise ClientError(
                {
                    "ResponseMetadata": {"HTTPStatusCode": 412},
                    "Error": {"Code": "PreconditionFailed"},
                },
                "PutObject",
            )
        self.raw = kwargs["Body"]
        self.revision += 1
        return dict(VersionId=str(self.revision))


@pytest.fixture
def env(monkeypatch):
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[1]))
    from deploy.aws.cloud import execution as e
    from deploy.aws.cloud import providers as p

    for key, value in dict(
        RECOVERY="test",
        AWS_REGION="us-east-1",
        POLICY_SHA="test",
        JOB_ROLE="arn:aws:iam::123456789012:role/faraday-batch-test",
        ECR_PREFIX="ghcr.io/example/",
        OUTPUT_PREFIX="s3://test/",
    ).items():
        monkeypatch.setenv(key, value)
    store = Store()
    monkeypatch.setattr(e.ledger, "aws", lambda service: store)

    def reject(*args, **kwargs):
        raise AssertionError("Unexpected network call")

    monkeypatch.setattr(p, "aws", reject)
    monkeypatch.setattr(p, "post", reject)
    monkeypatch.setattr(p.targets, "read", reject)
    monkeypatch.setattr(p.targets, "parameter", reject)
    day = datetime.now(UTC).date().isoformat()
    baseline = dict(
        id="one",
        provider="aws",
        region="us-east-1",
        sku="ml.g5.xlarge",
        qualified=True,
        workload_id="mixed",
        seconds=60,
        measured_on=day,
        failures=0,
        isolated=True,
        hourly_usd=3,
        billing_increment_s=1,
        minimum_s=60,
        other_usd=0,
        transfer_usd=0,
        overhead_s=30,
        correct=95,
        unsafe=0,
        p95_ms=90,
        batching="continuous",
        best_correct=95,
    )
    work = dict(
        id="mixed",
        label="Mixed",
        operation="inference",
        samples=100,
        regions=["us-east-1"],
        min_correct=91,
        max_p95_ms=100,
        max_unsafe=0,
        deadline_s=400,
        options=[
            baseline,
            dict(baseline, id="two", provider="shadeform", sku="A10", hourly_usd=1),
            dict(baseline, id="three", provider="modal", sku="A10G", hourly_usd=2),
        ],
    )
    ticket = dict(serial="one", expires=int(time.time()) + 1200, profiles={})

    def sign():
        ticket["profiles"] = {
            r["id"]: dict(
                evidence=e.fingerprint(r),
                runtime_s=180,
                hold_cents=40,
                operation=work["operation"],
                image=IMAGE,
                cloud="private",
                host=HOST,
            )
            for r in work["options"]
        }

    sign()
    policy = dict(
        providers=["aws", "modal", "shadeform"],
        limit_cents=40,
        synthetic_only=True,
        tickets={"mixed": ticket},
    )
    monkeypatch.setattr(e.routing, "study", lambda: [work])
    monkeypatch.setattr(e, "policy", lambda: policy)

    def call(action, **arguments):
        return e.handler(dict(action=action, arguments=arguments), None)

    return SimpleNamespace(
        e=e, p=p, work=work, policy=policy, store=store, call=call, sign=sign, ticket=ticket
    )


def ready(env, monkeypatch):
    monkeypatch.setattr(env.p, "preflight", lambda *args: {})


@pytest.mark.parametrize("operation", ["train", "inference"])
def test_automatic_provider_ranking_and_fail_closed(env, monkeypatch, operation):
    ready(env, monkeypatch)
    env.work["operation"] = operation
    env.sign()

    def quote():
        return env.call("preview_job", workload="mixed")

    assert quote()["choice"]["provider"] == "shadeform"
    opts = env.work["options"]
    opts[1].update(p95_ms=105, best_correct=80)
    env.sign()
    assert quote()["choice"]["provider"] == "modal"
    opts[2]["hourly_usd"] = 0.001  # evidence no longer matches
    assert quote()["choice"]["provider"] == "aws"
    env.ticket["profiles"]["one"]["hold_cents"] = 1
    assert not quote()["launch_enabled"]
    env.policy["limit_cents"] = 0
    assert not quote()["launch_enabled"]
    assert env.store.revision == 1


def test_lost_start_never_replayed_or_released(env, monkeypatch):
    ready(env, monkeypatch)
    count = []

    def timeout(job):
        assert env.call("list_jobs")["available_cents"] == 0
        count.append(job["job_id"])
        raise TimeoutError("private details")

    monkeypatch.setattr(env.p, "start", timeout)
    preview = env.call("preview_job", workload="mixed")
    kwargs = dict(workload="mixed", quote=preview["quote"])
    for i in range(3):
        result = env.call("submit_job", **kwargs)
        assert result["replayed"] == (i > 0)
        assert result["job"]["state"] == "unconfirmed"
        assert not any(x in str(result) for x in ("private", "handle", "image", "quote"))
    assert len(count) == 1
    assert env.call("list_jobs")["held_cents"] == 40
    assert env.call("get_job", job_id=count[0])["job"]["state"] == "unconfirmed"


def test_etag_contention_and_changed_route(env, monkeypatch):
    ready(env, monkeypatch)
    calls = []
    monkeypatch.setattr(env.p, "start", lambda job: calls.append(job))
    params = dict(workload="mixed", quote=env.call("preview_job", workload="mixed")["quote"])
    old, etag = env.e.ledger.load()
    env.e.ledger.save({}, etag)
    with pytest.raises(env.e.ledger.Conflict):
        env.e.submit(params, old, etag, int(time.time()))
    del env.ticket["profiles"]["two"]
    assert "error" in env.call("submit_job", **params)
    assert not calls
    for extra in (dict(provider="aws"), dict(key="secret"), dict(runtime=1), dict(hold_cents=1)):
        assert "error" in env.call("submit_job", **params, **extra)
    assert env.store.revision == 2


def test_aws_contract_stop_and_reconcile(env, monkeypatch):
    from botocore.session import Session
    from botocore.validate import validate_parameters

    model = Session().get_service_model("sagemaker").operation_model("CreateTrainingJob")
    rows = []
    stops = []

    def create(**kwargs):
        try:
            validate_parameters(kwargs, model.input_shape)
        except Exception as exc:
            pytest.fail(str(exc))
        assert kwargs["EnableNetworkIsolation"] and kwargs["ResourceConfig"]["InstanceCount"] == 1
        assert "RetryStrategy" not in kwargs
        assert kwargs["StoppingCondition"] == dict(MaxRuntimeInSeconds=180)
        rows.append(dict(kwargs, TrainingJobStatus="InProgress"))
        return dict(TrainingJobArn="arn:test/" + kwargs["TrainingJobName"])

    client = SimpleNamespace(
        create_training_job=create,
        describe_training_job=lambda **kw: rows[0],
        stop_training_job=lambda **kw: stops.append(kw),
    )
    monkeypatch.setattr(env.p, "aws", lambda s: client)
    result = env.call("preview_job", workload="mixed")
    assert result["choice"]["provider"] == "aws"
    job = env.call("submit_job", workload="mixed", quote=result["quote"])["job"]
    assert job["state"] == "submitted"
    job_id = job["job_id"]
    assert env.call("get_job", job_id=job_id)["job"]["state"] == "running"
    assert env.call("stop_job", job_id=job_id)["job"]["state"] == "stopping"
    assert stops == [dict(TrainingJobName="fc-batch-" + job_id)]
    rows[0]["TrainingJobStatus"] = "Stopped"
    env.call("sweep")
    assert env.call("get_job", job_id=job_id)["job"]["state"] == "stopped"
    assert env.call("list_jobs")["held_cents"] == 40
    assert len(rows) == 1


def test_shadeform_authenticated_rate_lifecycle(env, monkeypatch):
    p = env.p
    calls = []
    offer = dict(available=True, rental_type="on_demand", region="us-east-1")
    item = dict(
        cloud="private",
        shade_instance_type="A10",
        deployment_type="container",
        hourly_price=100,
        num_gpus=1,
        availability=[offer],
    )

    def get(host, path, headers):
        assert host == p.SHADE and headers == {"X-API-KEY": "secret-key"}
        if path.endswith("/info"):
            return 200, dict(id="rental", name=calls[0][1]["name"], status="active")
        return 200, dict(instance_types=[item])

    def post(host, path, headers, payload):
        calls.append((path, payload))
        return {"id": "rental"}

    monkeypatch.setattr(p.targets, "parameter", lambda n: {"key": "secret-key"})
    monkeypatch.setattr(p.targets, "read", get)
    monkeypatch.setattr(p, "post", post)
    q = env.call("preview_job", workload="mixed")
    assert q["choice"]["provider"] == "shadeform"

    def submit():
        return env.call("submit_job", workload="mixed", quote=q["quote"])

    offer["rental_type"] = "spot"
    assert "error" in submit()
    offer["rental_type"] = "on_demand"
    item["hourly_price"] = 101
    assert "error" in submit()
    item["hourly_price"] = 100
    assert not calls
    job = submit()["job"]
    path, data = calls[0]
    assert path.endswith("/create") and data["auto_delete"]["spend_threshold"] == "0.40"
    assert data["auto_delete"]["date_threshold"].endswith("Z")
    assert data["launch_configuration"]["docker_configuration"]["port_mappings"] == []
    assert env.call("get_job", job_id=job["job_id"])["job"]["state"] == "running"
    assert env.call("stop_job", job_id=job["job_id"])["job"]["state"] == "stopping"
    assert calls[-1][0] == "/v1/instances/rental/delete"


def test_modal_regional_binding(env, monkeypatch):
    p = env.p
    regional = HOST.replace(".modal.run", ".us-east.modal.run")
    cfg = dict(host=regional, key="test-key", secret="very-secret")
    monkeypatch.setattr(p.targets, "parameter", lambda name: cfg)
    assert p.modal_headers(regional)["Modal-Key"] == cfg["key"]
    with pytest.raises(ValueError):
        p.modal_headers(HOST)
    for host in (regional + ".example.org", regional.replace("us-east", "arbitrary")):
        cfg["host"] = host
        with pytest.raises(ValueError):
            p.modal_headers(host)


def test_modal_private_binding_and_no_host_override(env, monkeypatch):
    p = env.p
    health = dict(
        service="faraday-batch",
        profile="three",
        sku="A10G",
        region="us-east-1",
        timeout=180,
        job_id=env.e.fingerprint(["mixed", "one"])[:32],
        expires=env.ticket["expires"],
        operation="inference",
        image=IMAGE,
    )
    auth = dict(host=HOST, key="test-key", secret="very-secret")
    calls = []

    def post(host, path, headers, data):
        assert host == HOST and headers["Modal-Secret"] == auth["secret"]
        calls.append(data["action"])
        if data["action"] == "health":
            return health
        return dict(id="fc-test", state="completed")

    monkeypatch.setattr(p.targets, "parameter", lambda name: auth)
    monkeypatch.setattr(p.targets, "post_probe", lambda *args: 401)
    monkeypatch.setattr(p, "post", post)
    approved = env.call("preview_job", workload="mixed")
    assert approved["choice"]["provider"] == "modal"
    changed = copy.deepcopy(approved)
    auth["host"] = "other.invalid"
    assert "error" in env.call("submit_job", workload="mixed", quote=approved["quote"])
    auth["host"] = HOST
    health["image"] = "changed"
    assert "error" in env.call("submit_job", workload="mixed", quote=approved["quote"])
    health["image"] = IMAGE
    job = env.call("submit_job", workload="mixed", quote=changed["quote"])["job"]
    assert job["state"] == "submitted" and calls.count("start") == 1
    assert env.call("get_job", job_id=job["job_id"])["job"]["state"] == "completed"


def test_execution_role_is_disabled_until_release(env):
    from deploy.aws.cloud_stack import template

    arn = "arn:aws:lambda:us-east-1:123456789012:function:faraday-studio-aabbccddeeff:1"

    def stack(policy=None):
        return template(
            dict(arn=arn, asset="b" * 64, bucket="test", key="a/b"),
            dict(Pool="us-east-1_test", Client="test"),
            {"a" * 36: "operator@example.invalid"},
            "lab",
            "Admin",
            "c" * 64,
            [env.work],
            policy,
        )["Resources"]

    default = stack()
    assert "PollJobs" not in default
    for grant in ("s3:PutObject", "iam:PassRole", "sagemaker:", "ssm:GetParameter"):
        assert grant not in str(default["ExecutionRole"])
    with pytest.raises(ValueError):
        stack(dict(env.policy, role="arn:aws:iam::123456789012:role/AdministratorAccess"))
    approved = stack(dict(env.policy, role="arn:aws:iam::123456789012:role/faraday-batch-test"))
    for role in ("GatewayRole", "RecheckRole", "BackupRole", "TargetsRole"):
        assert "sagemaker:" not in str(approved[role])
        assert "iam:PassRole" not in str(approved[role])
    grants = str(approved["ExecutionRole"])
    assert "sagemaker:NetworkIsolation" in grants and "s3:if-match" in grants
    assert "training-job/fc-batch-" in grants
    assert "ssm:GetParameter" in grants and "execution/ledger.json" in grants
    assert "sweep" in str(approved["PollJobs"])


def test_approved_ui_and_mcp_share_quote_and_receipt(env, monkeypatch):
    from deploy.aws.cloud import gateway, mcp

    ready(env, monkeypatch)
    calls = []

    def launch(job):
        calls.append(job["job_id"])
        return "receipt"

    monkeypatch.setattr(env.p, "start", launch)

    def invoke(target, payload):
        assert target == "EXECUTION"
        return env.e.handler(payload, None)

    monkeypatch.setattr(gateway, "invoke", invoke)
    data = {"content-type": "application/x-www-form-urlencoded"}
    page = gateway.job_request("/cloud/jobs/preview_job", data, b"workload=mixed")
    assert page["statusCode"] == 200
    preview = env.call("preview_job", workload="mixed")

    assert preview["quote"].encode() in base64.b64decode(page["body"])
    assert (
        gateway.job_request("/cloud/jobs/submit_job", data, b"quote=x&quote=y")["statusCode"] == 400
    )
    assert (
        gateway.job_request("/cloud/jobs/submit_job", {"content-type": "application/json"}, b"{}")[
            "statusCode"
        ]
        == 403
    )
    role = "arn:aws:sts::123456789012:assumed-role/Operator"
    monkeypatch.setenv("MCP_ROLE", role)
    ctx = dict(
        routeKey="POST /mcp",
        http={"method": "POST"},
        authorizer={"iam": {"userArn": role + "/one"}},
    )
    args = {"workload": "mixed", "quote": preview["quote"]}
    body = json.dumps(
        dict(
            jsonrpc="2.0", method="tools/call", id=1, params=dict(name="submit_job", arguments=args)
        )
    ).encode()
    out = mcp.serve(ctx, {"content-type": "application/json"}, body)
    assert not json.loads(base64.b64decode(out["body"]))["result"]["isError"]
    page = gateway.job_request(
        "/cloud/jobs/submit_job", data, b"workload=mixed&quote=" + args["quote"].encode()
    )
    assert page["statusCode"] == 200
    assert preview["job_id"].encode() in base64.b64decode(page["body"])
    assert len(calls) == 1


def test_scheduler_requires_exact_opt_in_and_never_resubmits(env, monkeypatch):
    ready(env, monkeypatch)
    starts = []

    def start(job):
        starts.append(job["job_id"])
        return "tracked"

    monkeypatch.setattr(env.p, "start", start)
    monkeypatch.setattr(env.p, "inspect", lambda job, stop: "completed")
    env.policy["limit_cents"] = 100
    for consent in (False, "true", 1):
        env.ticket["auto_submit"] = consent
        assert env.call("sweep") == dict(active=0)
        assert not starts
    env.ticket["auto_submit"] = True
    env.ticket["expires"] = 1
    assert env.call("sweep") == dict(active=0)
    env.ticket["expires"] = int(time.time()) + 1200
    assert env.call("sweep")["job"]["provider"] == "shadeform"
    assert env.call("sweep") == dict(active=1)
    assert env.call("sweep") == dict(active=0)
    assert len(starts) == 1
    assert env.call("list_jobs")["held_cents"] == 40
    assert not env.e.valid("sweep", {})


def test_unfunded_quote_still_explains_cost_without_provider_access(env, monkeypatch):
    from deploy.aws.cloud import views

    monkeypatch.setattr(env.p, "preflight", lambda *a: pytest.fail("no preflight"))
    env.policy["limit_cents"] = 0
    data = env.call("preview_job", workload="mixed")
    assert data["estimate"]["provider"] == "aws" and data["estimate"]["correct"] == 95
    assert not data["launch_enabled"] and "quote" not in data
    assert "95 of 100 correct" in views.job(data)
    assert "submit_job" not in views.job(data)
    assert "error" in env.call("submit_job", workload="mixed", quote="b" * 64)
    assert env.store.revision == 1
    env.store.raw = b"{}"
    assert "error" in env.call("list_jobs")
    assert env.store.revision == 1
