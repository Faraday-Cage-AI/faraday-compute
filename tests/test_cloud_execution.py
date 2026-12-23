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
    # Exercise queue races and timeouts without crossing a quote boundary by chance.
    # Scope the clock to the two dispatch modules so SDK timers keep running.
    now = int(time.time())
    clock = SimpleNamespace(time=lambda: now)
    monkeypatch.setattr(e, "time", clock)
    monkeypatch.setattr(e.fleet, "time", clock)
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
    ticket = dict(serial="one", expires=now + 1200, profiles={})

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


def test_window_charge_is_covered_by_approval_and_hold(env, monkeypatch):
    ready(env, monkeypatch)
    row = env.work["options"][1]
    assert env.call("preview_job", workload="mixed")["choice"]["provider"] == "shadeform"
    row["per_window_usd"] = 0.001
    assert env.call("preview_job", workload="mixed")["choice"]["provider"] == "modal"
    env.sign()
    assert env.call("preview_job", workload="mixed")["choice"]["provider"] == "shadeform"
    row["per_window_usd"] = 0.39
    env.sign()
    quote = env.call("preview_job", workload="mixed")
    assert quote["choice"]["provider"] == "modal"
    assert any(item["profile"] == row["id"] for item in quote["excluded"])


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
        env.e.submit(params, old, etag, int(env.e.time.time()))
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
        configuration=dict(gpu_type="A10", gpu_manufacturer="NVIDIA", num_gpus=1),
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
    for price in [False, 0, "100", 100.0]:
        offer["hourly_price"] = price
        assert "error" in submit()
    del offer["hourly_price"]
    item["configuration"]["gpu_type"] = "L4"
    assert "error" in submit()
    item["configuration"]["gpu_type"] = "A10"
    assert not calls
    job = submit()["job"]
    path, data = calls[0]
    assert path.endswith("/create") and data["auto_delete"]["spend_threshold"] == "0.40"
    assert data["rental_type"] == "on_demand"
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
    env.ticket["expires"] = int(env.e.time.time()) + 1200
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


@pytest.fixture
def batch(env, monkeypatch):
    from botocore.session import Session
    from botocore.validate import validate_parameters

    from deploy.aws.cloud import lora

    cfg = lora.WORKLOAD
    env.policy.update(tickets={cfg: env.ticket}, providers=["aws"], limit_cents=100)
    env.work.update(id=cfg, operation="train", samples=96, deadline_s=900)
    baseline = dict(env.work["options"][0], workload_id=cfg, sku="ml.g6.2xlarge", hourly_usd=1.222)
    env.work["options"] = [dict(baseline, id="two", sku="ml.g5.4xlarge", hourly_usd=2.03), baseline]
    env.sign()
    worker = lora.gpu.sha(Path(lora.gpu.__file__))
    for name, value in dict(
        LORA_IMAGE=IMAGE,
        LORA_WORKER=worker,
        LORA_MODEL="input/model/",
        POLICY_BUCKET="test",
        OUTPUT_PREFIX="s3://test/studio-cloud/results/",
    ).items():
        monkeypatch.setenv(name, value)
    for binding in env.ticket["profiles"].values():
        binding.update(worker_sha=worker, runtime_s=900, hold_cents=100)
    env.lora = lora
    env.rows = []
    model = Session().get_service_model("sagemaker").operation_model("CreateTrainingJob")

    def create(**kw):
        validate_parameters(kw, model.input_shape)
        env.rows.append(dict(kw, TrainingJobStatus="InProgress", SecondaryStatus="Downloading"))
        return dict(TrainingJobArn="arn:test/" + kw["TrainingJobName"])

    env.stops = []
    env.sm = SimpleNamespace(
        create_training_job=create,
        describe_training_job=lambda **kw: env.rows[0],
        stop_training_job=lambda **kw: env.stops.append(kw),
    )
    monkeypatch.setattr(env.p, "aws", lambda service: env.sm)
    monkeypatch.setattr(lora, "aws", lambda service: env.sm)
    env.preview = lambda: env.call("preview_job", workload=cfg)
    env.submit = lambda preview: env.call("submit_job", workload=cfg, quote=preview["quote"])
    return env


@pytest.mark.parametrize("sku", ["ml.g5.xlarge", "ml.g6.xlarge"])
def test_lower_rate_host_needs_its_own_measurement_and_approval(batch, sku):
    item = batch.work["options"][0]
    item.update(sku=sku, hourly_usd=1.10)
    # Changing the SKU or price invalidates the original ticket.
    assert [r["sku"] for r in batch.preview()["capacity"]] == ["ml.g6.2xlarge"]
    binding = batch.ticket["profiles"][item["id"]]
    binding.update(evidence=batch.e.fingerprint(item))
    q = batch.preview()
    assert [r["sku"] for r in q["capacity"]] == [sku, "ml.g6.2xlarge"]
    assert batch.submit(q)["job"]["state"] == "submitted"
    (row,) = batch.rows
    assert row["EnableNetworkIsolation"] and row["EnableManagedSpotTraining"] is False
    assert row["ResourceConfig"]["InstancePreferences"][0]["InstanceType"] == sku
    assert row["ResourceConfig"]["InstanceCount"] == 1


def test_cloud_lora_signed_capacity_and_receipt(batch, monkeypatch):
    from deploy.aws.cloud import views

    q = batch.preview()
    assert [x["sku"] for x in q["capacity"]] == ["ml.g6.2xlarge", "ml.g5.4xlarge"]
    assert "ml.g5.4xlarge" in views.job(q)
    assert "Review Qwen3-4B" in views.job_panel(batch.call("list_jobs"))
    batch.ticket["profiles"]["two"]["hold_cents"] = 10
    assert "error" in batch.submit(q)
    assert len(batch.preview()["capacity"]) == 1
    batch.ticket["profiles"]["two"]["hold_cents"] = 100
    job = batch.submit(batch.preview())["job"]
    assert job["state"] == "submitted"
    row = batch.rows[0]
    assert row["EnableNetworkIsolation"] and row["ResourceConfig"]["InstanceCount"] == 1
    assert row["Environment"]["ORDER_PROTOCOL"] == "balance"
    assert row["EnableManagedSpotTraining"] is False
    assert "TrainingPlanArn" not in row["ResourceConfig"]
    assert row["AlgorithmSpecification"]["ContainerEntrypoint"][0] == "python"
    assert "RetryStrategy" not in row
    assert batch.submit(q)["replayed"] and len(batch.rows) == 1

    def check():
        return batch.call("get_job", job_id=job["job_id"])["job"]

    assert check()["stage"] == "Loading weights"
    row["ResourceConfig"].update(SelectedInstanceType="ml.g5.4xlarge", SelectedInstanceCount=1)
    assert check()["selected_sku"] == "ml.g5.4xlarge"
    row.update(TrainingJobStatus="Completed", BillableTimeInSeconds=195)
    row["ModelArtifacts"] = {
        "S3ModelArtifacts": row["OutputDataConfig"]["S3OutputPath"]
        + row["TrainingJobName"]
        + "/output/model.tar.gz"
    }
    batch.sm.get_object = lambda **kw: dict(Body=io.BytesIO(b"test"), ServerSideEncryption="AES256")

    def verified(raw, protocol):
        assert raw == b"test" and protocol == "balance"
        return dict(
            gpu="NVIDIA A10G",
            worker_sha256=batch.ticket["profiles"]["two"]["worker_sha"],
            steps=128,
            train_and_validate_s=24,
            adapter_sha256="f" * 64,
            test_sha="d" * 64,
            base=dict(correct=48),
            lora=dict(correct=92, count=96, false_ship=1, p50_ms=43, p95_ms=45),
        )

    monkeypatch.setattr(batch.lora.verify, "verify", verified)
    saved = check()
    assert saved["state"] == "completed" and saved["result"]["correct"] == 92
    assert saved["compute_usd"] == 0.109958
    assert "92/96" in views.job(dict(job=saved))
    assert "arn:" not in str(saved) and "s3://" not in str(saved)
    assert batch.call("list_jobs")["jobs"] == [saved]
    assert batch.call("list_jobs")["available_cents"] == 0


@pytest.mark.parametrize("action", ["recover", "stop", "expire"])
def test_interrupted_queue_claim(batch, monkeypatch, action):
    with monkeypatch.context() as patch:
        patch.setattr(batch.e, "dispatch", lambda job: job)
        job = batch.submit(batch.preview())["job"]
    assert job["state"] == "queued" and not batch.rows
    stored = batch.e.ledger.load()[0][job["job_id"]]
    if action == "stop":
        assert batch.call("stop_job", job_id=job["job_id"])["job"]["state"] == "stopped"
    if action == "expire":
        monkeypatch.setenv("POLICY_SHA", "changed")
    batch.call("sweep")
    batch.e.dispatch(stored)
    batch.call("sweep")
    assert len(batch.rows) == int(action == "recover")
    if action == "recover":
        assert batch.call("stop_job", job_id=job["job_id"])["job"]["state"] == "stopping"
        assert batch.stops == [dict(TrainingJobName="fc-batch-" + job["job_id"])]
    assert batch.call("list_jobs")["held_cents"] == 100


def test_cloud_lora_rejects_substitution_and_wrong_archive(batch):
    q = batch.preview()
    batch.ticket["profiles"]["one"]["worker_sha"] = "a" * 64
    assert "error" in batch.submit(q)
    job = batch.submit(batch.preview())["job"]
    row = batch.rows[0]
    row["EnableNetworkIsolation"] = False
    assert batch.call("get_job", job_id=job["job_id"])["job"]["state"] == "unconfirmed"
    row.update(
        EnableNetworkIsolation=True,
        TrainingJobStatus="Completed",
        BillableTimeInSeconds=190,
        ModelArtifacts={"S3ModelArtifacts": "s3://test/another-job/output/model.tar.gz"},
    )
    row["ResourceConfig"].update(SelectedInstanceType="ml.g5.4xlarge", SelectedInstanceCount=1)
    final = batch.call("get_job", job_id=job["job_id"])["job"]
    assert final["state"] == "failed" and "result" not in final
    assert len(batch.rows) == 1


def test_worker_release_preserves_receipts_and_refuses_unfinished_jobs(env, monkeypatch):
    from deploy.aws.cloud_stack import deployment_guard

    outputs = dict(Execution="fn", Recovery="test")
    storage = env.store
    write = storage.put_object

    def put(**kw):
        return dict(write(**kw), ETag=str(storage.revision))

    monkeypatch.setattr(storage, "put_object", put)
    for state in ("queued", "submitting", "submitted", "running", "unconfirmed", "stopping"):
        jobs = {"one": dict(state=state, hold_cents=100)}
        env.e.ledger.save(jobs, str(storage.revision))
        before = storage.raw
        with (
            pytest.raises(RuntimeError, match="Reconcile"),
            deployment_guard(storage, "test", outputs),
        ):
            pytest.fail("Cannot update an active worker")
        assert before == storage.raw
    jobs = {"one": dict(state="completed", hold_cents=100)}
    env.e.ledger.save(jobs, str(storage.revision))
    stale = str(storage.revision)
    with deployment_guard(storage, "test", outputs):
        with pytest.raises(ValueError):
            env.e.ledger.load()
        with pytest.raises(env.e.ledger.Conflict):
            env.e.ledger.save({}, stale)
    with pytest.raises(env.e.ledger.Conflict):
        env.e.ledger.save({}, stale)
    assert env.e.ledger.load()[0] == jobs
    assert env.e.ledger.committed(jobs) == 100
    with pytest.raises(TimeoutError), deployment_guard(storage, "test", outputs):
        raise TimeoutError("lost contact during deployment")
    with pytest.raises(ValueError):
        env.e.ledger.load()


def test_worker_role_access_is_scoped(batch):
    from deploy.aws.cloud_stack import template

    region = "us-east-1"
    account = "123456789012"
    image = f"{account}.dkr.ecr.{region}.amazonaws.com/faraday-training@sha256:" + "a" * 64
    cfg = dict(
        image=image, worker_sha="f" * 64, model_prefix="pilot/inputs/qwen4b/" + "c" * 40 + "/"
    )

    def stack():
        return template(
            dict(
                arn=f"arn:aws:lambda:{region}:{account}:function:faraday-studio-aabbccddeeff:1",
                asset="a" * 64,
                bucket="test",
                key="a/b",
            ),
            dict(Pool="us-east-1_test", Client="test"),
            {"b" * 36: "operator@example.invalid"},
            "lab",
            "Admin",
            "c" * 64,
            [batch.work],
            dict(batch.policy, lora=cfg),
        )["Resources"]

    resources = stack()
    worker = str(resources["BatchWorker"])
    assert "logs:CreateLogGroup" in worker
    assert "ssm:" not in worker and "iam:PassRole" not in worker
    assert "training-job/fc-batch-*" in worker and "s3:prefix" in worker
    assert "studio-cloud/results/fc-batch-*/output/model.tar.gz" in str(resources["ExecutionRole"])
    assert "sagemaker:CreateTrainingJob" not in str(resources["GatewayRole"])
    cfg["model_prefix"] = "private/other/"
    with pytest.raises(ValueError):
        stack()


@pytest.fixture
def routed(batch, monkeypatch):
    from deploy.aws.cloud import fleet
    from deploy.qualification import gpu

    q = fleet.WORK
    train, _, test, _ = gpu.split("balance")
    common = dict(
        batch.work["options"][0],
        workload_id=q,
        seconds=180,
        p95_ms=40,
        worker_sha=gpu.sha(Path(gpu.__file__)),
        test_sha=gpu.digest(test),
        training_sha=gpu.digest(train),
    )
    study = dict(
        batch.work,
        id=q,
        deadline_s=1200,
        regions=["us-east-1", "auto", "desmoines-usa-1"],
        options=[
            dict(common, id="a", hourly_usd=1.5),
            dict(common, id="b", sku="L4", provider="modal", region="auto", hourly_usd=1.2),
            dict(
                common,
                id="c",
                sku="L40S",
                provider="shadeform",
                region="desmoines-usa-1",
                hourly_usd=0.98,
            ),
        ],
    )
    cfg = dict(
        serial="testing-one", expires=batch.ticket["expires"], qualify_all=False, study=study
    )
    batch.policy.update(
        limit_cents=330, tickets={}, fleet=cfg, providers=["modal", "aws", "shadeform"]
    )
    batch.fleet = fleet
    batch.cfg = cfg
    batch.preview = lambda: batch.call("preview_job", workload=q)
    batch.submit = lambda p: batch.call("submit_job", workload=q, quote=p["quote"])
    batch.get = lambda: batch.call("get_job", job_id=batch.id)["job"]
    batch.id = batch.e.fingerprint([q, cfg["serial"]])[:32]
    batch.calls = []
    monkeypatch.setattr(fleet, "start", lambda j, r: batch.calls.append(r["provider"]))
    return batch


def test_fleet_quote_age_budget_and_quality(routed):
    from deploy.aws.cloud import views

    r = routed
    q = r.preview()
    assert q["launch_enabled"] and q["hold_cents"] == 330
    assert [a["provider"] for a in q["routes"]] == ["shadeform", "modal", "aws"]
    assert "shadeform" in views.job(q) and "Compare GPU routes" in views.job_panel(
        r.call("list_jobs")
    )
    r.policy["limit_cents"] = 329
    assert not r.preview()["launch_enabled"]
    r.policy["limit_cents"] = 330
    a, b, c = r.cfg["study"]["options"]
    c["unsafe"] = 1
    b["measured_on"] = "2001-01-01"
    assert r.preview()["choice"]["provider"] == "aws"
    assert "error" in r.submit(q) and not r.calls
    a["best_correct"] = 10
    assert not r.preview()["launch_enabled"]
    b["training_sha"] = "x"
    assert "error" in r.preview()


def test_fleet_compares_total_rental_time_and_false_releases_on_smaller_hosts(routed):
    study = routed.cfg["study"]
    study.update(min_correct=90, max_unsafe=3, max_p95_ms=100)
    large = study["options"][0]
    large.update(seconds=198, overhead_s=0, hourly_usd=2.03, best_correct=92, unsafe=1)
    small = dict(large, id="small", sku="ml.g5.xlarge", hourly_usd=1.408, seconds=187)
    light = dict(
        large,
        id="light",
        sku="ml.g6.xlarge",
        hourly_usd=1.127,
        seconds=179,
        best_correct=93,
        unsafe=3,
    )
    study["options"].extend([small, light])

    def aws_route():
        (row,) = [r for r in routed.fleet.rank(routed.cfg) if r["provider"] == "aws"]
        return row["profile"]

    assert aws_route() == "light"
    study["max_unsafe"] = 1
    assert aws_route() == "small"
    small["overhead_s"] = 140
    assert aws_route() == large["id"]


def test_fleet_unavailable_then_confirmed_success_stops(routed, monkeypatch):
    r = routed
    q = r.preview()
    first = r.submit(q)
    assert first["job"]["state"] == "running" and r.calls == ["shadeform"]
    assert r.submit(q)["replayed"] and len(r.calls) == 1

    def external(job, route):
        if route["provider"] == "shadeform":
            return "unavailable", {"stage": "Price changed"}
        return "completed", dict(stage="OK", result=dict(correct=92, false_ship=0, p95_ms=30))

    monkeypatch.setattr(r.fleet, "external", external)
    moved = r.get()
    assert moved["attempts"][0]["state"] == "unavailable"
    assert moved["state"] == "running" and r.calls == ["shadeform", "modal"]
    receipt = r.get()
    assert receipt["state"] == "completed" and receipt["selected_provider"] == "modal"
    assert r.get() == receipt and r.calls == ["shadeform", "modal"]
    assert r.call("list_jobs")["held_cents"] == 330


def test_fleet_quote_expires_at_the_half_hour_before_dispatch(routed, monkeypatch):
    r = routed
    boundary = (int(r.e.time.time()) // 1800 + 1) * 1800
    r.cfg["expires"] = boundary + 1200
    monkeypatch.setattr(r.e.time, "time", lambda: boundary - 1)
    quote = r.preview()
    assert quote["expires"] == boundary
    monkeypatch.setattr(r.e.time, "time", lambda: boundary)
    assert r.submit(quote) == {"error": "Quote changed or expired. Preview again."}
    assert not r.calls and not r.e.ledger.load()[0]
    assert r.call("list_jobs")["held_cents"] == 0
    fresh = r.preview()
    assert fresh["quote"] != quote["quote"]
    assert r.submit(fresh)["job"]["job_id"] == r.id
    assert r.calls == ["shadeform"]


def test_fleet_never_races_or_switches_on_unknown(routed, monkeypatch):
    r = routed

    def start(job, route):
        r.calls.append(route["provider"])
        raise TimeoutError

    monkeypatch.setattr(r.fleet, "start", start)
    monkeypatch.setattr(r.fleet, "external", lambda *args: (_ for _ in ()).throw(TimeoutError()))
    actual_save = r.e.ledger.save

    def race(jobs, etag):
        actual_save(jobs, etag)
        first = jobs[r.id]
        if first["state"] == "queued":
            monkeypatch.setattr(r.e.ledger, "save", actual_save)
            r.fleet.advance(first)

    monkeypatch.setattr(r.e.ledger, "save", race)
    q = r.preview()
    assert r.submit(q)["job"]["job_id"] == r.id
    assert r.get()["state"] == "unconfirmed" and r.get()["state"] == "unconfirmed"
    assert r.calls == ["shadeform"] and r.submit(q)["replayed"]


def test_fleet_unacceptable_results_are_not_capacity_failures(routed, monkeypatch):
    r = routed
    monkeypatch.setattr(
        r.fleet,
        "external",
        lambda *_: ("completed", dict(stage="OK", result=dict(correct=91, false_ship=1, p95_ms=2))),
    )
    r.submit(r.preview())
    assert r.get()["state"] == "failed"
    assert r.get()["state"] == "failed" and r.calls == ["shadeform"]


def test_fleet_only_explicit_comparison_runs_all_providers(routed, monkeypatch):
    r = routed
    r.cfg["qualify_all"] = True
    complete = ("completed", dict(stage="OK", result=dict(correct=93, false_ship=0, p95_ms=32)))
    monkeypatch.setattr(r.fleet, "external", lambda *_: complete)
    monkeypatch.setattr(r.lora, "inspect", lambda *_: complete)
    r.submit(r.preview())
    for _ in range(6):
        j = r.get()
    assert r.calls == ["shadeform", "modal", "aws"] and j["state"] == "completed"
    assert len(j["attempts"]) == 3 and j["selected_provider"] == "shadeform"


def test_fleet_provider_boundaries(routed):
    from deploy.aws.cloud import controller
    from deploy.aws.fleet_stack import controllers

    r = routed
    route = r.preview()["routes"][0]
    item = dict(
        cloud="massedcompute",
        deployment_type="vm",
        configuration=dict(
            num_gpus=1,
            memory_in_gb=80,
            storage_in_gb=300,
            gpu_type="L40S",
            gpu_manufacturer="NVIDIA",
        ),
        availability=[dict(region=route["region"], available=True, rental_type="on_demand")],
        shade_instance_type="L40S",
        hourly_price=98,
    )
    assert controller.available(dict(instance_types=[item]), route)
    assert not controller.available(dict(instance_types=[dict(item, num_gpus=2)]), route)
    item["hourly_price"] = 99
    assert not controller.available(dict(instance_types=[item]), route)
    resources = {}
    grants = []

    def add(key, kind, **props):
        resources[key] = props

    controllers(
        add,
        dict(modal_sdk=dict(workspace="sample"), bucket="bucket"),
        "us-east-1",
        "123456789012",
        "f" * 64,
        dict(r.policy, lora=True),
        grants,
    )
    roles = json.dumps(grants)
    assert (
        "states:StartExecution" in roles
        and "codebuild:StartBuild" not in roles
        and "ssm:" not in roles
    )
    for p, other in (("Modal", "shadeform"), ("Shadeform", "modal-sample-deploy")):
        assert other not in json.dumps(resources[p + "RunnerRole"])
        assert r.id in json.dumps(resources[p + "Runner"])
        assert "StartBuild" in json.dumps(resources[p + "LaunchRole"])
        assert "Override" not in json.dumps(resources[p + "Flow"])
        assert ": null" not in json.dumps(resources[p + "Flow"])


def test_routed_public_vm_is_never_a_private_recommendation(routed):
    r = routed
    study = r.cfg["study"]
    shade = study["options"][2]
    shade.update(isolated=False, public_synthetic_only=True)
    assert r.preview()["choice"]["network_isolated"] is False
    assert r.e.routing.select(study, {"shadeform"})["choice"] is None
    shade["public_synthetic_only"] = False
    assert r.preview()["choice"]["provider"] == "modal"


def test_routed_no_automatic_switch_on_cancel(routed, monkeypatch):
    r = routed
    r.submit(r.preview())
    assert r.call("stop_job", job_id=r.id)["job"]["state"] == "stopping"
    monkeypatch.setattr(r.fleet, "external", lambda *_: ("stopped", dict(stage="Released")))
    assert r.get()["state"] == "stopped"
    assert r.calls == ["shadeform"]


def test_routed_deadline_limits_and_visible_rates(routed):
    from deploy.aws.cloud import views

    r = routed
    q = r.preview()
    assert q["runtime_s"] == 1200
    assert "$0.98/hour · 960 seconds maximum" in views.job(q)
    r.cfg["study"]["deadline_s"] = 950
    smaller = r.preview()
    assert smaller["runtime_s"] == 950
    assert [a["provider"] for a in smaller["routes"]] == ["aws"]
    assert "error" in r.submit(q) and not r.calls
    r.cfg["study"]["deadline_s"] = 300
    assert not r.preview()["launch_enabled"]
    r.cfg["qualify_all"] = True
    r.cfg["study"]["deadline_s"] = 950
    assert not r.preview()["launch_enabled"]
    r.cfg["study"]["deadline_s"] = 1200
    assert r.preview()["runtime_s"] == 3600


def test_routed_stop_after_allocation_cannot_advance(routed, monkeypatch):
    r = routed
    r.cfg["study"]["options"][0]["hourly_usd"] = 0.90
    monkeypatch.setattr(r.lora, "inspect", lambda *_: ("stopped", dict(stage="Job stopped")))
    assert r.submit(r.preview())["job"]["state"] == "running"
    assert r.get()["state"] == "stopped"
    assert r.get()["state"] == "stopped" and r.calls == ["aws"]
    for mode in (True, False):
        job = dict(routes=[{}, {}], qualify_all=mode)
        assert r.fleet.next_state(job, [dict(state="stopped")], False) == "stopped"
        assert r.fleet.next_state(job, [dict(state="invalid")], False) == "unconfirmed"


def test_routed_receipt_matches_active_and_selected_route(routed, monkeypatch):
    from deploy.aws.cloud import views

    r = routed
    r.submit(r.preview())
    monkeypatch.setattr(r.fleet, "external", lambda *_: ("unavailable", dict(stage="No GPU")))
    active = r.get()
    assert active["attempts"][0]["state"] == "unavailable"
    assert "modal · L4 · running" in views.job_line(active)
    receipt = dict(active, state="completed", selected_provider="modal", selected_sku="L4")
    receipt["attempts"].append(dict(provider="aws", sku="ml.g5.4xlarge", stage="Done"))
    html = views.job(dict(job=receipt))
    assert "modal · L4 · completed" in html and "b · $3.30 reserved" in html
    assert "Verify the model output separately" not in html


def test_approved_cheap_worker_still_needs_matching_evidence(env, monkeypatch):
    checked = []

    def preflight(item, binding, cache):
        checked.append(item["provider"])
        return {}

    monkeypatch.setattr(env.p, "preflight", preflight)
    env.work.update(model="orders-v1", concurrency=8, min_memory_gib=24, min_window_s=60)
    for item in env.work["options"]:
        item.update(model="orders-v1", concurrency=8, memory_gib=24)
    # These options are approved, connected and cheaper, but do not fit the run.
    env.work["options"][1]["memory_gib"] = 16
    env.work["options"][2]["concurrency"] = 1
    env.sign()
    review = env.call("preview_job", workload="mixed")
    assert review["choice"]["provider"] == "aws"
    env.work["options"][0]["seconds"] = 55
    env.sign()
    env.work["options"].append(None)
    denied = env.call("preview_job", workload="mixed")
    assert not denied["launch_enabled"]
    assert all(isinstance(row["profile"], str) for row in denied["excluded"])
    assert checked == ["aws"]
    assert not json.loads(env.store.raw)["jobs"]


@pytest.mark.parametrize("reason", ["cancel", "deadline"])
def test_unreachable_provider_keeps_stop_until_observed(env, monkeypatch, reason):
    ready(env, monkeypatch)
    env.policy["providers"] = ["modal"]
    calls = []

    def inspect(job, stop=False):
        calls.append(stop)
        assert env.e.ledger.load()[0][job["job_id"]]["cancel"] is True
        if len(calls) <= 2:
            raise TimeoutError
        return "stopped"

    monkeypatch.setattr(env.p, "start", lambda j: "worker")
    monkeypatch.setattr(env.p, "inspect", inspect)
    preview = env.call("preview_job", workload="mixed")
    job = env.call("submit_job", workload="mixed", quote=preview["quote"])["job"]
    if reason == "deadline":
        monkeypatch.setattr(env.e.time, "time", lambda: job["stop_at"] + 1)
        env.call("sweep")
    else:
        result = env.call("stop_job", job_id=job["job_id"])["job"]
        assert result["state"] == "unconfirmed" and result["cancel"]
    assert env.call("list_jobs")["held_cents"] == 40
    env.call("sweep")
    assert env.call("list_jobs")["jobs"][0]["state"] == "unconfirmed"
    env.call("sweep")
    assert env.call("list_jobs")["jobs"][0]["state"] == "stopped"
    assert calls == [True] * 3
    assert env.call("list_jobs")["held_cents"] == 40


def test_cancel_cannot_lose_late_create_handle(env, monkeypatch):
    ready(env, monkeypatch)

    def launch(j):
        env.call("stop_job", job_id=j["job_id"])
        return "original"

    preview = env.call("preview_job", workload="mixed")
    monkeypatch.setattr(env.p, "start", launch)
    job = env.call("submit_job", workload="mixed", quote=preview["quote"])["job"]
    assert job["state"] == "stopping" and job["cancel"]
    seen = []

    def inspect(j, stop=False):
        seen.append((j["handle"], stop))
        return "stopped"

    monkeypatch.setattr(env.p, "inspect", inspect)
    env.call("sweep")
    assert seen == [("original", True)]


def test_modal_probe_after_lost_stop(env, monkeypatch):
    monkeypatch.setattr(env.p, "modal_headers", lambda host: {})
    calls = []

    def post(host, path, headers, body):
        calls.append(body["action"])
        if body["action"] == "stop":
            raise TimeoutError
        return dict(id="fc-test", state="running" if len(calls) == 1 else "stopped")

    monkeypatch.setattr(env.p, "post", post)
    job = dict(job_id="batch", handle="fc-test", provider="modal", host=HOST)
    with pytest.raises(TimeoutError):
        env.p.inspect(job, stop=True)
    assert env.p.inspect(job, stop=True) == "stopped"
    assert calls == ["status", "stop", "status"]


def test_training_completion_alone_cannot_release_retained_compute(env):
    from deploy.aws.cloud import lora

    row = {"TrainingJobStatus": "Completed", "ResourceConfig": {"KeepAlivePeriodInSeconds": 300}}
    for status in [None, "Available", "Reused", "InUse", "unexpected"]:
        if status:
            row["WarmPoolStatus"] = {"Status": status}
        with pytest.raises(ValueError, match="termination unconfirmed"):
            lora.check_termination(row)
    row["WarmPoolStatus"] = {"Status": "Terminated"}
    lora.check_termination(row)


@pytest.fixture
def portable(env, monkeypatch):
    env.policy["limit_cents"] = 120
    env.ticket["capacity_failover"] = True
    env.work["options"][0]["hourly_usd"] = 0.7
    env.sign()
    ready(env, monkeypatch)
    monkeypatch.setattr(env.e.portable, "time", env.e.time)
    env.calls = []
    env.preview = lambda: env.call("preview_job", workload="mixed")
    env.submit = lambda q: env.call("submit_job", workload="mixed", quote=q["quote"])
    env.poll = lambda: env.call("get_job", job_id=env.id)["job"]
    env.id = env.e.fingerprint(["mixed", "one"])[:32]

    def start(job):
        env.calls.append(job["provider"])
        if job["provider"] == "aws":
            raise ClientError(
                {"Error": {"Code": "InsufficientInstanceCapacity"}}, "CreateTrainingJob"
            )
        return "private-handle"

    monkeypatch.setattr(env.p, "start", start)
    return env


@pytest.mark.parametrize("operation", ["train", "inference"])
def test_approved_routes_reserve_once_and_switch_immediately(portable, operation, monkeypatch):
    from deploy.aws.cloud import views

    r = portable
    r.work["operation"] = operation
    r.sign()
    q = r.preview()
    assert q["hold_cents"] == 120 and q["capacity_failover"]
    assert [v["provider"] for v in q["routes"]] == ["aws", "shadeform", "modal"]
    assert "95/100 correct" in views.job(q)
    j = r.submit(q)["job"]
    assert [v["state"] for v in j["attempts"]] == ["unavailable", "running"]
    assert j["provider"] == "shadeform" and r.calls == ["aws", "shadeform"]
    assert "workers" not in j and "private-handle" not in str(j) and IMAGE not in str(q)
    assert r.submit(q)["replayed"]
    monkeypatch.setattr(r.p, "inspect", lambda worker, stop: "submitted")
    assert r.poll()["state"] == "submitted"
    monkeypatch.setattr(r.p, "inspect", lambda worker, stop: "failed")
    assert r.poll()["state"] == "failed"
    assert r.calls == ["aws", "shadeform"] and r.call("list_jobs")["held_cents"] == 120


def test_capacity_refresh_moves_past_unavailable_worker_without_renting(portable, monkeypatch):
    r = portable
    q = r.preview()

    def check(item, binding, cache):
        if item["id"] == "two" and r.calls:
            raise ValueError("Rate no longer available")
        return {}

    monkeypatch.setattr(r.p, "preflight", check)
    j = r.submit(q)["job"]
    assert j["provider"] == "modal" and r.calls == ["aws", "modal"]
    assert [v["state"] for v in j["attempts"]] == ["unavailable", "unavailable", "running"]
    assert not r.call("list_jobs")["available_cents"]


def test_capacity_quote_commits_to_all_providers_and_images(portable):
    r = portable
    q = r.preview()
    r.policy["limit_cents"] = 119
    assert not r.preview()["launch_enabled"]
    r.policy["limit_cents"] = 120
    r.ticket["profiles"]["two"]["image"] = IMAGE[:-1] + "c"
    assert "error" in r.submit(q)
    r.sign()
    r.work["options"][2]["hourly_usd"] = 1.2
    r.sign()
    assert "error" in r.submit(q)
    assert not r.calls and r.store.revision == 1


@pytest.mark.parametrize(
    "error",
    [
        TimeoutError(),
        ClientError({"Error": {"Code": "AccessDenied"}}, "CreateTrainingJob"),
        ClientError({"Error": {"Code": "InsufficientInstanceCapacity"}}, "DescribeTrainingJob"),
    ],
)
def test_capacity_no_second_create_on_unconfirmed(portable, monkeypatch, error):
    r = portable

    def start(job):
        r.calls.append(job["provider"])
        raise error

    monkeypatch.setattr(r.p, "start", start)
    q = r.preview()
    assert r.submit(q)["job"]["state"] == "unconfirmed"
    assert r.poll()["state"] == "unconfirmed"
    assert r.submit(q)["replayed"] and r.calls == ["aws"]
    assert r.call("list_jobs")["held_cents"] == 120


def test_capacity_stop_races_create_and_sweep(portable, monkeypatch):
    r = portable

    def start(job):
        r.calls.append(job["provider"])
        r.call("stop_job", job_id=r.id)
        return "private-handle"

    r.work["options"].pop(0)
    monkeypatch.setattr(r.p, "start", start)
    j = r.submit(r.preview())["job"]
    assert j["cancel"] and j["state"] == "stopping"

    def inspect(job, stop):
        assert stop and job["handle"] == "private-handle"
        return "stopped"

    monkeypatch.setattr(r.p, "inspect", inspect)
    assert r.poll()["state"] == "stopped" and r.calls == ["shadeform"]


def refusal():
    return dict(
        TrainingJobStatus="Failed",
        SecondaryStatus="Failed",
        FailureReason="CapacityError: Insufficient capacity for this instance type.",
        SecondaryStatusTransitions=[{"Status": "Pending"}, {"Status": "Failed"}],
    )


@pytest.mark.parametrize(
    "change",
    [
        {"TrainingStartTime": 1},
        {"ModelArtifacts": {"S3ModelArtifacts": "bad"}},
        {"BillableTimeInSeconds": 1},
        {"TrainingTimeInSeconds": 2},
        {"FailureReason": "AlgorithmError: CapacityError: insufficient instances"},
        {"SecondaryStatusTransitions": []},
        {"WarmPoolStatus": {"Status": "Available"}},
        {"SecondaryStatusTransitions": [{"Status": "Downloading"}, {"Status": "Failed"}]},
        {"SecondaryStatus": "Training"},
        {"TrainingJobStatus": "InProgress"},
        {"ResourceConfig": {"SelectedInstanceType": "ml.g5.4xlarge"}},
    ],
)
def test_capacity_requires_positive_no_allocation_evidence(env, change):
    from deploy.aws.cloud import capacity

    assert not capacity.refused(dict(refusal(), **change))


@pytest.mark.parametrize("case", ["refused", "used", "different", "expired", "cancel"])
def test_fleet_aws_accepted_then_failed(routed, case, monkeypatch):
    r = routed
    r.cfg["study"]["options"][0]["hourly_usd"] = 0.7
    assert r.submit(r.preview())["job"]["state"] == "running"
    assert r.calls == ["aws"]
    j = r.e.ledger.load()[0][r.id]
    row = r.lora.spec(r.fleet.aws_child(j, j["routes"][0]))
    row.update(refusal())
    r.rows.append(row)
    if case == "used":
        row["BillableTimeInSeconds"] = 1
    if case == "different":
        row["RoleArn"] = "another"
    if case == "expired":
        monkeypatch.setattr(r.fleet, "time", SimpleNamespace(time=lambda: j["launch_until"]))
    if case == "cancel":
        r.call("stop_job", job_id=r.id)
    receipt = r.get()
    if case == "refused":
        assert r.calls == ["aws", "shadeform"]
        assert receipt["attempts"][0]["state"] == "unavailable"
        assert receipt["state"] == "running"
    else:
        assert r.calls == ["aws"] and receipt["state"] != "completed"
    assert r.call("list_jobs")["held_cents"] == 330


def test_delayed_capacity_failure_skips_long_worker_and_keeps_deadline(routed, monkeypatch):
    r = routed
    r.cfg["study"]["options"][0]["hourly_usd"] = 0.7
    r.cfg["study"]["options"][1]["hourly_usd"] = 0.85
    q = r.preview()
    assert [a["provider"] for a in q["routes"]] == ["aws", "modal", "shadeform"]
    r.submit(q)
    j = r.e.ledger.load()[0][r.id]
    r.rows.append(dict(r.lora.spec(r.fleet.aws_child(j, j["routes"][0])), **refusal()))
    monkeypatch.setattr(r.fleet, "time", SimpleNamespace(time=lambda: j["created"] + 120))
    checked = r.get()
    assert [a["state"] for a in checked["attempts"]] == ["unavailable", "unavailable", "running"]
    assert r.calls == ["aws", "shadeform"] and j["stop_at"] == checked["stop_at"]


def test_decline_and_cancel_during_preflight_never_launch(portable, monkeypatch):
    r = portable

    def changed(item, binding, cache):
        if r.calls:
            r.call("stop_job", job_id=r.id)
        return {}

    monkeypatch.setattr(r.p, "preflight", changed)
    assert r.submit(r.preview())["job"]["state"] == "stopped"
    assert r.calls == ["aws"]


def test_capacity_cancel_during_provider_reply_never_switches(portable, monkeypatch):
    r = portable

    def start(job):
        r.calls.append(job["provider"])
        r.call("stop_job", job_id=r.id)
        raise ClientError({"Error": {"Code": "InsufficientInstanceCapacity"}}, "CreateTrainingJob")

    monkeypatch.setattr(r.p, "start", start)
    r.submit(r.preview())
    j = r.poll()
    assert j["cancel"] and j["state"] in {"stopping", "stopped"}
    assert r.calls == ["aws"]


def test_capacity_inference_worker_window_and_racing_poll(portable, monkeypatch):
    r = portable
    r.work.pop("deadline_s")
    r.work["options"].pop(0)

    def start(job):
        r.calls.append(job["provider"])
        assert r.poll()["state"] == "unconfirmed"
        return "test-handle"

    monkeypatch.setattr(r.p, "start", start)
    q = r.preview()
    assert q["runtime_s"] == 180
    r.submit(q)

    def inspect(job, stop):
        assert job["handle"] == "test-handle" and not stop
        return "running"

    monkeypatch.setattr(r.p, "inspect", inspect)
    assert r.poll()["state"] == "running" and r.calls == ["shadeform"]


def test_capacity_alternatives_need_review_for_every_attempt(routed, monkeypatch):
    r = routed

    def external(job, route):
        if route["provider"] == "shadeform":
            return "unavailable", dict(stage="No GPU")
        return "completed", dict(stage="OK", result=dict(correct=92, false_ship=0, p95_ms=30))

    monkeypatch.setattr(r.fleet, "external", external)
    r.submit(r.preview())
    r.get()
    assert r.get()["state"] == "completed"
    ledger = r.e.ledger
    jobs, _ = ledger.load()
    evidence = [
        dict(provider="shadeform", evidence_sha256="1" * 64, metered_cents=0),
        dict(provider="modal", evidence_sha256="2" * 64, metered_cents=8),
    ]
    row = dict(
        original_sha256=ledger.receipt_hash(jobs[r.id]),
        evidence_sha256="3" * 64,
        metered_cents=8,
        buffer_cents=1,
    )
    assert ledger.committed(jobs) == 330
    for entries in (
        None,
        evidence[1:],
        evidence[::-1],
        [dict(evidence[0], metered_cents=1), evidence[1]],
        [dict(evidence[0], evidence_sha256="2" * 64), evidence[1]],
        [evidence[0], dict(evidence[1], metered_cents=2)],
    ):
        with pytest.raises(ValueError):
            ledger.reconcile(jobs, {r.id: dict(row, attempt_evidence=entries)})
    change = {r.id: dict(row, attempt_evidence=evidence)}
    after = ledger.reconcile(jobs, change)
    assert ledger.committed(after) == 9 and ledger.committed(jobs) == 330
    assert ledger.reconcile(after, change) == after


def test_expired_approval_displays_read_only_failover_scenarios(routed):
    from deploy.aws.cloud import views

    r = routed
    r.cfg["expires"] = 0
    q = r.preview()
    assert q["launch_enabled"] is False and "quote" not in q and "job_id" not in q
    plan = q["capacity_forecast"]
    assert plan["benchmark_only"] and plan["order"] == ["shadeform", "modal", "aws"]
    cases = {x["provider"]: x for x in plan["unavailable"]}
    assert cases["aws"]["immediate"] == ["shadeform", "modal"]
    assert cases["aws"]["after_120s"] == ["shadeform"]
    assert cases["shadeform"]["after_120s"] == ["aws"]
    book = r.call("list_jobs")
    assert "View GPU failover" in views.job_panel(book) and book["previewable"] == []
    html = views.job(q)
    assert "GPU failover" in html and "submit_job" not in html
    assert r.call("submit_job", workload=r.fleet.WORK, quote="a" * 64).get("error")
    for item in r.cfg["study"]["options"]:
        item["measured_on"] = "2000-01-01"
    q = r.preview()
    assert not q["capacity_forecast"]["order"] and "Refresh" in views.job(q)
    assert not r.calls and r.store.revision == 1
