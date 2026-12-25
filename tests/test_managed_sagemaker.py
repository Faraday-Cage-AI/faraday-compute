"""Exercise AWS dispatch, recovery, isolation and cleanup without paid resources."""

import copy
import hashlib
import io
import json
import runpy
import tarfile
import time
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace
from uuid import uuid4

import botocore.session
import pytest
from botocore.exceptions import ClientError, ReadTimeoutError
from botocore.validate import validate_parameters
from fastapi import FastAPI
from fastapi.testclient import TestClient
from test_managed_runs import create_budget, profile, request_for

from faraday_compute.inference_models import ChatRequest, InferenceError
from faraday_compute.managed_api import managed_router
from faraday_compute.managed_controller import ManagedController
from faraday_compute.managed_models import ManagedProfile, ServeSavedModel
from faraday_compute.managed_runs import ManagedRuns
from faraday_compute.managed_sagemaker import SageMakerBackend
from faraday_compute.managed_sagemaker_storage import extract_artifact
from faraday_compute.managed_serving import SavedServing
from faraday_compute.model_inventory import ModelInventory
from faraday_compute.model_snapshot import inspect_model
from faraday_compute.source_demo import run_data_demo
from faraday_compute.source_eligibility import SourceBlocked
from faraday_compute.store import Conflict

ACCOUNT = "123456789012"
REGISTRY = f"{ACCOUNT}.dkr.ecr.us-east-1.amazonaws.com/worker@sha256:"


def error(code, message="test provider failure"):
    return ClientError({"Error": {"Code": code, "Message": message}}, "test")


class Cloud:
    def __init__(self):
        self.objects, self.calls, self.data = {}, [], {}
        self.hidden, self.create_error, self.accept_then_timeout = False, None, False
        self.session = botocore.session.Session()

    def __getattr__(self, operation):
        def call(**request):
            self.calls.append(
                (operation, copy.deepcopy({k: v for k, v in request.items() if k != "Body"}))
            )
            if operation == "get_caller_identity":
                return {
                    "Account": ACCOUNT,
                    "Arn": f"arn:aws:sts::{ACCOUNT}:assumed-role/workload/pod",
                }
            if operation == "list_tags":
                path, name = request["ResourceArn"].split(":", 5)[-1].split("/")
                return {"Tags": self.objects[(path.replace("-", "_"), name)]["Tags"]}
            if operation == "head_object":
                if request["Key"] not in self.data:
                    raise error("404")
                return self.data[request["Key"]]
            if operation == "put_object":
                assert request["IfNoneMatch"] == "*"
                assert len(request["Body"].read()) == request["ContentLength"]
                self.data[request["Key"]] = {
                    k: request[k]
                    for k in ("ContentLength", "Metadata", "ServerSideEncryption", "ChecksumSHA256")
                }
                return {}
            if operation == "get_public_access_block":
                return {
                    "PublicAccessBlockConfiguration": dict.fromkeys(
                        [
                            "BlockPublicAcls",
                            "IgnorePublicAcls",
                            "BlockPublicPolicy",
                            "RestrictPublicBuckets",
                        ],
                        True,
                    )
                }
            if operation == "get_bucket_encryption":
                return {
                    "ServerSideEncryptionConfiguration": {
                        "Rules": [
                            {"ApplyServerSideEncryptionByDefault": {"SSEAlgorithm": "AES256"}}
                        ]
                    }
                }
            if operation == "get_bucket_location":
                return {"LocationConstraint": None}
            resource = operation.split("_", 1)[1]
            name_key, arn_key, path = {
                "training_job": ("TrainingJobName", "TrainingJobArn", "training-job"),
                "model": ("ModelName", "ModelArn", "model"),
                "endpoint_config": ("EndpointConfigName", "EndpointConfigArn", "endpoint-config"),
                "endpoint": ("EndpointName", "EndpointArn", "endpoint"),
                "schedule": ("Name", "Arn", "schedule/default"),
            }[resource]
            name = request[name_key]
            # Each kind has its own namespace; equal names are deliberate.
            key = (resource, name)
            if operation.startswith("create_"):
                service = "scheduler" if resource == "schedule" else "sagemaker"
                model = self.session.get_service_model(service)
                api = "".join(part.title() for part in operation.split("_"))
                try:
                    validate_parameters(request, model.operation_model(api).input_shape)
                except Exception as exc:
                    raise AssertionError(str(exc)) from exc
                if self.create_error and resource == "training_job":
                    raise self.create_error
                value = copy.deepcopy(request)
                value.update(
                    {
                        arn_key: f"arn:aws:{service}:us-east-1:{ACCOUNT}:{path}/{name}",
                        "CreationDate" if resource == "schedule" else "CreationTime": datetime.now(
                            UTC
                        ),
                    }
                )
                value.pop("ClientToken", None)
                if resource == "training_job":
                    value.update(TrainingJobStatus="InProgress", SecondaryStatus="Starting")
                elif resource == "endpoint":
                    value.update(EndpointStatus="Creating")
                self.objects[key] = value
                self.objects[name] = value
                if self.accept_then_timeout and resource == "training_job":
                    raise ReadTimeoutError(endpoint_url="https://aws.invalid")
                return {arn_key: value[arn_key]}
            if operation.startswith(("describe_", "get_")):
                if key not in self.objects or (self.hidden and resource == "training_job"):
                    raise error("ResourceNotFoundException")
                return copy.deepcopy(self.objects[key])
            if operation == "update_training_job":
                model = self.session.get_service_model("sagemaker")
                validate_parameters(request, model.operation_model("UpdateTrainingJob").input_shape)
                assert request == {
                    "TrainingJobName": name,
                    "ResourceConfig": {"KeepAlivePeriodInSeconds": 0},
                }
                self.objects[key]["ResourceConfig"].update(request["ResourceConfig"])
                return {}
            if operation == "stop_training_job":
                self.objects[key]["TrainingJobStatus"] = "Stopped"
                return {}
            if operation == "delete_endpoint":
                self.objects[key]["EndpointStatus"] = "Deleting"
                return {}
            if operation.startswith("delete_"):
                self.objects.pop(key, None)
                return {}
            raise AssertionError(operation)

        return call


class Session:
    def __init__(self, cloud, method="container-role"):
        self.cloud, self.method = cloud, method

    def get_credentials(self):
        return SimpleNamespace(method=self.method)

    def set_config_variable(self, *_):
        pass

    def create_client(self, service, **kwargs):
        assert kwargs["config"].retries["total_max_attempts"] == 1
        assert kwargs["config"].proxies == {}
        return self.cloud


@pytest.fixture
def aws_managed(settings, tmp_path, request):
    base = tmp_path / "base"
    base.mkdir()
    for name in ("config.json", "tokenizer_config.json", "tokenizer.json", "model.safetensors"):
        (base / name).write_text("synthetic integrity fixture")
    yield from aws_managed_with_base(settings, base, getattr(request, "param", 4))


def aws_managed_with_base(settings, base, max_concurrency=4):
    settings = replace(settings, apply_enabled=True)
    digest = inspect_model(base)["sha256"]
    body = profile(settings).model_dump(mode="json")
    body["models"][0]["sha256"] = digest
    body["compute"].update(
        backend="aws-sagemaker",
        gpu_count=1,
        worker_image=REGISTRY + "a" * 64,
        full_hourly_usd="1.515",
        worker_arch="amd64",
        aws={
            "region": "us-east-1",
            "account_id": ACCOUNT,
            "workload_role_arn": f"arn:aws:iam::{ACCOUNT}:role/workload",
            "execution_role_arn": f"arn:aws:iam::{ACCOUNT}:role/execution",
            "cleanup_role_arn": f"arn:aws:iam::{ACCOUNT}:role/cleanup",
            "bucket": "managed-private-test",
            "prefix": "fc-managed",
            "serving_image": REGISTRY + "b" * 64,
            "instance_types": ["ml.g6.xlarge", "ml.g5.xlarge"],
            "max_artifact_bytes": 1024 * 1024,
        },
    )
    inference = create_budget(settings, max_concurrency=max_concurrency)
    runs = ManagedRuns(settings, ManagedProfile.model_validate(body), inference)
    target = runs.files.model_folder(runs.profile.models[0].model_dump())
    target.parent.mkdir(parents=True)
    base.rename(target)
    cloud = Cloud()
    backend = SageMakerBackend(runs, Session(cloud))
    controller = ManagedController(runs, backend)
    controller.accepting = lambda: True
    source = run_data_demo(settings.data_dir / "example", runs.files.sources, settings.tenant)[
        "dataset"
    ]["id"]
    job_request = request_for(
        source,
        training_timeout_seconds=600,
        serving_seconds=900,
        max_training_usd="2",
        max_serving_usd="2",
    )
    yield runs, backend, cloud, job_request
    inference.close()


@pytest.mark.parametrize("method", ["sft", "dpo"])
def test_managed_example_preserves_reviewed_request(aws_managed, tmp_path, method):
    execute = runpy.run_path(str(Path("examples/managed_lora.py")))["execute"]
    runs, _, cloud, request = aws_managed
    app = FastAPI()

    @app.middleware("http")
    async def principal(request, call_next):
        request.state.principal = {}
        return await call_next(request)

    app.include_router(managed_router(runs))
    plan = tmp_path / "example-plan.json"
    options = SimpleNamespace(
        action="preview",
        name="example",
        dataset=request.source.id,
        model=None,
        method=method,
        rank=8,
        steps=24,
        batch_size=2,
        gradient_accumulation_steps=1,
        requests=5,
        metric="json_match",
        plan=plan,
    )
    with TestClient(app, base_url="https://example.test") as client:

        def invoke(action):
            return execute(client, SimpleNamespace(action=action, plan=plan))

        assert invoke("catalog")["available"]
        preview = execute(client, options)
        assert preview["request"]["recipe"]["method"] == method
        assert preview["reserved"] is False and plan.stat().st_mode & 0o777 == 0o600
        with pytest.raises(FileExistsError):
            execute(client, options)
        with TestClient(app, base_url="https://different.test") as other:
            with pytest.raises(ValueError, match="another workspace"):
                execute(other, SimpleNamespace(action="submit", plan=plan))
        # Reusing the same registered model name for new weights invalidates the plan.
        original = runs.profile
        runs.profile = copy.deepcopy(original)
        runs.profile.models[0].sha256 = "f" * 64
        with pytest.raises(Conflict, match="Compute settings changed"):
            invoke("submit")
        assert not runs.list()["items"] and not cloud.calls
        runs.profile = original
        run = invoke("submit")
        assert run["request"] == preview["request"]
        assert invoke("submit") == invoke("status") == run
        assert invoke("metrics")["run_id"] == run["id"]
        assert invoke("stop")["stop_requested"]
        assert len(runs.list()["items"]) == 1 and not cloud.calls


def test_managed_example_connection(monkeypatch):
    connection = runpy.run_path(str(Path("examples/managed_lora.py")))["connection"]
    monkeypatch.setenv("FARADAY_API_TOKEN", "only-for-test")
    monkeypatch.delenv("CF_ACCESS_CLIENT_SECRET", raising=False)
    monkeypatch.setenv("CF_ACCESS_CLIENT_ID", "example")
    for origin in ("http://test", "https://u:test@host", "https://host/path", "https://host?q=1"):
        monkeypatch.setenv("FARADAY_WORKSPACE", origin)
        with pytest.raises(ValueError, match="HTTPS workspace"):
            connection()
    monkeypatch.setenv("FARADAY_WORKSPACE", "https://example.test")
    with pytest.raises(ValueError, match="both company access"):
        connection()
    monkeypatch.setenv("CF_ACCESS_CLIENT_SECRET", "example-secret")
    with connection() as client:
        assert not client.follow_redirects and not client.trust_env
        assert client.headers["Authorization"] == "Bearer only-for-test"
        assert client.headers["CF-Access-Client-Secret"] == "example-secret"


@pytest.mark.parametrize("method", ["sft", "dpo"])
def test_prepare_lora_uses_real_admission_without_holds_or_dispatch(aws_managed, method):
    runs, _, cloud, request = aws_managed
    app = FastAPI()

    @app.middleware("http")
    async def principal(request, call_next):
        request.state.principal = {}
        return await call_next(request)

    app.include_router(managed_router(runs))
    path = "/v1/managed-runs"
    compact = dict(
        name="adapter",
        dataset=request.source.id,
        method=method,
        lora_rank=8,
        metric="json_match",
        max_steps=24,
        batch_size=2,
        gradient_accumulation_steps=1,
    )
    with TestClient(app) as client:
        initial = client.get(path + "/catalog").json()
        option = next(x for x in initial["training_options"] if x["method"] == method)
        assert option["training_file"] == f"train.{method}.jsonl"
        assert option["adapter"] == "lora" and option["models"] == ["tiny"]
        assert option["rank"] == {"min": 1, "max": 128, "default": 16}
        for change in (
            {"lora_rank": 0},
            {"lora_rank": 129},
            {"batch_size": 33},
            {"gradient_accumulation_steps": 0},
            {"method": "lora"},
            {"lora_rank": True},
            {"instance_type": "unapproved"},
        ):
            assert client.post(path + "/prepare", json=compact | change).status_code == 422
        preview = client.post(path + "/prepare", json=compact)
        assert preview.status_code == 200, preview.text
        payload = preview.json()
        body = payload["request"]
        assert payload["reserved"] is False and payload["adapter"] == "lora"
        assert payload["training_file"] == option["training_file"]
        assert payload["counts"]["test"] and payload["data_origin"] == "synthetic"
        assert body["model"] == "tiny" and body["recipe"]["method"] == method
        assert body["recipe"]["lora_rank"] == 8 and body["recipe"]["max_steps"] == 24
        assert body["recipe"]["batch_size"] == 2
        assert body["recipe"]["gradient_accumulation_steps"] == 1
        assert body["evaluation"]["metric"] == "json_match"
        assert payload["inference_hold_usd"] == "0.050000"
        assert Decimal(payload["compute_hold_usd"]) > 0
        assert client.post(path + "/prepare", json=body).json() == payload
        assert client.get(path + "/catalog").json() == initial
        assert client.get(path).json()["items"] == [] and not cloud.calls
        run = client.post(path, json=body)
        assert run.status_code == 202 and run.json()["request"] == body
        assert client.post(path, json=body).json() == run.json()
        assert len(runs.list()["items"]) == 1 and not cloud.calls


def test_prepare_rejects_ambiguous_models_expired_capacity_and_missing_funds(aws_managed):
    from faraday_compute.managed_models import ManagedRunOptions

    runs, _, cloud, request = aws_managed
    compact = ManagedRunOptions(name="adapter", dataset=request.source.id, method="sft")
    with pytest.raises(Conflict, match="request count"):
        runs.prepare(compact.model_copy(update={"serving_requests": 1001}))
    with pytest.raises(Conflict, match="base model"):
        runs.prepare(compact.model_copy(update={"model": "missing"}))
    with pytest.raises(Conflict, match="deadline"):
        runs.prepare(request.model_copy(update={"max_training_usd": Decimal(0)}))
    runs.profile.models.append(runs.profile.models[0].model_copy(update={"name": "second"}))
    with pytest.raises(Conflict, match="compatible model"):
        runs.prepare(compact)
    explicit = compact.model_copy(update={"model": "second"})
    assert runs.prepare(explicit)["request"]["model"] == "second"
    runs.controller.accepting = lambda: False
    with pytest.raises(Conflict, match="unavailable"):
        runs.prepare(explicit)
    assert not runs.list()["items"] and not cloud.calls


def staged(fixture):
    runs, backend, cloud, request = fixture
    identifier = runs.submit(request, "test")["id"]
    runs.controller.tick(identifier)
    runs.controller.tick(identifier)
    run = runs.journal.get(identifier)
    assert run["phase"] == "training"
    return run


def test_staging_hashes_each_pinned_model_shard_once_and_rechecks_uploads(aws_managed, monkeypatch):
    from faraday_compute import managed_sagemaker_storage as storage
    from faraday_compute import model_snapshot

    _, backend, cloud, _ = aws_managed
    seen = []
    original = model_snapshot.regular_digest

    def count(path):
        seen.append(path)
        return original(path)

    monkeypatch.setattr(model_snapshot, "regular_digest", count)
    monkeypatch.setattr(storage, "regular_digest", count)
    run = staged(aws_managed)
    contract = backend.storage.inputs(run)
    weights = next(f for f in contract["files"] if f["key"].endswith("/model.safetensors"))
    path = Path(weights["path"])
    assert seen.count(path) == 1
    path.write_bytes(b"changed after staging")
    cloud.data.pop(weights["key"], None)
    with pytest.raises(Conflict, match="upload input changed"):
        backend.storage.ensure_inputs(contract)
    assert weights["key"] not in cloud.data


def test_changed_base_weights_block_sagemaker_before_any_upload(aws_managed):
    runs, _, cloud, request = aws_managed
    run_id = runs.submit(request, "test")["id"]
    run = runs.journal.get(run_id)
    weights = runs.files.model_folder(run["model"]) / "model.safetensors"
    weights.write_bytes(b"changed before staging")
    for _ in range(3):
        runs.controller.tick(run_id)
    current = runs.journal.get(run_id)
    # No provider intent exists. Refuse the changed snapshot and free the run slot.
    assert current["phase"] == "stopping"
    runs.controller.tick(run_id)
    current = runs.journal.get(run_id)
    assert current["phase"] == "failed" and current["result"]["cleanup_complete"]
    assert "mismatch" in current["result"]["reason"]
    assert "training_operations" not in current["result"]
    assert not cloud.calls


def test_warm_input_requires_the_account_and_server_checksum(aws_managed):
    _, backend, cloud, _ = aws_managed
    run = staged(aws_managed)
    contract = backend.storage.inputs(run)
    backend.storage.ensure_inputs(contract)
    cloud.calls.clear()
    backend.storage.ensure_inputs(contract)
    assert len(cloud.calls) == len(contract["files"])
    for operation, args in cloud.calls:
        assert operation == "head_object"
        assert args["ExpectedBucketOwner"] == ACCOUNT and args["ChecksumMode"] == "ENABLED"
    cloud.data[contract["files"][-1]["key"]]["ChecksumSHA256"] = "wrong"
    with pytest.raises(Conflict, match="SHA-256"):
        backend.storage.ensure_inputs(contract)


@pytest.mark.parametrize("alter", ["none", "changed", "short", "long", "missing_etag"])
def test_legacy_crc_only_model_is_read_by_etag_and_verified(aws_managed, monkeypatch, alter):
    _, backend, cloud, _ = aws_managed
    run = staged(aws_managed)
    contract = backend.storage.inputs(run)
    backend.storage.ensure_inputs(contract)
    item = contract["files"][-1]
    old = cloud.data[item["key"]]
    del old["ChecksumSHA256"]
    old["ChecksumCRC32"] = "legacy"
    if alter != "missing_etag":
        old["ETag"] = '"version"'
    data = Path(item["path"]).read_bytes()
    contents = {"changed": b"!" * len(data), "short": data[:-1], "long": data + b"!"}
    body = io.BytesIO(contents.get(alter, data))

    def get_object(**kwargs):
        assert kwargs["IfMatch"] == '"version"' and kwargs["Key"] == item["key"]
        assert kwargs["ExpectedBucketOwner"] == ACCOUNT
        return {"Body": body, "ContentLength": item["bytes"]}

    monkeypatch.setattr(cloud, "get_object", get_object)
    if alter == "none":
        backend.storage.ensure_inputs(contract)
    else:
        with pytest.raises(Conflict, match="Existing AWS object"):
            backend.storage.ensure_inputs(contract)
    assert body.closed == (alter != "missing_etag")


def test_schema_bound_isolated_training_arms_guard_first_and_excludes_heldout(aws_managed):
    runs, backend, cloud, _ = aws_managed
    backend.preflight()
    run = staged(aws_managed)
    runs.controller.tick(run["id"])
    assert runs.get(run["id"])["phase"] == "training"
    calls = [name for name, _ in cloud.calls]
    assert calls.index("create_schedule") < calls.index("create_training_job")
    job = next(body for name, body in cloud.calls if name == "create_training_job")
    assert job["EnableNetworkIsolation"] is True
    assert "RetryStrategy" not in job
    assert job["ResourceConfig"]["InstanceCount"] == 1
    assert {c["ChannelName"] for c in job["InputDataConfig"]} == {"control", "data", "model"}
    assert not any("test.eval" in key for key in cloud.data)
    assert runs.get(run["id"])["progress"]["provider_status"] == "allocating"
    runs.controller.tick(run["id"])
    assert len([x for x in cloud.calls if x[0] == "create_training_job"]) == 1


@pytest.mark.parametrize("method", ["sft", "dpo"])
def test_thinking_mode_is_bound_to_the_training_contract(aws_managed, method):
    from faraday_compute.training_artifact import binding_for

    runs, backend, _, request = aws_managed
    backend.aws.enable_thinking = False
    request.recipe.method = method
    run = staged(aws_managed)
    path = runs.files.folder(run["id"]) / "control/training.json"
    config = json.loads(path.read_text())
    assert config["enable_thinking"] is False
    contract = {k: v for k, v in config.items() if k not in {"artifact_binding", "output_path"}}
    assert binding_for(run["id"], contract).model_dump() == config["artifact_binding"]
    contract["enable_thinking"] = True
    assert binding_for(run["id"], contract).model_dump() != config["artifact_binding"]


def test_lost_create_reply_and_restart_never_repeat_paid_dispatch(aws_managed):
    runs, backend, cloud, _ = aws_managed
    run = staged(aws_managed)
    cloud.accept_then_timeout = cloud.hidden = True
    runs.controller.tick(run["id"])
    assert runs.get(run["id"])["phase"] == "training"
    replacement = ManagedController(runs, SageMakerBackend(runs, Session(cloud)))
    replacement.tick(run["id"])
    cloud.hidden = False
    replacement.tick(run["id"])
    assert runs.get(run["id"])["phase"] == "training"
    assert len([x for x in cloud.calls if x[0] == "create_training_job"]) == 1
    assert sum(Decimal(x["held_usd"]) for x in runs.get(run["id"])["compute"]) == 4


def test_definite_throttle_can_retry_but_retry_intent_is_committed_first(aws_managed, monkeypatch):
    runs, backend, cloud, _ = aws_managed
    run = staged(aws_managed)
    cloud.create_error = error("ThrottlingException")
    runs.controller.tick(run["id"])
    with runs.store.connection() as db:
        rejected = runs.journal.operation(db, run["id"], "training/Job")
        assert rejected["state"] == "rejected" and rejected["receipt"] is None
    cloud.create_error = None
    original = cloud.__class__.__getattr__

    def checked(self, name):
        call = original(self, name)
        if name != "create_training_job":
            return call

        def create(**kwargs):
            with runs.store.connection() as db:
                assert runs.journal.operation(db, run["id"], "training/Job")["state"] == "intent"
            return call(**kwargs)

        return create

    monkeypatch.setattr(Cloud, "__getattr__", checked)
    monkeypatch.setattr(time, "time", lambda: rejected["retry_at"] + 1)
    runs.controller.tick(run["id"])
    with runs.store.connection() as db:
        assert runs.journal.operation(db, run["id"], "training/Job")["receipt"] is not None
    assert len([x for x in cloud.calls if x[0] == "create_training_job"]) == 2


def quota_error(code=400, retries=0):
    return ClientError(
        {
            "Error": {"Code": "ResourceLimitExceeded", "Message": "private AWS limit details"},
            "ResponseMetadata": {"HTTPStatusCode": code, "RetryAttempts": retries},
        },
        "CreateTrainingJob",
    )


def test_quota_wait_survives_restart_then_retries_same_training_job(aws_managed, monkeypatch):
    runs, _, cloud, _ = aws_managed
    run = staged(aws_managed)
    key = run["id"]
    cloud.create_error = quota_error()
    runs.controller.tick(key)
    public = runs.get(key)
    assert public["phase"] == "training"
    assert public["progress"]["provider_status"] == "quota_wait"
    assert "private AWS" not in json.dumps(public)
    op = runs.controller.job_operation(run, "training")
    assert op["state"] == "rejected" and op["quota"] and op["receipt"] is None
    restarted = ManagedController(runs, SageMakerBackend(runs, Session(cloud)))
    cloud.create_error = None
    monkeypatch.setattr(time, "time", lambda: op["retry_at"] - 1)
    restarted.tick(key)
    assert sum(name == "create_training_job" for name, _ in cloud.calls) == 1
    monkeypatch.setattr(time, "time", lambda: op["retry_at"] + 1)
    restarted.tick(key)
    jobs = [body for name, body in cloud.calls if name == "create_training_job"]
    assert len(jobs) == 2 and jobs[0] == jobs[1]
    assert restarted.job_operation(run, "training")["receipt"]
    assert runs.get(key)["progress"]["provider_status"] == "allocating"
    assert runs.get(key)["compute"] == run["compute"]
    assert sum(name == "create_schedule" for name, _ in cloud.calls) == 1


@pytest.mark.parametrize("outcome", ["stop", "deadline", "exhausted"])
def test_quota_refusal_cleans_up_without_a_second_hold(aws_managed, monkeypatch, outcome):
    runs, _, cloud, _ = aws_managed
    run = staged(aws_managed)
    key = run["id"]
    cloud.create_error = quota_error()
    now = time.time()
    monkeypatch.setattr(time, "time", lambda: now)
    for i in range(8 if outcome == "exhausted" else 1):
        runs.controller.tick(key)
        op = runs.controller.job_operation(run, "training")
        assert op["rejections"] == i + 1 and op["state"] == "rejected"
        assert op["retry_at"] - now == min(90, 15 * 2**i)
        now = op["retry_at"]
    if outcome == "stop":
        runs.stop(key, "test")
    elif outcome == "deadline":
        now = run["result"]["training_deadline"]
    for _ in range(3):
        runs.controller.tick(key)
    end = runs.journal.get(key)
    assert end["phase"] == ("stopped" if outcome == "stop" else "failed")
    assert end["result"]["cleanup_complete"]
    assert end["compute"] == run["compute"]
    assert sum(name == "delete_schedule" for name, _ in cloud.calls) == 1
    assert not any(name == "stop_training_job" for name, _ in cloud.calls)
    assert sum(name == "create_training_job" for name, _ in cloud.calls) == (
        8 if outcome == "exhausted" else 1
    )


def test_ambiguous_retry_after_quota_keeps_guard(aws_managed, monkeypatch):
    runs, _, cloud, _ = aws_managed
    run = staged(aws_managed)
    key = run["id"]
    cloud.create_error = quota_error()
    runs.controller.tick(key)
    op = runs.controller.job_operation(run, "training")
    monkeypatch.setattr(time, "time", lambda: op["retry_at"] + 1)
    cloud.create_error = None
    cloud.accept_then_timeout = cloud.hidden = True
    runs.controller.tick(key)
    assert runs.controller.job_operation(run, "training")["state"] == "intent"
    runs.controller.tick(key)
    runs.stop(key, "test")
    runs.controller.tick(key)
    assert runs.get(key)["phase"] == "stopping"
    assert not any(name == "delete_schedule" for name, _ in cloud.calls)
    assert sum(name == "create_training_job" for name, _ in cloud.calls) == 2


@pytest.mark.parametrize("status,retries", [(500, 0), (400, 1)])
def test_uncertain_quota_response_never_authorizes_retry(aws_managed, status, retries):
    runs, _, cloud, _ = aws_managed
    run = staged(aws_managed)
    cloud.create_error = quota_error(status, retries)
    for _ in range(3):
        runs.controller.tick(run["id"])
    assert runs.get(run["id"])["phase"] == "attention"
    assert runs.controller.job_operation(run, "training")["state"] == "intent"
    assert sum(name == "create_training_job" for name, _ in cloud.calls) == 1


def test_cancel_confirms_terminal_job_before_removing_guard_and_keeps_cost_hold(aws_managed):
    runs, backend, cloud, _ = aws_managed
    run = staged(aws_managed)
    runs.controller.tick(run["id"])
    runs.stop(run["id"], "test")
    runs.controller.tick(run["id"])
    assert runs.get(run["id"])["phase"] == "stopping"
    assert not any(c[0] == "delete_schedule" for c in cloud.calls)
    runs.controller.tick(run["id"])
    runs.controller.tick(run["id"])
    assert runs.get(run["id"])["phase"] == "stopped"
    assert sum(Decimal(x["held_usd"]) for x in runs.get(run["id"])["compute"]) == 4


def test_unknown_create_retains_cleanup_guard_until_deadline_and_retry_window(
    aws_managed, monkeypatch
):
    runs, backend, cloud, _ = aws_managed
    run = staged(aws_managed)
    cloud.accept_then_timeout = cloud.hidden = True
    runs.controller.tick(run["id"])
    runs.stop(run["id"], "test")
    runs.controller.tick(run["id"])
    assert not any(c[0] == "delete_schedule" for c in cloud.calls)
    monkeypatch.setattr(
        time, "time", lambda: run["result"]["training_deadline"] + backend.aws.cleanup_seconds + 1
    )
    runs.controller.tick(run["id"])
    assert any(c[0] == "delete_schedule" for c in cloud.calls)


@pytest.mark.parametrize("change", ["image", "isolation", "replacement"])
def test_changed_resource_is_never_adopted_or_deleted(aws_managed, change):
    runs, backend, cloud, _ = aws_managed
    run = staged(aws_managed)
    receipt = runs.controller.dispatch(run, "training", run["result"]["training_deadline"])
    job = cloud.objects[("training_job", receipt["name"])]
    if change == "image":
        job["AlgorithmSpecification"]["TrainingImage"] = REGISTRY + "c" * 64
    elif change == "isolation":
        job["EnableNetworkIsolation"] = False
    else:
        job["CreationTime"] += timedelta(seconds=1)
    with pytest.raises(Conflict):
        backend.observe(run["id"], "training", receipt)
    with pytest.raises(Conflict):
        backend.remove(run["id"], "training", receipt)
    assert not any(c[0] == "stop_training_job" for c in cloud.calls)


def test_canary_reads_identity_and_bucket_with_provisioning_disabled(
    aws_managed, tmp_path, monkeypatch
):
    runs, _, cloud, _ = aws_managed
    profile_path = tmp_path / "synthetic.json"
    body = runs.profile.model_dump(mode="json")
    body["compute"]["aws"]["synthetic_only"] = True
    body["max_active_runs"] = 1
    profile_path.write_text(json.dumps(body))
    settings = replace(
        runs.settings, managed_profile=profile_path, token="x" * 32, apply_enabled=False
    )
    monkeypatch.setenv("FARADAY_CLOUD_ONLY", "1")
    monkeypatch.setattr(type(settings), "from_env", classmethod(lambda cls: settings))
    session = Session(cloud)
    monkeypatch.setattr(botocore.session, "Session", lambda: session)
    script = Path(__file__).resolve().parents[1] / "deploy/aws/studio/canary_check.py"
    canary = runpy.run_path(str(script))
    check = canary["configuration"]
    cloud.calls.clear()
    token, digest, read_only = check()
    assert token == settings.token and len(digest) == 64 and read_only
    assert [op for op, _ in cloud.calls] == [
        "get_caller_identity",
        "get_public_access_block",
        "get_bucket_encryption",
        "get_bucket_location",
    ]
    backend = SageMakerBackend(SimpleNamespace(profile=runs.profile, settings=settings), session)
    cloud.calls.clear()
    with pytest.raises(Conflict, match="provisioning is disabled"):
        backend.preflight()
    assert not cloud.calls
    from faraday_compute.api import create_app

    with pytest.raises(ValueError, match="plan-only"):
        create_app(replace(settings, apply_enabled=True), _read_only_canary=True)
    with pytest.raises(Conflict, match="provisioning is disabled"):
        with TestClient(create_app(settings)):
            pytest.fail("Normal startup must retain the provisioning guard")

    app = create_app(settings, _read_only_canary=True)
    headers = {"Authorization": f"Bearer {token}"}
    with TestClient(app) as client:
        assert not app.state.managed_runs.controller.accepting()
        opening = client.get(canary["CATALOG"], headers=headers)
        assert opening.status_code == 200
        assert opening.headers["X-Faraday-Canary"] == "read-only"
        canary["snapshot"](opening.json(), digest, read_only=True)
        assert opening.json()["available"] is False
        worker = client.get(canary["WORKER"], headers=headers).json()
        assert not worker["running"] and not worker["accepting"]
        for route in (canary["CATALOG"], canary["REQUESTS"], "/v1/session"):
            assert client.get(route).status_code == 401
        assert client.post("/v1/managed-runs", headers=headers, json={}).status_code == 404
        assert client.get("/w/home/v1/session", headers=headers).status_code == 404
        assert client.get("/docs", headers=headers).status_code == 404
    assert [op for op, _ in cloud.calls] == [
        "get_caller_identity",
        "get_public_access_block",
        "get_bucket_encryption",
        "get_bucket_location",
    ]
    cloud.calls.clear()
    session.method = "env"
    with pytest.raises(Conflict, match="workload credentials"):
        check()
    assert not cloud.calls


@pytest.mark.parametrize("method", ["env", "sso", "shared-credentials-file"])
def test_personal_or_static_credentials_cannot_provision(aws_managed, method):
    runs, _, cloud, _ = aws_managed
    backend = SageMakerBackend(runs, Session(cloud, method))
    with pytest.raises(Conflict, match="automatically renewed"):
        backend.preflight()
    assert not cloud.calls


def test_catalog_exposes_profile_scoped_headroom_and_prevents_unfunded_gpu(aws_managed):
    runs, _, cloud, request = aws_managed
    prior = runs.catalog()
    assert prior["compute"]["device"] == "gpu" and prior["compute"]["gpu_count"] == 1
    assert prior["compute"]["serve_saved"] and prior["customer_uploads"]
    assert prior["compute_allowance"]["active_runs"] == 0
    assert prior["inference_allowance"]["remaining_requests"] == 1000
    assert "approval_ref" not in str(prior)
    oversized = request.model_copy(update={"serving_requests": 1001})
    with pytest.raises(Conflict, match="inference budget"):
        runs.submit(oversized, "tester")
    assert not runs.list()["items"] and not cloud.objects
    run = runs.submit(request, "tester")
    used = runs.catalog()["compute_allowance"]
    assert used["held_usd"] == "4.000000" and used["active_runs"] == 1
    assert Decimal(used["available_usd"]) == Decimal(used["limit_usd"]) - 4
    assert runs.submit(request, "tester") == run
    assert runs.catalog()["compute_allowance"] == used


def test_cleanup_reserve_is_required_before_admission(aws_managed):
    runs, _, cloud, request = aws_managed
    with pytest.raises(Conflict, match="compute allowance"):
        runs.submit(request.model_copy(update={"max_training_usd": Decimal("0.26")}), "test")
    assert not runs.list()["items"] and not cloud.calls


@pytest.mark.parametrize(
    "name,kind",
    [
        ("../escape", "file"),
        ("run/../../escape", "file"),
        ("run/link", "link"),
        ("run/big", "big"),
        ("run/same", "duplicate"),
    ],
)
def test_untrusted_artifact_cannot_escape_or_expand_unbounded(tmp_path, name, kind):
    archive = tmp_path / "output.tar.gz"
    with tarfile.open(archive, "w:gz") as bundle:
        info = tarfile.TarInfo(name)
        if kind == "link":
            info.type, info.linkname = tarfile.SYMTYPE, "/etc/passwd"
            bundle.addfile(info)
        else:
            data = b"x" * (100 if kind == "big" else 1)
            info.size = len(data)
            bundle.addfile(info, io.BytesIO(data))
            if kind == "duplicate":
                bundle.addfile(info, io.BytesIO(data))
    extracted = tmp_path / "extracted"
    extracted.mkdir()
    with pytest.raises(Conflict):
        extract_artifact(archive, extracted, 20)
    assert not (tmp_path / "escape").exists()


def exported(fixture, *, weights="synthetic artifact contract fixture"):
    from faraday_compute.training_artifact import TrainingBinding, finalize

    runs, backend, cloud, _ = fixture
    previous = set(cloud.objects)
    run = staged(fixture)
    runs.controller.tick(run["id"])
    run = runs.journal.get(run["id"])
    binding = TrainingBinding.model_validate(run["result"]["training_input"]["binding"])
    root = runs.files.folder(run["id"]) / "output"
    model, adapter = root / "merged", root / "adapter"
    model.mkdir()
    adapter.mkdir()
    for name in ("config.json", "tokenizer_config.json", "tokenizer.json"):
        (model / name).write_text("synthetic artifact contract fixture")
    (model / "model.safetensors").write_text(weights)
    (adapter / "adapter_config.json").write_text("{}")
    (adapter / "adapter_model.safetensors").write_text("synthetic adapter")
    workflow = {}
    if binding.method == "grpo":
        reward = run["reward_binding"]
        workflow = {
            "feedback_origin": reward["feedback_origin"],
            "feedback_ref": reward["feedback_ref"],
            "reward_model_sha256": reward["reward_sha256"],
            "learning_kind": "synthetic_reward_rl",
        }
    elif binding.method == "sft_env":
        folder = runs.files.sources._folder("environments", run["source"]["id"])
        examples = [
            json.loads(line) for line in (folder / "train.grpo.jsonl").read_text().splitlines()
        ]
        workflow = {
            "rows": len(examples),
            "learning_kind": "workflow_supervision",
            "environment_spec_sha256": examples[0]["environment_spec_sha256"],
            "evidence_kind": examples[0]["evidence_kind"],
            "chat_template_sha256": hashlib.sha256(b"synthetic chat template").hexdigest(),
        }
    finalize(
        root,
        binding,
        {
            "method": binding.method,
            "dataset_sha256": binding.dataset_sha256,
            "base_model_sha256": binding.base_model_sha256,
            "rows": 72,
            "steps": 2,
            "training_loss": 0.5,
            "status": "completed_pending_evaluation",
            "exported": True,
            "model_path": str(model),
            "adapter_path": str(adapter),
            **({"order_balance": "v1", "order_grades": "A"} if binding.order_balance else {}),
            **workflow,
        },
    )
    job = next(
        value
        for key, value in cloud.objects.items()
        if isinstance(key, tuple) and key[0] == "training_job" and key not in previous
    )
    job["TrainingJobStatus"] = "Completed"
    job["ResourceConfig"].update(SelectedInstanceType="ml.g5.xlarge", SelectedInstanceCount=1)
    job["BillableTimeInSeconds"] = 360
    job["ModelArtifacts"] = {
        "S3ModelArtifacts": backend.storage.uri(
            f"{backend.storage.prefix(run)}/outputs/{job['TrainingJobName']}/output/model.tar.gz"
        )
    }
    return run, job


def test_serving_gzip_is_readable_by_standard_tar_and_keeps_permissions(aws_managed):
    runs, backend, _, _ = aws_managed
    run, _ = exported(aws_managed)
    folder = runs.files.folder(run["id"])
    receipt = json.loads((folder / "output/training-artifact.json").read_text())
    run["result"]["artifact"] = {"sha256": receipt["sha256"]}
    contract = backend.storage.serving_archive(run)
    with tarfile.open(contract["path"], "r:gz") as archive:
        assert "run/merged/model.safetensors" in archive.getnames()
        for entry in archive:
            assert entry.isfile() and entry.mode == 0o444
            assert entry.uid == entry.gid == 10000
            source = folder / "output" / Path(entry.name).relative_to("run")
            assert archive.extractfile(entry).read() == source.read_bytes()


def test_foreign_artifact_is_rejected_even_with_existing_verified_local_export(aws_managed):
    runs, backend, _, _ = aws_managed
    run, job = exported(aws_managed)
    job["ModelArtifacts"]["S3ModelArtifacts"] = "s3://foreign/model.tar.gz"
    with pytest.raises(Conflict, match="outside this run"):
        backend.storage.collect(run, job)


def evaluating(aws_managed, monkeypatch, pass_gate=True, *, prepared=None):
    from faraday_compute import aws_inference

    runs, backend, cloud, _ = aws_managed
    run, job = prepared or exported(aws_managed)
    previous = set(cloud.objects)
    for _ in range(5):
        runs.controller.tick(run["id"])
        if runs.get(run["id"])["phase"] == "candidate":
            break
    assert runs.get(run["id"])["phase"] == "candidate"
    runs.controller.tick(run["id"])
    endpoint_key = next(
        k
        for k in cloud.objects
        if isinstance(k, tuple) and k[0] == "endpoint" and k not in previous
    )
    cloud.objects[endpoint_key]["EndpointStatus"] = "InService"
    cloud.objects[endpoint_key]["ProductionVariants"] = [
        {"InstancePools": [{"InstanceType": "ml.g6.xlarge", "CurrentInstanceCount": 1}]}
    ]
    cloud.objects[endpoint_key]["LastModifiedTime"] = cloud.objects[endpoint_key][
        "CreationTime"
    ] + timedelta(milliseconds=217518)

    # The deployment digest is already exercised against real AWS response
    # structures in test_sagemaker_inference. This test never sends model requests.
    class Connection:
        def __init__(self, endpoint):
            assert endpoint.aws.profile is None and endpoint.api_key_env is None

        def identity(self):
            pass

        def model_access(self):
            return {"deployment_sha256": "d" * 64}

    monkeypatch.setattr(aws_inference, "AwsConnection", Connection)
    runs.controller.tick(run["id"])
    assert runs.get(run["id"])["phase"] == "evaluating"
    assert runs.get(run["id"])["progress"]["endpoint_startup_ms"] == 217518
    path, _ = runs.files.held_out(runs.journal.get(run["id"]))
    cases = {v["input"]: v["expected"] for v in map(json.loads, path.read_text().splitlines())}

    def completion(body):
        expected = cases[body["messages"][0]["content"]]
        return {
            "choices": [
                {
                    "finish_reason": "stop",
                    "message": {"role": "assistant", "content": expected if pass_gate else "wrong"},
                }
            ],
            "usage": {"prompt_tokens": 10, "completion_tokens": 3},
        }

    monkeypatch.setattr(backend, "completion", lambda _: completion)
    return run, endpoint_key


def test_workspace_sft_defaults_are_opt_in_and_preserve_explicit_options(aws_managed):
    from faraday_compute.managed_models import ManagedRunOptions
    from faraday_compute.managed_sagemaker_models import SessionDefaults

    runs, backend, cloud, request = aws_managed
    raw = runs.profile.model_dump(mode="json")
    assert "session_defaults" not in raw["compute"]["aws"]
    assert "use_training_archive" not in raw["compute"]["aws"]
    assert ManagedProfile.model_validate(raw).model_dump(mode="json") == raw
    options = ManagedRunOptions(name="inventory", dataset=request.source.id, method="sft")
    defaults = SessionDefaults(
        sft_model="large", sft_steps=210, metric="json_match", serving_requests=32, idle_seconds=300
    )
    backend.aws.session_defaults = defaults
    with pytest.raises(ValueError, match="default SFT model"):
        ManagedProfile.model_validate(runs.profile.model_dump(mode="json"))
    runs.profile.models.append(
        runs.profile.models[0].model_copy(update={"name": "large", "methods": ["sft"]})
    )
    assert runs.catalog()["session_defaults"] == defaults.model_dump()
    preview = runs.prepare(options)
    r = preview["request"]
    assert r["model"] == "large" and r["recipe"]["max_steps"] == 210
    assert r["recipe"]["lora_rank"] == 16 and r["evaluation"]["metric"] == "json_match"
    assert r["serving_requests"] == 32 and preview["idle_seconds"] == 300
    assert preview["serving_weights"] == "merged" and not preview["reserved"]
    explicit = options.model_copy(
        update={"max_steps": 64, "model": "tiny", "serving_requests": 5, "metric": "exact_match"}
    )
    r = runs.prepare(explicit)["request"]
    assert r["model"] == "tiny" and r["recipe"]["max_steps"] == 64
    assert r["serving_requests"] == 5 and r["evaluation"]["metric"] == "exact_match"
    assert not cloud.calls


def direct_output(fixture, monkeypatch):
    import shutil

    from faraday_compute.managed_sagemaker_models import SessionDefaults

    runs, backend, cloud, _ = fixture
    backend.aws.use_training_archive = True
    backend.aws.session_defaults = SessionDefaults(
        sft_model="tiny", idle_seconds=300, serving_requests=32
    )
    run, job = exported(fixture)
    folder = runs.files.folder(run["id"]) / "output"
    stream = io.BytesIO()
    with tarfile.open(fileobj=stream, mode="w:gz") as tar:
        tar.add(folder, arcname="run")
    shutil.rmtree(folder)
    folder.mkdir()
    key = job["ModelArtifacts"]["S3ModelArtifacts"].split("/", 3)[3]
    metadata = {
        "ContentLength": stream.tell(),
        "ServerSideEncryption": "aws:kms",
        "ETag": '"' + "b" * 32 + '-19"',
    }
    cloud.data[key] = metadata

    def get_object(**kwargs):
        assert kwargs == {"Key": key, "Bucket": backend.aws.bucket, "ExpectedBucketOwner": ACCOUNT}
        return {**metadata, "Body": io.BytesIO(stream.getvalue())}

    monkeypatch.setattr(cloud, "get_object", get_object)
    return run, job, key


def test_direct_output_serves_merged_weights_and_reuses_first_gpu(aws_managed, monkeypatch):
    runs, backend, cloud, _ = aws_managed
    run, job, key = direct_output(aws_managed, monkeypatch)
    identifier = run["id"]
    # Reconcile the case where import committed before the journal did.
    receipt = backend.storage.collect(run, job)
    evaluating(aws_managed, monkeypatch, prepared=(run, job))
    runs.controller.tick(identifier)
    current = runs.journal.get(identifier)
    assert current["phase"] == "serving" and current["result"]["training_archive"] == receipt
    assert not (runs.files.folder(identifier) / "serving.tar.gz").exists()
    assert not any(
        op == "put_object" and "/serving/" in kwargs["Key"] for op, kwargs in cloud.calls
    )
    model = next(v for k, v in cloud.calls if k == "create_model")
    container = model["PrimaryContainer"]
    assert container["Environment"]["FARADAY_ARTIFACT_SHA256"] == receipt["artifact_sha256"]
    assert container["ModelDataSource"]["S3DataSource"] == {
        "S3Uri": backend.storage.uri(key),
        "S3DataType": "S3Object",
        "CompressionType": "Gzip",
        "ETag": "b" * 32 + "-19",
    }
    contract = next(c for c in current["result"]["candidate_operations"] if c["kind"] == "Model")
    observed = backend.read(contract)
    source = observed["PrimaryContainer"]["ModelDataSource"]["S3DataSource"]
    source.pop("ETag")
    backend.owned(contract, observed)
    source["ETag"] = "wrong"
    with pytest.raises(Conflict, match="contract"):
        backend.owned(contract, observed)
    offer = SavedServing(runs).quote(identifier, 900, 5, prefer_warm=True)
    assert offer["action"] == "reuse" and offer["additional_compute_hold_usd"] == "0"
    assert (
        offer["serving"]["session_id"] == identifier and runs.get(identifier)["idle_seconds"] == 300
    )
    monkeypatch.setattr(time, "time", lambda: offer["serving"]["idle_expires_at"] + 1)
    runs.controller.tick(identifier)
    assert runs.get(identifier)["progress"]["reason"] == "Idle limit reached"
    assert sum(op == "create_endpoint" for op, _ in cloud.calls) == 1


@pytest.mark.parametrize("changed", [True, False])
def test_direct_restart_checks_original_archive_without_reupload(aws_managed, monkeypatch, changed):
    runs, _, cloud, _ = aws_managed
    run, job, key = direct_output(aws_managed, monkeypatch)
    _, endpoint = evaluating(aws_managed, monkeypatch, prepared=(run, job))
    parent = run["id"]
    runs.controller.tick(parent)
    runs.stop(parent, "operator")
    runs.controller.tick(parent)
    cloud.objects.pop(endpoint)
    for _ in range(5):
        runs.controller.tick(parent)
    assert runs.get(parent)["phase"] == "stopped"
    cloud.calls.clear()
    if changed:
        cloud.data[key]["ETag"] = '"' + "a" * 32 + '"'
    child = SavedServing(runs).submit(parent, review_session(runs, parent), "operator")
    for _ in range(4):
        runs.controller.tick(child["id"])
    assert not any(op in {"create_training_job", "put_object"} for op, _ in cloud.calls)
    assert sum(op == "create_endpoint" for op, _ in cloud.calls) == int(not changed)
    if not changed:
        model = next(v for k, v in cloud.calls if k == "create_model")
        assert model["PrimaryContainer"]["ModelDataSource"]["S3DataSource"]["S3Uri"].endswith(key)


@pytest.mark.parametrize("field", ["ETag", "ServerSideEncryption", "ContentLength"])
def test_direct_archive_rejects_missing_pins_and_truncation(aws_managed, monkeypatch, field):
    _, backend, cloud, _ = aws_managed
    run, job, key = direct_output(aws_managed, monkeypatch)
    if field == "ContentLength":
        cloud.data[key][field] += 1
    else:
        del cloud.data[key][field]
    with pytest.raises(Conflict):
        backend.storage.collect(run, job)


@pytest.mark.parametrize("prefix_mode", [True, "aligned"])
def test_batched_eval_is_operator_opt_in_preserves_manifests_and_enforces_width(
    aws_managed, monkeypatch, prefix_mode
):
    from faraday_compute.aws_inference import AwsCompleter

    runs, backend, cloud, _ = aws_managed
    aws = backend.aws
    assert "evaluation_batch_size" not in runs.profile.model_dump(mode="json")["compute"]["aws"]
    assert "reuse_batch_prefix" not in runs.profile.model_dump(mode="json")["compute"]["aws"]
    assert "reuse_mixed_prefixes" not in runs.profile.model_dump(mode="json")["compute"]["aws"]
    with pytest.raises(ValueError, match="Mixed prefixes require"):
        type(aws).model_validate({**aws.model_dump(), "reuse_mixed_prefixes": prefix_mode})
    for invalid in (1, "yes", "true", "all", None):
        with pytest.raises(ValueError):
            type(aws).model_validate(
                {**aws.model_dump(), "reuse_batch_prefix": True, "reuse_mixed_prefixes": invalid}
            )
    assert "serving_attention" not in runs.profile.model_dump(mode="json")["compute"]["aws"]
    aws.evaluation_batch_size = 32
    aws.reuse_batch_prefix = True
    aws.reuse_mixed_prefixes = prefix_mode
    assert runs.profile.model_dump(mode="json")["compute"]["aws"]["reuse_mixed_prefixes"] == (
        prefix_mode
    )
    aws.serving_attention = "sdpa"
    aws.serving_precision = "int8"
    runs.rates = {
        "training": dict.fromkeys(aws.instance_types, "1.408"),
        "serving": dict.fromkeys(aws.instance_types, "1.408"),
    }
    assert runs.profile.model_dump(mode="json")["compute"]["aws"]["evaluation_batch_size"] == 32
    assert runs.profile.model_dump(mode="json")["compute"]["aws"]["reuse_batch_prefix"] is True
    assert runs.profile.model_dump(mode="json")["compute"]["aws"]["serving_attention"] == "sdpa"
    original = backend.completion
    run, _ = evaluating(aws_managed, monkeypatch)
    active = runs.journal.get(run["id"])
    width = aws.evaluation_width(active)
    assert 1 < width < 32
    contract = next(item for name, item in cloud.calls if name == "create_model")
    env = contract["PrimaryContainer"]["Environment"]
    assert json.loads(env["FARADAY_SERVING_LIMITS"])["evaluation_batch_size"] == width
    assert json.loads(env["FARADAY_SERVING_LIMITS"])["reuse_batch_prefix"] is True
    assert json.loads(env["FARADAY_SERVING_LIMITS"])["reuse_mixed_prefixes"] == prefix_mode
    assert json.loads(env["FARADAY_SERVING_LIMITS"])["serving_attention"] == "sdpa"
    assert json.loads(env["FARADAY_SERVING_LIMITS"])["serving_precision"] == "int8"
    mock = backend.completion(active)
    monkeypatch.setattr(backend, "completion", original)
    sizes = []

    def batch(client, endpoint, bodies, *, explicit):
        assert explicit is True and endpoint.aws.deployment.reuse_batch_prefix
        sizes.append(len(bodies))
        return [
            {
                **mock(body),
                "worker_metrics": {
                    "runtime_load_ms": 5000,
                    "weights_load_ms": True,
                    "peak_allocated_bytes": 1024 + index,
                    "private": "discard this",
                },
            }
            for index, body in enumerate(bodies)
        ]

    def single(client, endpoint, messages):
        from faraday_compute.portability import Completion

        sizes.append(1)
        response = mock({"messages": messages})
        return Completion(
            text=response["choices"][0]["message"]["content"],
            finish_reason="stop",
            prompt_tokens=10,
            completion_tokens=3,
        )

    monkeypatch.setattr(AwsCompleter, "evaluate_batch", batch)
    monkeypatch.setattr(AwsCompleter, "__call__", single)
    runs.controller.tick(run["id"])
    saved = runs.journal.get(run["id"])
    assert saved["phase"] == "serving"
    result = saved["result"]["evaluation"]
    n = result["total"]
    assert 1 < max(sizes) <= width and sum(sizes) == n
    assert result["batch_size"] == width and result["passed"] == n
    assert result["worker_metrics"] == {
        "runtime_load_ms": 5000,
        "peak_allocated_bytes": 1024 + max(sizes) - 1,
    }
    assert result["tokens"] == {"prompt": n * 10, "completion": n * 3}
    cost = runs.get(run["id"])["inference_cost"]
    assert cost["evaluation"]["prompt_tokens"] == n * 10
    assert cost["graded"]["passed"] == result["passed"]
    assert cost["graded"]["total"] == n
    assert cost["graded"]["estimated_usd"] == cost["evaluation"]["estimated_usd"]
    assert "session" not in cost
    assert not runs.inference.requests()


@pytest.mark.parametrize("pass_gate", [True, False])
def test_training_export_eval_gate_iam_publication_and_endpoint_cleanup(
    aws_managed, monkeypatch, pass_gate
):
    runs, _, cloud, _ = aws_managed
    run, endpoint_key = evaluating(aws_managed, monkeypatch, pass_gate)
    runs.controller.tick(run["id"])
    current = runs.journal.get(run["id"])
    assert current["result"]["evaluation"]["gate_passed"] is pass_gate
    report = runs.get(run["id"])["progress"]["evaluation"]
    assert current["source"]["evidence_kind"] == "synthetic"
    assert "evaluation_cases" not in runs.get(run["id"])
    rows = runs.get(run["id"], include_cases=True)["evaluation_cases"]
    assert len(rows) == report["total"]
    assert all(r["result"] == ("correct" if pass_gate else "incorrect") for r in rows)
    assert "synthetic_batches" not in report
    assert "evaluation_cases" not in runs.public(current)
    if pass_gate:
        assert "synthetic_test_rows" not in report
    else:
        assert report["synthetic_test_rows"] == {
            "incorrect": list(range(1, report["total"] + 1)),
            "errors": [],
        }
    if pass_gate:
        assert current["phase"] == "serving"
        with runs.store.connection() as db:
            assert db.execute("SELECT COUNT(*) FROM managed_endpoints").fetchone()[0] == 1
        runs.stop(run["id"], "test")
    else:
        assert current["phase"] == "stopping"
        assert "endpoint" not in current["result"]
    runs.controller.tick(run["id"])
    assert cloud.objects[endpoint_key]["EndpointStatus"] == "Deleting"
    assert not any(n == "delete_model" for n, _ in cloud.calls)
    cloud.objects.pop(endpoint_key)
    for _ in range(5):
        runs.controller.tick(run["id"])
    assert runs.get(run["id"])["phase"] == ("stopped" if pass_gate else "evaluation_failed")
    names = [n for n, _ in cloud.calls]
    assert (
        names.index("delete_endpoint")
        < names.index("delete_endpoint_config")
        < names.index("delete_model")
    )
    assert sum(Decimal(x["held_usd"]) for x in runs.get(run["id"])["compute"]) == 4


def test_customer_evaluation_stays_aggregate_only(aws_managed, monkeypatch):
    runs, *_ = aws_managed
    run, _ = evaluating(aws_managed, monkeypatch, pass_gate=False)
    candidate = runs.journal.get(run["id"])
    # Use the same test fixture and exercise the private reporting branch only.
    candidate["source"]["evidence_kind"] = "customer"
    runs.controller.evaluate_and_publish(candidate)
    report = runs.get(run["id"])["progress"]["evaluation"]
    assert report["passed"] == 0 < report["total"]
    assert "synthetic_test_rows" not in report
    assert "evaluation_cases" not in runs.get(run["id"], include_cases=True)
    assert "synthetic_batches" not in runs.journal.get(run["id"])["result"]["evaluation"]


def test_last_request_stops_worker_only_after_settlement(aws_managed, monkeypatch):
    from faraday_compute import inference

    runs, backend, cloud, request = aws_managed
    bounded = request.model_copy(update={"serving_requests": 1})
    run, key = evaluating((runs, backend, cloud, bounded), monkeypatch)
    identifier = run["id"]
    runs.controller.tick(identifier)
    original = runs.get(identifier)
    model = original["progress"]["endpoint"]["model"]

    def invoke(target, messages):
        runs.controller.tick(identifier)
        assert runs.get(identifier)["phase"] == "serving"
        assert cloud.objects[key]["EndpointStatus"] == "InService"
        raise TimeoutError("provider outcome unknown")

    monkeypatch.setattr(inference, "AwsCompleter", lambda _: invoke)
    with pytest.raises(InferenceError) as lost:
        runs.inference.complete(
            ChatRequest(model=model, messages=[{"role": "user", "content": "x"}])
        )
    assert lost.value.status == 502
    runs.controller.tick(identifier)
    assert runs.get(identifier)["phase"] == "stopping"
    assert not runs.inference.endpoint(model)["enabled"]
    runs.controller.tick(identifier)
    assert cloud.objects[key]["EndpointStatus"] == "Deleting"
    cloud.objects.pop(key)
    for _ in range(5):
        runs.controller.tick(identifier)
    final = runs.get(identifier)
    assert final["phase"] == "stopped" and final["compute"] == original["compute"]
    assert final["progress"]["reason"] == "Serving request limit reached"
    assert len(runs.inference.requests()) == 1


def test_restart_with_active_endpoint_and_stop_during_inference(aws_managed, monkeypatch):
    from faraday_compute import inference

    runs, _, cloud, _ = aws_managed
    run, key = evaluating(aws_managed, monkeypatch)
    identifier = run["id"]
    runs.controller.tick(identifier)
    original = runs.get(identifier)
    model = original["progress"]["endpoint"]["model"]
    request = ChatRequest(model=model, messages=[{"role": "user", "content": "Synthetic task"}])
    runs.controller.close()
    # New service and client, same durable workspace and AWS resources.
    resumed = ManagedRuns(runs.settings, runs.profile)
    backend = SageMakerBackend(resumed, Session(cloud))
    controller = ManagedController(resumed, backend)
    controller.accepting = lambda: True
    invoked = []

    def invoke(target, messages):
        invoked.append(target.name)
        assert resumed.inference.endpoint(model)["pending"] == 1
        resumed.stop(identifier, "user")
        assert not resumed.inference.endpoint(model)["enabled"]
        with pytest.raises(InferenceError) as blocked:
            resumed.inference.complete(request)
        assert blocked.value.before_reservation
        controller.tick(identifier)
        assert cloud.objects[key]["EndpointStatus"] == "Deleting"
        assert ("schedule", key[1]) in cloud.objects
        raise TimeoutError("connection closed during endpoint shutdown")

    monkeypatch.setattr(inference, "AwsCompleter", lambda _: invoke)
    try:
        with pytest.raises(InferenceError) as pending:
            resumed.inference.complete(request)
        assert pending.value.status == 503 and pending.value.before_reservation
        assert not resumed.inference.requests()
        controller.tick(identifier)
        assert resumed.get(identifier) == original
        with pytest.raises(InferenceError) as lost:
            resumed.inference.complete(request)
        assert lost.value.status == 502 and invoked == [model]
        assert [r["status"] for r in resumed.inference.requests()] == ["failed"]
        assert resumed.inference.endpoint(model)["pending"] == 0
        assert resumed.inference.endpoint(model)["requests_remaining"] == (
            original["request"]["serving_requests"] - 1
        )
        cloud.objects.pop(key)
        for _ in range(5):
            controller.tick(identifier)
        final = resumed.get(identifier)
        assert final["phase"] == "stopped" and final["compute"] == original["compute"]
        assert ("schedule", key[1]) not in cloud.objects
        for op in ("create_training_job", "create_endpoint", "delete_endpoint"):
            assert sum(call == op for call, _ in cloud.calls) == 1
    finally:
        controller.close()
        resumed.inference.close()


@pytest.mark.parametrize("change", ["absent", "disabled", "replaced", "target"])
def test_guard_loss_stops_serving_and_preserves_foreign_schedule(aws_managed, monkeypatch, change):
    runs, backend, cloud, _ = aws_managed
    run, key = evaluating(aws_managed, monkeypatch)
    identifier = run["id"]
    runs.controller.tick(identifier)
    model = runs.get(identifier)["progress"]["endpoint"]["model"]
    guard = ("schedule", key[1])
    if change == "absent":
        cloud.objects.pop(guard)
    elif change == "disabled":
        cloud.objects[guard]["State"] = "DISABLED"
    elif change == "replaced":
        cloud.objects[guard]["CreationDate"] += timedelta(seconds=1)
    else:
        cloud.objects[guard]["Target"]["Input"] = "{}"
    backend.preflight()
    runs.controller.tick(identifier)
    assert runs.get(identifier)["phase"] == "stopping"
    assert not runs.inference.endpoint(model)["enabled"]
    runs.controller.tick(identifier)
    assert cloud.objects[key]["EndpointStatus"] == "Deleting"
    cloud.objects.pop(key)
    for _ in range(5):
        runs.controller.tick(identifier)
    assert runs.get(identifier)["phase"] == ("failed" if change == "absent" else "attention")
    assert not any(n == "delete_schedule" and p["Name"] == key[1] for n, p in cloud.calls)


def test_guard_check_timeout_blocks_admission_then_recovers_without_replay(
    aws_managed, monkeypatch
):
    runs, backend, cloud, _ = aws_managed
    run, _ = evaluating(aws_managed, monkeypatch)
    identifier = run["id"]
    runs.controller.tick(identifier)
    original = runs.get(identifier)
    backend._guard_checks[identifier] -= 16

    def unavailable(**kwargs):
        raise ReadTimeoutError(endpoint_url="https://aws.invalid")

    with monkeypatch.context() as temporarily:
        temporarily.setattr(cloud, "get_schedule", unavailable)
        runs.controller.tick(identifier)
        assert not backend.guard_current(identifier)
        with runs.store.connection() as db, pytest.raises(InferenceError) as blocked:
            runs.inference_guard(db, identifier)
        assert blocked.value.status == 503
    runs.controller.tick(identifier)
    assert backend.guard_current(identifier)
    assert runs.get(identifier) == original
    assert sum(n == "create_endpoint" for n, _ in cloud.calls) == 1


def test_guard_vanishes_during_training_stops_the_original_job(aws_managed):
    runs, _, cloud, _ = aws_managed
    identifier = staged(aws_managed)["id"]
    runs.controller.tick(identifier)
    guard = next(k for k in cloud.objects if isinstance(k, tuple) and k[0] == "schedule")
    cloud.objects.pop(guard)
    runs.controller.tick(identifier)
    assert runs.get(identifier)["phase"] == "stopping"
    runs.controller.tick(identifier)
    runs.controller.tick(identifier)
    assert runs.get(identifier)["phase"] == "failed"
    for op in ("create_schedule", "create_training_job", "stop_training_job"):
        assert sum(n == op for n, _ in cloud.calls) == 1


def test_guard_vanishes_during_evaluation_does_not_publish(aws_managed, monkeypatch):
    runs, backend, cloud, _ = aws_managed
    run, key = evaluating(aws_managed, monkeypatch)
    complete = backend.completion(run)

    def interrupted(body):
        cloud.objects.pop(("schedule", key[1]), None)
        return complete(body)

    monkeypatch.setattr(backend, "completion", lambda _: interrupted)
    runs.controller.tick(run["id"])
    assert runs.get(run["id"])["phase"] == "stopping"
    assert not runs.inference.endpoints()
    runs.controller.tick(run["id"])
    assert cloud.objects[key]["EndpointStatus"] == "Deleting"


def test_transient_tag_read_during_cleanup_retries_observation(aws_managed, monkeypatch):
    runs, _, cloud, _ = aws_managed
    run, key = evaluating(aws_managed, monkeypatch)
    runs.stop(run["id"], "user")

    def throttled(**kwargs):
        raise error("ThrottlingException")

    with monkeypatch.context() as temporarily:
        temporarily.setattr(cloud, "list_tags", throttled)
        runs.controller.tick(run["id"])
        assert runs.get(run["id"])["phase"] == "stopping"
        assert cloud.objects[key]["EndpointStatus"] == "InService"
    runs.controller.tick(run["id"])
    assert cloud.objects[key]["EndpointStatus"] == "Deleting"
    assert sum(n == "create_endpoint" for n, _ in cloud.calls) == 1


@pytest.mark.parametrize("state", ["gone", "deleting"])
def test_endpoint_vanishes_between_describe_and_tags(aws_managed, monkeypatch, state):
    runs, _, cloud, _ = aws_managed
    run, key = evaluating(aws_managed, monkeypatch)
    identifier = run["id"]
    runs.controller.tick(identifier)
    runs.controller.stopping(identifier, "Serving request limit reached", "stopped")
    runs.controller.tick(identifier)
    assert cloud.objects[key]["EndpointStatus"] == "Deleting"
    before = runs.get(identifier)["compute"]

    def vanished(ResourceArn):
        assert ResourceArn == cloud.objects[key]["EndpointArn"]
        if state == "gone":
            cloud.objects.pop(key)
        raise ClientError(
            {"Error": {"Code": "ValidationException", "Message": "Could not find resource"}},
            "ListTags",
        )

    tags = cloud.list_tags
    with monkeypatch.context() as patch:
        patch.setattr(
            cloud,
            "list_tags",
            lambda **kw: vanished(**kw) if ":endpoint/" in kw["ResourceArn"] else tags(**kw),
        )
        start = len(cloud.calls)
        runs.controller.tick(identifier)
        assert sum(op == "describe_endpoint" for op, _ in cloud.calls[start:]) == 2
        assert runs.get(identifier)["phase"] == "stopping"
        assert ("schedule", key[1]) in cloud.objects
        if state == "deleting":
            assert not any(op == "delete_endpoint_config" for op, _ in cloud.calls)
            cloud.objects.pop(key)
    for _ in range(5):
        runs.controller.tick(identifier)
    assert runs.get(identifier)["phase"] == "stopped"
    assert runs.get(identifier)["compute"] == before
    assert "operator_failure" not in runs.journal.get(identifier)["result"]
    assert ("schedule", key[1]) not in cloud.objects
    for action in ("create_endpoint", "delete_endpoint", "delete_endpoint_config", "delete_model"):
        assert sum(op == action for op, _ in cloud.calls) == 1


@pytest.mark.parametrize(
    ("code", "message", "reads"),
    [
        ("ValidationException", "Could not find resource", 2),
        ("ResourceNotFoundException", "missing", 2),
        ("ValidationException", "Invalid request", 1),
        ("AccessDeniedException", "not found", 1),
    ],
)
def test_tag_error_never_authorizes_removal_of_live_resources(
    aws_managed, monkeypatch, code, message, reads
):
    runs, _, cloud, _ = aws_managed
    run, key = evaluating(aws_managed, monkeypatch)
    identifier = run["id"]
    runs.controller.stopping(identifier, "Test stop", "stopped")

    def tag_error(**kwargs):
        raise ClientError({"Error": {"Code": code, "Message": message}}, "ListTags")

    monkeypatch.setattr(cloud, "list_tags", tag_error)
    start = len(cloud.calls)
    runs.controller.tick(identifier)
    after = cloud.calls[start:]
    assert sum(op == "describe_endpoint" for op, _ in after) == reads
    assert not any(op.startswith("delete_") for op, _ in after)
    assert cloud.objects[key]["EndpointStatus"] == "InService"
    assert ("schedule", key[1]) in cloud.objects
    row = runs.journal.get(identifier)
    assert row["phase"] == "attention"
    assert row["result"]["operator_failure"] == {
        "type": "ClientError",
        "aws_operation": "ListTags",
        "aws_code": code,
    }


def test_stop_in_evaluation_never_republishes_or_marks_operator_failure(aws_managed, monkeypatch):
    runs, backend, _, _ = aws_managed
    run, _ = evaluating(aws_managed, monkeypatch)
    identifier = run["id"]
    complete = backend.completion(run)
    attempts = []

    def cancel(body):
        attempts.append(True)
        runs.stop(identifier, "user")
        return complete(body)

    monkeypatch.setattr(backend, "completion", lambda _: cancel)
    runs.controller.tick(identifier)
    result = runs.journal.get(identifier)
    assert result["phase"] == "stopping" and result["result"]["final_phase"] == "stopped"
    assert "operator_failure" not in result["result"]
    assert attempts == [True] and not runs.inference.endpoints()


def test_role_plan_has_no_role_management_or_cross_tenant_storage(aws_managed):
    import json

    from faraday_compute.managed_sagemaker_policy import policies

    runs, backend, _, _ = aws_managed
    plan = policies(runs.profile)
    assert set(plan) == {"workload", "execution", "cleanup", "execution_trust", "cleanup_trust"}
    actions = {a for s in plan["workload"]["Statement"] for a in s["Action"]}
    assert not actions & {"iam:CreateRole", "iam:PutRolePolicy", "sagemaker:UpdateEndpoint"}
    assert {
        "sagemaker:CreateTrainingJob",
        "sagemaker:InvokeEndpoint",
        "scheduler:CreateSchedule",
    } <= actions
    assert len(json.dumps(plan["workload"], separators=(",", ":"))) < 6144
    for kind in ("workload", "execution"):
        for statement in plan[kind]["Statement"]:
            if "s3:GetObject" in statement["Action"]:
                assert statement["Resource"].startswith(
                    f"arn:aws:s3:::{backend.aws.bucket}/{backend.aws.prefix}/{runs.profile.tenant}/"
                )
    assert len(plan["cleanup"]["Statement"]) == 2
    assert all(
        s["Action"][0] in {"sagemaker:StopTrainingJob", "sagemaker:DeleteEndpoint"}
        for s in plan["cleanup"]["Statement"]
    )


def test_training_entrypoint_checks_hash_paths_and_rl_reward_before_runtime_import(
    tmp_path, monkeypatch
):
    from faraday_compute.sagemaker_training import load_config
    from faraday_compute.source_data import encode, sha

    path = tmp_path / "training.json"
    config = {
        "method": "grpo",
        "base_model_path": "/opt/ml/input/data/model",
        "dataset_path": "/opt/ml/input/data/data/train.jsonl",
        "output_path": "/opt/ml/model/run",
        "artifact_binding": {"recorded": True},
        "reward_model_path": "/opt/ml/input/data/reward",
    }
    path.write_bytes(encode(config))
    monkeypatch.setenv("FARADAY_TRAINING_CONFIG_SHA256", sha(path.read_bytes()))
    assert load_config(path) == config
    path.write_bytes(encode({**config, "output_path": "/tmp/unbound"}))
    with pytest.raises(ValueError, match="reviewed job"):
        load_config(path)
    monkeypatch.setenv("FARADAY_TRAINING_CONFIG_SHA256", sha(path.read_bytes()))
    with pytest.raises(ValueError, match="fixed isolated AWS channels"):
        load_config(path)
    path.write_bytes(encode({**config, "reward_model_path": "/tmp/unreviewed"}))
    monkeypatch.setenv("FARADAY_TRAINING_CONFIG_SHA256", sha(path.read_bytes()))
    with pytest.raises(ValueError, match="verified reward channel"):
        load_config(path)


@pytest.fixture
def stopped_model(aws_managed, monkeypatch):
    runs, _, cloud, _ = aws_managed
    run, key = evaluating(aws_managed, monkeypatch)
    parent = run["id"]
    runs.controller.tick(parent)
    assert runs.get(parent)["phase"] == "serving"
    runs.stop(parent, "operator")
    runs.controller.tick(parent)
    cloud.objects.pop(key)
    for _ in range(5):
        runs.controller.tick(parent)
    assert runs.get(parent)["phase"] == "stopped"
    cloud.calls.clear()
    return runs, cloud, parent


def review_session(runs, parent, seconds=900, requests=3):
    quote = SavedServing(runs).quote(parent, seconds, requests)
    return ServeSavedModel(
        id=uuid4(),
        **{
            k: quote[k]
            for k in ("serving_seconds", "serving_requests", "max_serving_usd", "quote_sha256")
        },
    )


def test_endpoint_quota_retry_keeps_its_lease_and_existing_model(stopped_model, monkeypatch):
    runs, cloud, parent = stopped_model
    key = SavedServing(runs).submit(parent, review_session(runs, parent), "operator")["id"]
    create = cloud.create_endpoint
    attempts = []

    def quota_once(**kwargs):
        attempts.append(kwargs)
        if len(attempts) == 1:
            raise quota_error()
        return create(**kwargs)

    monkeypatch.setattr(cloud, "create_endpoint", quota_once)
    for _ in range(3):
        runs.controller.tick(key)
    run = runs.get(key)
    assert run["phase"] == "candidate" and run["progress"]["provider_status"] == "quota_wait"
    op = runs.controller.job_operation(run, "candidate")
    assert op["state"] == "rejected" and op["quota"]
    monkeypatch.setattr(time, "time", lambda: op["retry_at"] + 1)
    runs.controller.tick(key)
    after = runs.get(key)
    assert len(attempts) == 2 and attempts[0] == attempts[1]
    assert sum(name == "create_model" for name, _ in cloud.calls) == 1
    assert after["compute"] == run["compute"]
    assert after["progress"]["lease_expires_at"] == run["progress"]["lease_expires_at"]
    assert after["progress"]["provider_status"] == "allocating"


@pytest.mark.parametrize(
    "reason,code,hint",
    [
        ("CapacityError: insufficient capacity", "capacity_unavailable", "available GPUs"),
        (
            "Unable to provision requested ML compute capacity due to "
            "InsufficientInstanceCapacity error.",
            "capacity_unavailable",
            "available GPUs",
        ),
        ("ResourceLimitExceeded", "quota_exceeded", "quota"),
        ("Failed to download model data", "model_download_failed", "artifact access"),
        ("Container failed the ping health check", "health_check_failed", "health check"),
        ("Unexpected failure", "startup_failed", "deployment logs"),
    ],
)
def test_endpoint_progress_and_safe_failure_survive_cleanup(stopped_model, reason, code, hint):
    runs, cloud, parent = stopped_model
    key = SavedServing(runs).submit(parent, review_session(runs, parent), "operator")["id"]
    for _ in range(3):
        runs.controller.tick(key)
    endpoint_key = next(k for k in cloud.objects if isinstance(k, tuple) and k[0] == "endpoint")
    endpoint = cloud.objects[endpoint_key]
    endpoint["ProductionVariants"] = [{"DesiredInstanceCount": 1, "CurrentInstanceCount": 0}]
    runs.controller.tick(key)
    assert runs.get(key)["progress"]["provider_status"] == "allocating"
    endpoint["ProductionVariants"][0]["InstancePools"] = [{"CurrentInstanceCount": 1}]
    runs.controller.tick(key)
    assert runs.get(key)["progress"]["provider_status"] == "loading_model"
    endpoint.update(EndpointStatus="Failed", FailureReason=reason + " secret-test")
    runs.controller.tick(key)
    failed = runs.get(key)
    assert failed["phase"] == "stopping"
    assert failed["progress"]["provider_status"] == code
    assert hint in failed["progress"]["reason"]
    with pytest.raises(Conflict, match="closing or unavailable"):
        SavedServing(runs).quote(parent, 900, 1, prefer_warm=True, l4_only=True)
    runs.controller.tick(key)
    cloud.objects.pop(endpoint_key)
    for _ in range(5):
        runs.controller.tick(key)
    final = runs.get(key)
    assert final["phase"] == "failed"
    assert final["progress"]["reason"] == failed["progress"]["reason"]
    assert "secret-test" not in json.dumps(final)


def test_serve_route_is_a_read_then_idempotent_admission(stopped_model):
    runs, cloud, parent = stopped_model
    app = FastAPI()

    @app.middleware("http")
    async def principal(request, call_next):
        request.state.principal = {}
        return await call_next(request)

    app.include_router(managed_router(runs))
    path = f"/v1/managed-runs/{parent}/serve"
    with TestClient(app) as client:
        assert client.get(path + "?serving_seconds=0").status_code == 422
        quote = client.get(path + "?serving_requests=3").json()
        body = {
            k: quote[k]
            for k in ("serving_seconds", "serving_requests", "max_serving_usd", "quote_sha256")
        }
        body["id"] = str(uuid4())
        assert client.post(path, json={**body, "model": "override"}).status_code == 422
        response = client.post(path, json=body)
        assert response.status_code == 202
        assert response.json()["serving_from"] == parent
        assert client.post(path, json=body).json() == response.json()
    assert not cloud.calls


def scheduled_session(runs, parent):
    service = SavedServing(runs)
    ready_at = int(time.time()) + 600
    quote = service.quote(parent, 900, 3, 300, True, ready_at, True)
    assert quote["action"] == "start" and quote["l4_only"]
    assert time.time() < quote["prewarm_at"] <= ready_at - 228
    body = ServeSavedModel(
        id=uuid4(),
        **{
            k: quote[k]
            for k in (
                "serving_seconds",
                "serving_requests",
                "max_serving_usd",
                "quote_sha256",
                "ready_at",
                "l4_only",
                "idle_seconds",
            )
        },
    )
    for change in ({"ready_at": ready_at + 1}, {"l4_only": False}):
        with pytest.raises(Conflict, match="Review"):
            service.submit(parent, body.model_copy(update=change), "operator")
    child = service.submit(parent, body, "operator")
    assert service.submit(parent, body, "operator") == child
    assert child["ready_at"] == ready_at and child["prewarm_at"] == quote["prewarm_at"]
    return child


def test_cli_schedules_only_within_combined_cap(stopped_model):
    runs, cloud, parent = stopped_model
    cli = runpy.run_path("examples/managed_lora.py")
    app = FastAPI()

    @app.middleware("http")
    async def principal(request, call_next):
        request.state.principal = {}
        return await call_next(request)

    app.include_router(managed_router(runs))
    args = SimpleNamespace(
        action="prewarm",
        run=parent,
        in_minutes=10,
        seconds=900,
        requests=3,
        idle_seconds=300,
        l4_only=True,
        start_within_usd="0.01",
    )
    with TestClient(app) as client:
        with pytest.raises(cli["SessionError"], match="exceeds"):
            cli["execute"](client, args)
        args.start_within_usd = "10"
        scheduled = cli["execute"](client, args)
        assert scheduled["action"] == "scheduled"
        child = runs.get(scheduled["session_id"])
        assert child["l4_only"] and child["ready_at"] == scheduled["ready_at"]
        assert not cloud.calls


def test_fast_start_cannot_idle_out_before_target(stopped_model):
    runs, _, parent = stopped_model
    at = int(time.time()) + 600
    quote = SavedServing(runs).quote(parent, 900, 3, idle=30, ready_at=at)
    assert quote["prewarm_at"] == at - 25
    assert quote["prewarm_at"] + quote["idle_seconds"] > at


@pytest.mark.parametrize("reason", ["stale", "paused"])
def test_scheduled_retry_cannot_launch_after_expiry_or_pause(stopped_model, monkeypatch, reason):
    runs, cloud, parent = stopped_model
    child = scheduled_session(runs, parent)
    key = child["id"]
    monkeypatch.setattr(time, "time", lambda: child["prewarm_at"])
    attempts = []

    def throttle(**kwargs):
        attempts.append(kwargs["EndpointName"])
        raise error("ThrottlingException")

    monkeypatch.setattr(cloud, "create_endpoint", throttle)
    for _ in range(3):
        runs.controller.tick(key)
    assert runs.controller.job_operation(child, "candidate")["state"] == "rejected"
    monkeypatch.setattr(
        time, "time", lambda: child["ready_at"] if reason == "stale" else child["prewarm_at"] + 10
    )
    if reason == "paused":
        summary = runs.inference.budgets.summary
        monkeypatch.setattr(
            runs.inference.budgets, "summary", lambda *a: {**summary(*a), "enabled": False}
        )
    for _ in range(5):
        runs.controller.tick(key)
    assert len(attempts) == 1 and runs.get(key)["phase"] == (
        "failed" if reason == "paused" else "stopped"
    )


def test_l4_lookup_does_not_require_price_table(aws_managed, monkeypatch):
    runs, _, _, _ = aws_managed
    run, _ = evaluating(aws_managed, monkeypatch)
    runs.controller.tick(run["id"])
    offer = SavedServing(runs).quote(run["id"], 900, 3, prefer_warm=True, l4_only=True)
    assert offer["action"] == "reuse" and offer["serving"]["instance"] == "ml.g6.xlarge"
    assert "hourly_usd" not in offer["serving"]


def test_automatic_l4_prewarm_and_reuse(stopped_model, monkeypatch):
    runs, cloud, parent = stopped_model
    app = FastAPI()
    app.include_router(managed_router(runs))
    url = f"/v1/managed-runs/{parent}/serve?prefer_warm=true&l4_only=true&idle_seconds=300"
    with TestClient(app) as client:
        with pytest.raises(Conflict, match="next 24 hours"):
            SavedServing(runs).quote(parent, 900, 3, 300, ready_at=1)
        target = int(time.time()) + 600
        assert client.get(url + f"&ready_at={target}").json()["ready_at"] == target
        child = scheduled_session(runs, parent)
        key = child["id"]
        runs.controller.tick(key)
        pending = client.get(url).json()
        assert pending["action"] == "wait" and pending["serving"]["session_id"] == key
        assert pending["serving"]["prewarm_at"] == child["prewarm_at"]
        assert runs.get(key)["phase"] == "queued" and not cloud.calls
        monkeypatch.setattr(time, "time", lambda: child["prewarm_at"])
        for _ in range(3):
            runs.controller.tick(key)
        config = next(b for name, b in cloud.calls if name == "create_endpoint_config")
        assert config["ProductionVariants"][0]["InstancePools"] == [
            {"InstanceType": "ml.g6.xlarge", "Priority": 1}
        ]
        endpoint = next(
            v for k, v in cloud.objects.items() if isinstance(k, tuple) and k[0] == "endpoint"
        )
        endpoint["EndpointStatus"] = "InService"
        endpoint["ProductionVariants"] = [
            {"InstancePools": [{"InstanceType": "ml.g6.xlarge", "CurrentInstanceCount": 1}]}
        ]
        monkeypatch.setattr(
            "faraday_compute.managed_store.now",
            lambda: datetime.fromtimestamp(time.time(), UTC).isoformat(),
        )
        runs.controller.tick(key)
        runs.controller.tick(key)
        for _ in range(2):
            offer = client.get(url).json()
            assert offer["action"] == "reuse" and offer["additional_compute_hold_usd"] == "0"
            assert offer["serving"]["idle_seconds"] == 300
        assert sum(op == "create_endpoint" for op, _ in cloud.calls) == 1
        assert not any(op == "create_training_job" for op, _ in cloud.calls)


@pytest.mark.parametrize("reason", ["cancel", "stale", "paused"])
def test_scheduled_start_fails_closed(stopped_model, monkeypatch, reason):
    runs, cloud, parent = stopped_model
    service = SavedServing(runs)
    with pytest.raises(Conflict, match="idle limit"):
        service.quote(parent, 900, 3, ready_at=int(time.time()) + 600)
    child = scheduled_session(runs, parent)
    key = child["id"]
    if reason == "cancel":
        runs.stop(key, "operator")
    elif reason == "stale":
        monkeypatch.setattr(time, "time", lambda: child["ready_at"])
    else:
        monkeypatch.setattr(time, "time", lambda: child["prewarm_at"])
        summary = runs.inference.budgets.summary
        monkeypatch.setattr(
            runs.inference.budgets,
            "summary",
            lambda *a: {**summary(*a), "enabled": False, "can_dispatch": False},
        )
    for _ in range(5):
        runs.controller.tick(key)
    assert runs.get(key)["phase"] == ("failed" if reason == "paused" else "stopped")
    assert not any(op.startswith("create_") for op, _ in cloud.calls)


def test_warm_lookup_wait_and_idle_shutdown(stopped_model, monkeypatch):
    runs, cloud, parent = stopped_model
    service = SavedServing(runs)
    app = FastAPI()
    app.include_router(managed_router(runs))
    url = f"/v1/managed-runs/{parent}/serve?prefer_warm=true&serving_requests=3&idle_seconds=60"
    with TestClient(app) as client:
        cold = client.get(url).json()
        assert cold["action"] == "start" and cold["idle_seconds"] == 60
        body = review_session(runs, parent)
        with pytest.raises(Conflict, match="Review"):
            service.submit(parent, body.model_copy(update={"idle_seconds": 60}), "operator")
        body = body.model_copy(update={"idle_seconds": 60, "quote_sha256": cold["quote_sha256"]})
        child = service.submit(parent, body, "operator")
        assert service.submit(parent, body, "operator") == child
        identifier = child["id"]
        join = client.get(url).json()
        assert join["action"] == "wait" and "quote_sha256" not in join
        assert join["serving"]["session_id"] == identifier
        for _ in range(3):
            runs.controller.tick(identifier)
        key = next(k for k in cloud.objects if isinstance(k, tuple) and k[0] == "endpoint")
        cloud.objects[key]["EndpointStatus"] = "InService"
        runs.controller.tick(identifier)
        runs.controller.tick(identifier)
        before = runs.get(identifier)
        offer = client.get(url).json()
        assert offer["action"] == "reuse" and "quote_sha256" not in offer
        assert offer["additional_compute_hold_usd"] == "0"
        session = offer["serving"]
        assert session["session_id"] == identifier and session["idle_seconds"] == 60
        assert session["idle_expires_at"] < session["expires_at"]
        assert runs.get(identifier) == before
        assert sum(op == "create_endpoint" for op, _ in cloud.calls) == 1
        assert not any(op == "create_training_job" for op, _ in cloud.calls)
        monkeypatch.setattr(time, "time", lambda: session["idle_expires_at"] + 1)
        assert not ModelInventory(runs).get(parent)["serving"]["available"]
        with runs.store.connection() as db, pytest.raises(InferenceError):
            runs.inference_guard(db, identifier)
        runs.controller.tick(identifier)
        assert runs.get(identifier)["phase"] == "stopping"
        assert runs.get(identifier)["progress"]["reason"] == "Idle limit reached"
        for _ in range(2):
            runs.controller.tick(identifier)
        assert cloud.objects[key]["EndpointStatus"] == "Deleting"
        cloud.objects.pop(key)
        for _ in range(5):
            runs.controller.tick(identifier)
        assert runs.get(identifier)["phase"] == "stopped"
        assert runs.get(identifier)["compute"] == before["compute"]


def test_idle_waits_for_settlement_and_resets_from_last_reply(stopped_model, monkeypatch):
    runs, cloud, parent = stopped_model
    service = SavedServing(runs)
    quote = service.quote(parent, 900, 3, 30)
    body = review_session(runs, parent).model_copy(
        update={"idle_seconds": 30, "quote_sha256": quote["quote_sha256"]}
    )
    identifier = service.submit(parent, body, "user")["id"]
    for _ in range(3):
        runs.controller.tick(identifier)
    key = next(k for k in cloud.objects if isinstance(k, tuple) and k[0] == "endpoint")
    cloud.objects[key]["EndpointStatus"] = "InService"
    runs.controller.tick(identifier)
    runs.controller.tick(identifier)
    session = ModelInventory(runs).get(parent)["serving"]
    model = session["model"]
    stamp = session["idle_expires_at"] + 1
    ref = str(uuid4())
    with runs.store.connection() as db:
        db.execute("INSERT INTO inference_requests VALUES (?, ?, 'pending', '{}')", (ref, model))
    monkeypatch.setattr(time, "time", lambda: stamp)
    runs.controller.stopping(identifier, "Idle limit reached", "stopped", if_idle=True)
    runs.controller.tick(identifier)
    assert runs.get(identifier)["phase"] == "serving"
    with runs.store.connection() as db:
        db.execute(
            "UPDATE inference_requests SET status='completed', body=? WHERE id=?",
            (json.dumps({"finished_at": datetime.fromtimestamp(stamp, UTC).isoformat()}), ref),
        )
    runs.controller.tick(identifier)
    state = ModelInventory(runs).get(parent)["serving"]
    assert state["available"] and state["idle_expires_at"] == pytest.approx(stamp + 30, abs=0.01)
    assert state["expires_at"] == session["expires_at"]
    with pytest.raises(Conflict, match="original"):
        service.quote(identifier, 900, 3, prefer_warm=True)
    runs.stop(identifier, "user")
    with pytest.raises(Conflict, match="session"):
        service.quote(parent, 900, 3, prefer_warm=True)


@pytest.mark.parametrize("idle", [9, 900])
def test_bad_idle_limits_cannot_start_compute(stopped_model, idle):
    runs, cloud, parent = stopped_model
    with pytest.raises(Conflict, match="idle"):
        SavedServing(runs).quote(parent, 900, 3, idle)
    assert not cloud.calls


def test_serving_only_session_rechecks_gate_without_a_training_job(stopped_model):
    runs, cloud, parent = stopped_model
    previous = runs.get(parent)
    service = SavedServing(runs)
    body = review_session(runs, parent)
    assert not cloud.calls
    child = service.submit(parent, body, "operator")
    assert service.submit(parent, body, "operator") == child
    assert child["serving_from"] == parent and child["request"]["max_training_usd"] == "0"
    assert [row["stage"] for row in child["compute"]] == ["serving"]
    with pytest.raises(Conflict, match="already has"):
        service.submit(parent, body.model_copy(update={"id": uuid4()}), "operator")
    with pytest.raises(Conflict, match="different choices"):
        service.submit(parent, body.model_copy(update={"serving_seconds": 100}), "operator")
    identifier = child["id"]
    for _ in range(3):
        runs.controller.tick(identifier)
    current = runs.get(identifier)
    assert current["phase"] == "candidate", current
    assert "evaluation" not in current["progress"] and "endpoint" not in current["progress"]
    assert runs.artifact(identifier) == runs.artifact(parent)
    endpoint = next(k for k in cloud.objects if isinstance(k, tuple) and k[0] == "endpoint")
    cloud.objects[endpoint]["EndpointStatus"] = "InService"
    runs.controller.tick(identifier)
    assert runs.get(identifier)["phase"] == "evaluating"
    runs.controller.tick(identifier)
    stored = runs.get(identifier)
    assert stored["phase"] == "serving" and stored["progress"]["evaluation"]["gate_passed"]
    assert stored["progress"]["endpoint"] != previous["progress"]["endpoint"]
    assert stored["progress"]["artifact"] == previous["progress"]["artifact"]
    inventory = ModelInventory(runs)
    assert [item["id"] for item in inventory.list()["items"]] == [parent]
    assert inventory.get(parent)["serving_session"] == identifier
    assert inventory.get(parent)["serving"] == inventory.get(identifier)["serving"]
    serving = inventory.get(parent)["serving"]
    assert serving["available"]
    assert serving["session_id"] == identifier and serving["session_phase"] == "serving"
    assert serving["in_flight"] == 0 and serving["requests_remaining"] == 3
    assert serving["max_concurrency"] == 1
    names = [op for op, _ in cloud.calls]
    assert names.count("create_endpoint") == 1 and names.index("create_schedule") < names.index(
        "create_endpoint"
    )
    assert "create_training_job" not in names and "put_object" not in names
    assert any(
        op == "head_object" and item.get("ChecksumMode") == "ENABLED" for op, item in cloud.calls
    )
    runs.stop(identifier, "operator")
    runs.controller.tick(identifier)
    cloud.objects.pop(endpoint)
    for _ in range(5):
        runs.controller.tick(identifier)
    assert runs.get(identifier)["phase"] == "stopped" and runs.get(parent) == previous
    assert "serving_session" not in inventory.get(parent)
    assert not inventory.get(parent)["serving"]["available"]
    assert service.submit(parent, body, "operator") == runs.get(identifier)
    assert review_session(runs, parent).id != body.id


@pytest.mark.parametrize("change", ["checksum", "absent", "unencrypted", "size"])
def test_bad_saved_archive_never_launches_compute(stopped_model, change):
    runs, cloud, parent = stopped_model
    body = review_session(runs, parent)
    key = next(k for k in cloud.data if "/serving/" in k)
    if change == "absent":
        cloud.data.pop(key)
    else:
        cloud.data[key].update(
            {
                "checksum": {"ChecksumSHA256": "other"},
                "unencrypted": {"ServerSideEncryption": None},
                "size": {"ContentLength": 1},
            }[change]
        )
    child = SavedServing(runs).submit(parent, body, "operator")
    for _ in range(4):
        runs.controller.tick(child["id"])
    assert runs.get(child["id"])["phase"] == "failed"
    assert not any(name.startswith(("create_", "put_")) for name, _ in cloud.calls)


def test_saved_model_rechecks_consent_between_quote_and_submission(stopped_model, monkeypatch):
    runs, cloud, parent = stopped_model
    body = review_session(runs, parent)

    def deny(*args, **kwargs):
        raise SourceBlocked("Consent was withdrawn")

    monkeypatch.setattr(runs.drafts.eligibility, "require", deny)
    with pytest.raises(SourceBlocked):
        SavedServing(runs).submit(parent, body, "operator")
    assert not cloud.calls
    assert not ModelInventory(runs).get(parent)["access"]["allowed"]


def test_priced_saved_session_matches_placement_and_holds(stopped_model):
    runs, cloud, parent = stopped_model
    service = SavedServing(runs)
    runs.profile.compute.per_run_overhead_usd = Decimal("0.10")
    original = service.quote(parent, 900, 3)
    assert "session_pricing" not in original
    runs.rates = {
        "region": "us-east-1",
        "reviewed_on": "2026-12-12",
        "training": {"ml.g5.xlarge": "1.4", "ml.g6.xlarge": "1.1"},
        "serving": {"ml.g5.xlarge": "1.2", "ml.g6.xlarge": "1.3"},
    }
    priced = service.quote(parent, 900, 3, prefer_warm=True)
    assert priced["max_serving_usd"] == original["max_serving_usd"] == "1.236250"
    assert priced["session_pricing"] == {
        "overhead_usd": "0.10",
        "options": [
            {"instance_type": "ml.g5.xlarge", "hourly_usd": "1.2", "full_session_usd": "1.000000"},
            {"instance_type": "ml.g6.xlarge", "hourly_usd": "1.3", "full_session_usd": "1.075000"},
        ],
    }
    options = priced["session_pricing"]["options"]
    # The hypothetical rate cannot be admitted under the original profile name.
    with pytest.raises(Conflict, match="Compute profile changed"):
        service.quote_evaluation(parent, "checkpoint", 900)
    original_name = runs.profile.name
    runs.profile.name = "repriced"
    evaluation = service.quote_evaluation(parent, "checkpoint", 900)
    runs.profile.name = original_name
    assert evaluation["session_pricing"] == priced["session_pricing"]
    assert evaluation["serving_requests"] == 0
    allowed = service.quote(parent, 900, 3, l4_only=True)
    assert allowed["session_pricing"]["options"] == options[1:]
    limited = service.quote(parent, 900, 1001, include_blocked=True)
    assert limited["action"] == "blocked" and "quote_sha256" not in limited
    assert limited["session_pricing"] == priced["session_pricing"]
    body = review_session(runs, parent)
    runs.rates["serving"]["ml.g6.xlarge"] = "1.2"
    with pytest.raises(Conflict, match="Review the current"):
        service.submit(parent, body, "operator")
    # Ties keep the profile's order.
    again = service.quote(parent, 901, 3)
    assert again["session_pricing"]["options"][0] == {
        "instance_type": "ml.g6.xlarge",
        "hourly_usd": "1.2",
        "full_session_usd": "1.000334",
    }
    # Return to the registered profile after testing a hypothetical overhead.
    runs.profile.compute.per_run_overhead_usd = Decimal("0")
    record = service.submit(parent, review_session(runs, parent), "operator")
    warm = service.quote(parent, 900, 3, prefer_warm=True)
    assert warm["action"] == "wait" and "session_pricing" not in warm
    assert warm["serving"]["session_id"] == record["id"]
    assert not cloud.calls


def test_serving_quote_pins_cost_model_and_budget(stopped_model):
    runs, cloud, parent = stopped_model
    service = SavedServing(runs)
    body = review_session(runs, parent)
    for updates in (
        {"max_serving_usd": Decimal(0)},
        {"quote_sha256": "0" * 64},
        {"serving_requests": 2},
        {"serving_seconds": 100},
    ):
        with pytest.raises(Conflict, match="Review the current"):
            service.submit(parent, body.model_copy(update=updates), "operator")
    with pytest.raises(Conflict, match="inference budget"):
        review_session(runs, parent, requests=1001)
    runs.profile.max_reserved_usd = Decimal("4")
    with pytest.raises(Conflict, match="Compute budget"):
        service.submit(parent, body, "operator")
    assert not cloud.calls


def test_paged_admission_is_limited_to_new_continuous_profiles(aws_managed):
    _, backend, _, _ = aws_managed
    aws = backend.aws
    assert "continuous_page_admission" not in aws.model_dump()
    with pytest.raises(ValueError, match="Page admission"):
        type(aws).model_validate({**aws.model_dump(), "continuous_page_admission": True})
    aws.inference_batch_size = aws.evaluation_batch_size = 32
    aws.serving_attention = "sdpa"
    aws.continuous_batching = True
    req = {"serving_requests": 48, "recipe": {"max_length": 512}, "evaluation": {"max_tokens": 32}}
    run = {"request": req}
    assert aws.inference_width(run) == 15
    aws.continuous_page_admission = True
    assert aws.inference_width(run) == 32 and aws.evaluation_width(run) == 15
    req["serving_requests"] = 7
    assert aws.inference_width(run) == 7
    req["recipe"]["max_length"] = 4096
    assert aws.inference_width(run) == 1


@pytest.mark.parametrize("paged", [False, True])
def test_continuous_worker_is_operator_selected_and_bounded(aws_managed, monkeypatch, paged):
    runs, backend, cloud, request = aws_managed
    aws = backend.aws
    assert "continuous_batching" not in aws.model_dump()
    with pytest.raises(ValueError, match="Continuous batching"):
        type(aws).model_validate({**aws.model_dump(), "continuous_batching": True})
    aws.inference_batch_size = 8
    aws.serving_attention = "sdpa"
    aws.continuous_batching = True
    aws.continuous_page_admission = paged
    bounded = request.model_copy(update={"serving_requests": 3})
    run, _ = evaluating((runs, backend, cloud, bounded), monkeypatch)
    runs.controller.tick(run["id"])
    contract = next(item for name, item in cloud.calls if name == "create_model")
    env = contract["PrimaryContainer"]["Environment"]
    limits = json.loads(env["FARADAY_SERVING_LIMITS"])
    assert limits["inference_batch_size"] == 3 and limits["continuous_batching"] is True
    assert ("continuous_page_admission" in limits) is paged
    assert limits["serving_attention"] == "sdpa"


def test_concurrent_iam_calls_keep_separate_holds_and_drain_before_auto_stop(
    aws_managed, monkeypatch
):
    import threading
    from concurrent.futures import ThreadPoolExecutor

    from faraday_compute import inference
    from faraday_compute.portability import Completion

    runs, backend, cloud, request = aws_managed
    aws = backend.aws
    assert "inference_batch_size" not in runs.profile.model_dump(mode="json")["compute"]["aws"]
    aws.inference_batch_size = 8
    bounded = request.model_copy(update={"serving_requests": 3})
    run, key = evaluating((runs, backend, cloud, bounded), monkeypatch)
    identifier = run["id"]
    runs.controller.tick(identifier)
    model = runs.get(identifier)["progress"]["endpoint"]["model"]
    settings = runs.inference.endpoint(model)["config"]["limits"]
    assert settings["max_concurrency"] == 3
    contract = next(item for name, item in cloud.calls if name == "create_model")
    env = contract["PrimaryContainer"]["Environment"]
    limits = json.loads(env["FARADAY_SERVING_LIMITS"])
    assert limits["inference_batch_size"] == 3 and "evaluation_batch_size" not in limits
    assert "reuse_batch_prefix" not in limits
    assert "reuse_mixed_prefixes" not in limits
    assert "serving_attention" not in limits
    assert (
        aws.inference_width(
            {
                "request": {
                    "serving_requests": 8,
                    "recipe": {"max_length": 8192},
                    "evaluation": {"max_tokens": 1},
                }
            }
        )
        == 1
    )
    reached = threading.Barrier(4)
    finish = threading.Event()

    def invoke(target, messages):
        reached.wait(timeout=8)
        assert finish.wait(8)
        text = messages[0]["content"]
        return Completion(text, prompt_tokens=len(text), completion_tokens=1, usage_reported=True)

    def send(prompt):
        return runs.inference.complete(
            ChatRequest(model=model, messages=[{"role": "user", "content": prompt}])
        )

    monkeypatch.setattr(inference, "AwsCompleter", lambda _: invoke)
    prompts = ["a", "bb", "ccc"]
    with ThreadPoolExecutor(3) as pool:
        calls = [pool.submit(send, msg) for msg in prompts]
        try:
            reached.wait(timeout=8)
            assert runs.inference.endpoint(model)["pending"] == 3
            assert len(runs.inference.requests()) == 3
            with pytest.raises(InferenceError) as denied:
                send("overflow")
            assert denied.value.status == 429 and denied.value.before_reservation
            runs.controller.tick(identifier)
            assert runs.get(identifier)["phase"] == "serving"
            assert cloud.objects[key]["EndpointStatus"] == "InService"
        finally:
            finish.set()
        replies = [call.result(timeout=8) for call in calls]
    assert len({r["id"] for r in replies}) == 3
    assert [r["choices"][0]["message"]["content"] for r in replies] == prompts
    assert [r["usage"]["prompt_tokens"] for r in replies] == [1, 2, 3]
    assert runs.inference.budgets.get("managed-inference")["held_usd"] == "0.030000"
    assert all(r["status"] == "completed" for r in runs.inference.requests())
    runs.controller.tick(identifier)
    assert runs.get(identifier)["phase"] == "stopping"
    assert not runs.inference.endpoint(model)["enabled"]


def finish_reward_fixture(runs, rid):
    from faraday_compute.reward_artifact import write_manifest

    for _ in range(2):
        runs.controller.tick(rid)
    parent = runs.journal.get(rid)
    assert parent["phase"] == "training"
    root = runs.files.folder(rid)
    merged = root / "output" / "merged"
    merged.mkdir()
    for name in ("config.json", "tokenizer_config.json", "tokenizer.json", "model.safetensors"):
        (merged / name).write_text("synthetic reward model")
    data = parent["source"]["sha256"]
    digest = write_manifest(merged, data, "synthetic", "synthetic-fixture")
    model = inspect_model(merged)["sha256"]
    with runs.store.connection() as db:
        db.execute("BEGIN IMMEDIATE")
        current = runs.journal.save(db, parent, phase="verifying")
        runs.journal.save(
            db,
            current,
            phase="artifact_ready",
            result={
                "cleanup_complete": True,
                "artifact": {"kind": "reward-model", "model_sha256": model},
                "training": {
                    "feedback_origin": "synthetic",
                    "feedback_ref": "synthetic-fixture",
                    "reward_model_sha256": digest,
                },
            },
        )
    return merged, model, digest


def test_reward_then_grpo_uses_only_the_same_reviewed_source(aws_managed):
    from faraday_compute.budget_sessions import budget_sessions
    from faraday_compute.managed_models import ManagedRunCreate, ManagedRunOptions

    runs, _, cloud, request = aws_managed
    preferences = dict(
        name="preferences",
        dataset=request.source.id,
        method="reward",
        feedback_origin="synthetic",
        feedback_ref="synthetic-fixture",
    )
    assert {m["method"] for m in runs.catalog()["training_options"]} == {
        "sft",
        "dpo",
        "reward",
        "grpo",
    }
    with pytest.raises(ValueError, match="feedback origin"):
        ManagedRunOptions.model_validate(preferences | {"feedback_ref": " "})
    with pytest.raises(Conflict, match="human feedback"):
        runs.prepare(ManagedRunOptions.model_validate(preferences | {"feedback_origin": "human"}))
    preview = runs.prepare(ManagedRunOptions.model_validate(preferences))
    assert preview["training_file"] == "train.dpo.jsonl"
    assert (
        Decimal(preview["inference_hold_usd"])
        == Decimal(preview["request"]["max_serving_usd"])
        == 0
    )
    assert Decimal(preview["compute_hold_usd"]) == Decimal(preview["request"]["max_training_usd"])
    assert not cloud.calls and not runs.list()["items"]
    rid = runs.submit(ManagedRunCreate.model_validate(preview["request"]), "test")["id"]
    # Compact reward runs inherit a request count but never publish an endpoint.
    assert preview["request"]["serving_requests"] > 0
    assert not budget_sessions(runs.journal, runs.profile.inference_budget).items
    policy = dict(
        name="policy", method="grpo", dataset=request.source.id, reward_model="reward-" + rid
    )
    with pytest.raises(Conflict, match="completed reward model"):
        runs.prepare(ManagedRunOptions.model_validate(policy))
    with pytest.raises(ValueError, match="verified reward model"):
        ManagedRunOptions.model_validate(policy | {"reward_model": None})
    with pytest.raises(ValueError, match="provenance"):
        ManagedRunOptions.model_validate(policy | {"feedback_origin": "human"})
    assert not runs.catalog()["reward_models"]
    merged, model, digest = finish_reward_fixture(runs, rid)
    (choice,) = runs.catalog()["reward_models"]
    assert choice["name"] == policy["reward_model"] and choice["feedback_origin"] == "synthetic"
    assert choice["models"] == ["tiny"] and choice["dataset"] == request.source.id
    check = runs.prepare(ManagedRunOptions.model_validate(policy))
    assert check["training_file"] == "train.rl.jsonl" and not cloud.calls
    cfg = ManagedRunCreate.model_validate(check["request"])
    current = runs.submit(cfg, "test")
    assert runs.submit(cfg, "test") == current
    for _ in range(3):
        runs.controller.tick(current["id"])
    job = next(body for name, body in cloud.calls if name == "create_training_job")
    reward = next(c for c in job["InputDataConfig"] if c["ChannelName"] == "reward")
    assert reward["DataSource"]["S3DataSource"]["S3Uri"].endswith("/models/" + model + "/")
    assert any(k.endswith("/reward-manifest.json") for k in cloud.data)
    assert not any("test.eval" in key for key in cloud.data)
    config = json.loads((runs.files.folder(current["id"]) / "control/training.json").read_text())
    assert config["reward_model_sha256"] == digest
    assert config["reward_model_path"] == "/opt/ml/input/data/reward"
    (merged / "config.json").write_text("changed")
    with pytest.raises(ValueError, match="mismatch"):
        runs.files.stage(runs.journal.get(current["id"]))


def test_price_first_contracts_keep_capacity_fallback_and_reserve(
    aws_managed, monkeypatch, tmp_path
):
    from faraday_compute.managed_sagemaker_contracts import instance_order
    from faraday_compute.managed_sagemaker_models import reviewed_rates

    runs, _, cloud, request = aws_managed
    original = runs.prepare(request)
    path = tmp_path / "rates.json"
    monkeypatch.setenv("FARADAY_SAGEMAKER_RATES", str(path))
    rates = {
        "region": "us-east-1",
        "reviewed_on": "2026-12-12",
        "training": {"ml.g5.xlarge": "1.1", "ml.g6.xlarge": "1.4"},
        "serving": {"ml.g5.xlarge": "1.2", "ml.g6.xlarge": "1.3"},
    }
    path.write_text(json.dumps(rates))
    runs.rates = reviewed_rates(runs.profile.compute)
    assert runs.catalog()["compute_rate"]["gpu_rates"] == rates
    priced = runs.prepare(request)
    assert "training_pricing" not in original
    assert priced["training_pricing"]["lowest_compute_usd"] == "1.633334"
    assert priced == {
        **original,
        "gpu_rates": rates,
        "workflow": priced["workflow"],
        "training_pricing": priced["training_pricing"],
    }
    before, after = original["workflow"], priced["workflow"]
    assert before["limits_usd"] == after["limits_usd"]
    assert before["profile_sha256"] == after["profile_sha256"]
    assert before["version_sha256"] != after["version_sha256"]
    assert [k for k in before["stages"] if before["stages"][k] != after["stages"][k]] == ["budget"]

    with pytest.raises(Conflict, match="workflow changed"):
        runs.submit(request, "operator", reviewed_workflow=before["version_sha256"])
    for change in (
        {"reviewed_on": "2026-12-13"},
        {"serving": {**rates["serving"], "ml.g6.xlarge": "1.2"}},
    ):
        runs.rates = {**rates, **change}
        with pytest.raises(Conflict, match="workflow changed"):
            runs.submit(request, "operator", reviewed_workflow=after["version_sha256"])
    runs.rates = dict(reversed(list(rates.items())))
    assert runs.prepare(request)["workflow"] == after
    run = staged(aws_managed)
    # Simulate a later reload before AWS reads the journal.
    runs.rates = None
    assert runs.get(run["id"])["gpu_rates"] == rates
    runs.controller.tick(run["id"])
    job = next(body for name, body in cloud.calls if name == "create_training_job")
    order = ["ml.g5.xlarge", "ml.g6.xlarge"]
    assert job["ResourceConfig"]["InstancePreferences"] == [{"InstanceType": x} for x in order]
    aws = runs.profile.compute.aws
    assert instance_order(aws, run, "serving") == order
    assert instance_order(aws, {}, "serving") == aws.instance_types
    rates["serving"]["ml.g5.xlarge"] = "1.3"
    assert instance_order(aws, {"gpu_rates": rates}, "serving") == aws.instance_types
    assert instance_order(aws, {"gpu_rates": rates}, "training") == order


@pytest.mark.parametrize(
    "change",
    [
        {"region": "us-west-2"},
        {"serving": {}},
        {"training": {"ml.g5.xlarge": "1", "other": "1"}},
        {"training": {"ml.g5.xlarge": "1", "ml.g6.xlarge": "1.516"}},
        {"serving": {"ml.g5.xlarge": "1", "ml.g6.xlarge": "0"}},
    ],
)
def test_price_table_rejected_outside_profile(aws_managed, monkeypatch, tmp_path, change):
    from faraday_compute.managed_sagemaker_models import reviewed_rates

    runs, _, cloud, _ = aws_managed
    path = tmp_path / "prices.json"
    monkeypatch.setenv("FARADAY_SAGEMAKER_RATES", str(path))
    table = {"ml.g5.xlarge": "1.408", "ml.g6.xlarge": "1.127"}
    path.write_text(
        json.dumps(
            {
                "region": "us-east-1",
                "reviewed_on": "2026-12-12",
                "training": table,
                "serving": table,
            }
            | change
        )
    )
    with pytest.raises(ValueError):
        reviewed_rates(runs.profile.compute)
    assert not cloud.calls


def test_costs_follow_selected_instances_and_do_not_release_holds(aws_managed, monkeypatch):
    runs, _, cloud, _ = aws_managed
    runs.rates = {
        "training": {"ml.g5.xlarge": "1.408", "ml.g6.xlarge": "1.127"},
        "serving": {"ml.g5.xlarge": "1.408", "ml.g6.xlarge": "1.1267"},
    }
    run, key = evaluating(aws_managed, monkeypatch, True)
    config = next(b for name, b in cloud.calls if name == "create_endpoint_config")
    assert config["ProductionVariants"][0]["InstancePools"] == [
        {"InstanceType": "ml.g6.xlarge", "Priority": 1},
        {"InstanceType": "ml.g5.xlarge", "Priority": 2},
    ]
    current = runs.get(run["id"])
    assert current["compute_estimates"]["training"] == {
        "instance": "ml.g5.xlarge",
        "seconds": 360,
        "hourly_usd": "1.408",
        "estimated_usd": "0.140800",
    }
    assert current["compute_estimates"]["serving"] == {
        "instance": "ml.g6.xlarge",
        "hourly_usd": "1.1267",
    }
    runs.controller.tick(run["id"])
    runs.stop(run["id"], "test")
    runs.controller.tick(run["id"])
    cloud.objects.pop(key)
    for _ in range(5):
        runs.controller.tick(run["id"])
    done = runs.get(run["id"])
    assert done["phase"] == "stopped"
    assert "estimated_usd" in done["compute_estimates"]["serving"]
    assert done["compute"] == current["compute"]
    assert all(c["recorded_charge_usd"] is None for c in done["compute"])


def test_pinned_inference_worker_keeps_the_reviewed_repository_and_freezes_at_admission(
    stopped_model,
    monkeypatch,
):
    from faraday_compute.managed_sagemaker_models import serving_digest

    runs, cloud, parent = stopped_model
    service = SavedServing(runs)
    original = review_session(runs, parent)
    key = "FARADAY_SAGEMAKER_SERVING_DIGEST"
    for bad in ("", "latest", "another/repo@sha256:" + "d" * 64, "sha256:" + "A" * 64):
        monkeypatch.setenv(key, bad)
        with pytest.raises(ValueError, match="digest"):
            serving_digest(runs.profile.compute)
    digest = "sha256:" + "d" * 64
    monkeypatch.setenv(key, digest)
    runs.serving_digest = serving_digest(runs.profile.compute)
    with pytest.raises(Conflict, match="Review"):
        service.submit(parent, original, "operator")
    q = service.quote(parent, 900, 4)
    assert q["original_startup_ms"] == 217518 and q["max_concurrency"] == 1
    assert q["serving_digest"] == digest and not cloud.calls
    child = service.submit(parent, review_session(runs, parent), "operator")
    assert child["serving_digest"] == digest
    runs.serving_digest = None
    for _ in range(3):
        runs.controller.tick(child["id"])
    model = next(req for name, req in cloud.calls if name == "create_model")
    repo = runs.profile.compute.aws.serving_image.split("@")[0]
    assert model["PrimaryContainer"]["Image"] == repo + "@" + digest
    assert model["EnableNetworkIsolation"]
    assert "serving_digest" not in runs.get(parent)


@pytest.mark.parametrize("race", [False, True])
def test_batch_caps_one_start_and_pins_later_prompts(race):
    import httpx

    batch = runpy.run_path("examples/managed_lora.py")["warm_batch"]
    parent = uuid4().hex
    live, starts, sent = {}, [], []
    offer = {
        "action": "start",
        "run_id": parent,
        "serving_requests": 8,
        "serving_seconds": 600,
        "max_output_tokens": 96,
        "idle_seconds": 30,
        "max_serving_usd": "1.11",
        "quote_sha256": "a" * 64,
        "inference_reserve_per_request_usd": "0.01",
    }

    def handle(req):
        if req.url.path == f"/v1/managed-runs/{parent}/serve":
            if req.method == "GET":
                assert req.url.params["prefer_warm"] == "true"
                if not live:
                    return httpx.Response(200, json=offer)
                return httpx.Response(
                    200, json={"run_id": parent, "action": "reuse", "serving": live}
                )
            body = json.loads(req.content)
            assert all(body[k] == v for k, v in offer.items() if k in body)
            assert body["quote_sha256"] and body["idle_seconds"] == 30
            starts.append(body)
            sid = uuid4().hex if race else body["id"].replace("-", "")
            live.update(
                session_id=sid,
                model="managed-" + sid,
                available=True,
                requests_remaining=8,
                request_hold_usd="0.01",
                max_concurrency=4,
            )
            if race:
                return httpx.Response(409)
            return httpx.Response(202, json={"id": sid, "serving_from": parent})
        if req.method == "GET":
            assert req.url.path == "/v1/trained-models/" + parent
            return httpx.Response(200, json={"serving": live, "access": {"allowed": True}})
        assert req.url.path == "/v1/chat/completions"
        sent.append(json.loads(req.content)["model"])
        return httpx.Response(200, json={"ok": True})

    with httpx.Client(base_url="https://test", transport=httpx.MockTransport(handle)) as client:

        def run(limit, **kwargs):
            return batch(
                client,
                parent,
                ["one"],
                1,
                96,
                600,
                start_within_usd=limit,
                requests=8,
                seconds=600,
                idle_seconds=kwargs.get("idle", 30),
            )

        for cap in ("1.189999", "NaN", "Infinity", "0"):
            with pytest.raises(ValueError):
                run(cap)
        with pytest.raises(ValueError, match="idle"):
            run("2", idle=600)
        assert not starts and not sent
        first = run("1.19")
        assert first["session_action"] == ("reuse" if race else "started")
        assert first["new_compute_hold_usd"] == ("0" if race else "1.11")
        second = run("0.01")
        assert second["session_action"] == "reuse" and second["new_compute_hold_usd"] == "0"
        assert first["session"] == second["session"] == live["session_id"]
        with pytest.raises(ValueError, match="holds"):
            run("0.009")
        assert len(starts) == 1 and sent == [live["model"]] * 2


def test_batch_reuses_reserved_session_limits_and_never_retries():
    import httpx

    batch = runpy.run_path(str(Path("examples/managed_lora.py")))["warm_batch"]
    parent = uuid4()
    live = uuid4().hex
    session = {
        "available": False,
        "model": "managed-" + live,
        "session_id": live,
        "requests_remaining": 2,
        "max_concurrency": 2,
    }
    sent = []

    def handle(request):
        if request.method == "GET":
            assert request.url.path == "/v1/trained-models/" + parent.hex
            return httpx.Response(200, json={"access": {"allowed": True}, "serving": session})
        assert request.url.path == "/v1/chat/completions"
        data = json.loads(request.content)
        assert data["model"] == session["model"]
        sent.append(request.headers["Idempotency-Key"])
        if data["messages"][0]["content"] == "second":
            raise httpx.ReadTimeout("interrupted", request=request)
        return httpx.Response(200, json={"ok": True})

    with httpx.Client(
        base_url="https://workspace.test", transport=httpx.MockTransport(handle)
    ) as c:
        with pytest.raises(ValueError, match="No ready"):
            batch(c, parent, ["one"], 4, 96)
        session["available"] = True
        with pytest.raises(ValueError, match="Too few"):
            batch(c, parent, ["a", "b", "c"], 4, 96)
        assert not sent
        result = batch(c, parent, ["first", "second"], 4, 96)
    assert result["parallel"] == 2 and result["session"] == live
    assert result["items"][0]["response"] == {"ok": True}
    assert "error" in result["items"][1]
    assert len(sent) == len(set(sent)) == 2


@pytest.mark.parametrize(
    "outcome", ["success", "replacement", "timeout", "denied", "failed", "limited"]
)
def test_batch_waits_only_for_the_existing_session(outcome):
    import httpx

    batch = runpy.run_path("examples/managed_lora.py")["warm_batch"]
    parent = uuid4()
    current = uuid4().hex
    clock = [0]
    batch.__globals__["time"] = SimpleNamespace(
        monotonic=lambda: clock[0],
        perf_counter=lambda: clock[0],
        sleep=lambda delay: clock.__setitem__(0, clock[0] + delay),
    )
    sent = []

    def handle(req):
        if req.method == "GET":
            assert req.url.path == "/v1/trained-models/" + parent.hex
            now = clock[0]
            active = uuid4().hex if now and outcome == "replacement" else current
            ready = now >= 6
            session = {
                "available": ready,
                "session_id": active,
                "session_phase": "serving" if ready else "evaluating" if now else "candidate",
                "requests_remaining": 0 if outcome == "limited" else 1,
                "max_concurrency": 4,
                "model": "managed-" + active,
            }
            if now and outcome == "failed":
                session = {"available": False}
            return httpx.Response(
                200,
                json={"access": {"allowed": not (now and outcome == "denied")}, "serving": session},
            )
        assert req.url.path == "/v1/chat/completions" and clock[0] == 6
        sent.append(json.loads(req.content)["model"])
        return httpx.Response(200, json={"ok": True})

    with httpx.Client(
        base_url="https://workspace.test", transport=httpx.MockTransport(handle)
    ) as client:
        if outcome == "success":
            result = batch(client, parent, ["one"], 4, 96, wait_seconds=10)
            assert sent == ["managed-" + current]
            assert result["lookup_ms"] == 6000
        else:
            with pytest.raises(ValueError, match="No prompts sent"):
                batch(
                    client, parent, ["one"], 4, 96, wait_seconds=2 if outcome == "timeout" else 10
                )
            assert not sent


@pytest.fixture
def packed_model(aws_managed, monkeypatch, request):
    from faraday_compute.aws_inference import AwsCompleter
    from faraday_compute.inference_packed import PromptBatch

    width = getattr(request, "param", 4)
    runs, backend, cloud, job = aws_managed
    backend.aws.evaluation_batch_size = width
    backend.aws.inference_batch_size = width
    bounded = job.model_copy(
        update={
            "serving_requests": width + 1,
            "recipe": job.recipe.model_copy(update={"max_length": 288 if width > 8 else 512}),
            "evaluation": job.evaluation.model_copy(update={"max_tokens": 32})
            if width > 8
            else job.evaluation,
        }
    )
    run, _ = evaluating((runs, backend, cloud, bounded), monkeypatch)
    mock = backend.completion(run)
    monkeypatch.setattr(
        backend,
        "completion",
        lambda _: (
            lambda body: [mock(row) for row in body] if isinstance(body, list) else mock(body)
        ),
    )
    runs.controller.tick(run["id"])
    model = runs.get(run["id"])["progress"]["endpoint"]["model"]
    batch = PromptBatch(
        model=model,
        max_tokens=8,
        items=[
            {"id": str(uuid4()), "prompt": s}
            for s in ("  prompt A  ", "prompt B", "prompt C", "prompt D")
        ],
    )
    calls = []

    def stub(self, endpoint, bodies, *, explicit):
        calls.append(bodies)
        return [
            {
                "model": model,
                "id": "chatcmpl-" + str(i),
                "choices": [
                    {
                        "finish_reason": "stop",
                        "message": {"role": "assistant", "content": body["messages"][0]["content"]},
                    }
                ],
                "usage": {"prompt_tokens": i + 2, "completion_tokens": 2, "total_tokens": i + 4},
            }
            for i, body in enumerate(bodies)
        ]

    monkeypatch.setattr(AwsCompleter, "evaluate_batch", stub)
    return runs.inference, batch, calls


def test_packed_session_commits_individual_receipts_and_rejects_overlap(packed_model, monkeypatch):
    from faraday_compute.aws_inference import AwsCompleter
    from faraday_compute.inference_packed import dispatch_batch

    service, batch, calls = packed_model
    stub = AwsCompleter.evaluate_batch

    def inspect(self, endpoint, bodies, *, explicit):
        assert explicit is True
        assert len(service.requests()) == 2
        assert all(item["status"] == "pending" for item in service.requests())
        with pytest.raises(InferenceError, match="active requests"):
            service.complete(
                ChatRequest(model=batch.model, messages=[{"role": "user", "content": "overlap"}])
            )
        with pytest.raises(InferenceError, match="active requests"):
            dispatch_batch(service, batch.model_copy(update={"items": batch.items[2:]}))
        return stub(self, endpoint, bodies, explicit=explicit)

    monkeypatch.setattr(AwsCompleter, "evaluate_batch", inspect)
    small = batch.model_copy(update={"items": batch.items[:2]})
    out = dispatch_batch(service, small)
    assert len(calls) == 1
    for i, reply in enumerate(out["items"]):
        assert reply["id"] == str(small.items[i].id)
        assert reply["choices"][0]["message"]["content"] == small.items[i].prompt
        receipt = service.request(reply["id"])
        assert receipt["status"] == "completed" and receipt["usage"]["total_tokens"] == i + 4
        assert receipt["batch_id"] == str(small.items[0].id) and receipt["batch_size"] == 2
        assert receipt["budget"] and "prompt A" not in json.dumps(receipt)
    mixed = batch.model_copy(update={"items": [batch.items[2], batch.items[0]]})
    with pytest.raises(InferenceError, match="already used"):
        dispatch_batch(service, mixed)
    assert len(service.requests()) == 2 and len(calls) == 1
    assert service.endpoint(batch.model)["requests_remaining"] == 3


@pytest.mark.parametrize("failure", ["timeout", "missing", "malformed"])
def test_packed_session_never_retries_or_returns_partial_results(
    packed_model, monkeypatch, failure
):
    from faraday_compute.aws_inference import AwsCompleter
    from faraday_compute.inference_packed import dispatch_batch

    service, batch, calls = packed_model
    original = AwsCompleter.evaluate_batch

    def broken(self, endpoint, bodies, *, explicit):
        rows = original(self, endpoint, bodies, explicit=explicit)
        if failure == "timeout":
            raise TimeoutError("hidden model input")
        if failure == "missing":
            return rows[:-1]
        rows[-1]["choices"][0]["message"]["role"] = "user"
        return rows

    monkeypatch.setattr(AwsCompleter, "evaluate_batch", broken)
    with pytest.raises(InferenceError, match="receipts") as err:
        dispatch_batch(service, batch)
    assert err.value.status == 502 and len(calls) == 1
    assert len(service.requests()) == 4
    assert all(row["status"] == "failed" and row["budget"] for row in service.requests())
    assert "hidden model input" not in json.dumps(service.requests())
    with pytest.raises(InferenceError, match="already used"):
        dispatch_batch(service, batch)
    assert len(calls) == 1


def test_packed_receipt_failure_cannot_publish_half_a_batch(packed_model, monkeypatch):
    from faraday_compute.inference_packed import dispatch_batch

    service, batch, calls = packed_model
    settle = service._settle

    def fail_second(identifier, **detail):
        if identifier == str(batch.items[1].id):
            raise Conflict("Cannot settle")
        settle(identifier, **detail)

    monkeypatch.setattr(service, "_settle", fail_second)
    with pytest.raises(Conflict, match="Cannot settle"):
        dispatch_batch(service, batch)
    assert len(calls) == 1 and len(service.requests()) == 4
    assert all(r["status"] == "pending" for r in service.requests())


def test_packed_session_needs_monthly_room_for_the_entire_batch(packed_model):
    from decimal import Decimal

    from faraday_compute import workspace_budget as monthly
    from faraday_compute.inference_packed import dispatch_batch

    service, batch, calls = packed_model
    # Leave space for all but one item above existing compute and inference holds.
    current = monthly.read(service.store)
    config = service.endpoint(batch.model)["budget"]["config"]
    per_item = Decimal(config["reserve_per_request_usd"])
    spent = Decimal(current["recorded_usd"]) + Decimal(current["held_usd"])
    policy = monthly.Change(
        limit_usd=spent + per_item * (len(batch.items) - 1),
        storage_reserve_usd=Decimal("0"),
        reset_day=1,
        expected_revision=0,
        projects=[],
    )
    monthly.save(service.store, policy, "admin")
    before = service.endpoint(batch.model)
    with pytest.raises(InferenceError, match="Monthly workspace") as error:
        dispatch_batch(service, batch)
    assert error.value.status == 429
    assert service.endpoint(batch.model) == before and not service.requests() and not calls


def test_packed_session_reservation_failure_rolls_back_every_item(packed_model, monkeypatch):
    from faraday_compute.inference_packed import dispatch_batch

    service, batch, calls = packed_model
    event = service.budgets.event

    def deny(db, name, action, detail, rid):
        if rid == str(batch.items[-1].id):
            raise InferenceError(429, "no remaining budget")
        return event(db, name, action, detail, rid)

    monkeypatch.setattr(service.budgets, "event", deny)
    before = service.endpoint(batch.model)
    with pytest.raises(InferenceError, match="remaining budget"):
        dispatch_batch(service, batch)
    assert service.endpoint(batch.model) == before and not service.requests() and not calls
    with pytest.raises(ValueError, match="distinct"):
        type(batch)(model=batch.model, max_tokens=8, items=batch.items * 2)


@pytest.mark.parametrize("history", [False, True])
def test_packed_api_uses_only_direct_model_and_item_ids(packed_model, history):
    import threading

    from faraday_compute.inference_api import inference_router

    service, batch, calls = packed_model
    app = FastAPI()

    @app.middleware("http")
    async def operator(request, call_next):
        request.state.principal = {"method": "operator"}
        return await call_next(request)

    app.include_router(inference_router(service, threading.Event()))
    with TestClient(app) as client:
        data = batch.model_dump(mode="json")
        if history:
            item = data["items"][1]
            messages = [
                {"role": "user", "content": item["prompt"]},
                {"role": "assistant", "content": "Look up the order."},
                {"role": "user", "content": "Recorded result for this order."},
            ]
            item["messages"] = messages
            # Reject ambiguous input, a dangling assistant turn and a misplaced system message.
            assert client.post("/v1/inference/batches", json=data).status_code == 422
            del item["prompt"]
            for invalid in (messages[:-1], [*messages, {"role": "system", "content": "later"}]):
                item["messages"] = invalid
                assert client.post("/v1/inference/batches", json=data).status_code == 422
            item["messages"] = messages
        for header in ("X-Faraday-Provider-Key", "Idempotency-Key", "X-Faraday-Alias-Digest"):
            assert (
                client.post("/v1/inference/batches", json=data, headers={header: "bad"}).status_code
                == 422
            )
        assert not calls and not service.requests()
        reply = client.post("/v1/inference/batches", json=data)
        assert reply.status_code == 200 and len(calls) == 1
        assert [v["id"] for v in reply.json()["items"]] == [str(v.id) for v in batch.items]
        if history:
            assert calls[0][1]["messages"] == messages


@pytest.mark.parametrize("failure", [False, True])
@pytest.mark.parametrize("grouped", [False, True])
def test_cli_packs_only_advertised_capacity_and_stops_after_uncertain_result(failure, grouped):
    import httpx

    batch = runpy.run_path("examples/managed_lora.py")["warm_batch"]
    sid = uuid4().hex
    name = "managed-" + sid
    calls = []

    def respond(request):
        if request.method == "GET":
            return httpx.Response(
                200,
                json={
                    "access": {"allowed": True},
                    "serving": {
                        "model": name,
                        "available": True,
                        "session_id": sid,
                        "requests_remaining": 10,
                        "max_concurrency": 4,
                        "max_batch_size": 3,
                        "budget_requests_remaining": 7,
                    },
                },
            )
        body = json.loads(request.content)
        calls.append(body)
        if "items" not in body:
            assert request.url.path == "/v1/chat/completions"
            return httpx.Response(
                200, json={"model": name, "id": request.headers["Idempotency-Key"]}
            )
        assert len(body["items"]) == 3 and request.url.path == "/v1/inference/batches"
        replies = [{"id": item["id"], "model": name} for item in body["items"]]
        if failure:
            replies.reverse()
        return httpx.Response(200, json={"items": replies, "model": name})

    with httpx.Client(
        base_url="https://workspace.test", transport=httpx.MockTransport(respond)
    ) as cli:
        with pytest.raises(ValueError, match="Too few"):
            batch(cli, uuid4(), ["x"] * 8, 4, 96)
        with pytest.raises(ValueError, match="packed"):
            batch(cli, uuid4(), ["one", "two"], 4, 96, separate=True, group_by_length=True)
        prompts = ["z" * 80, "x", "c" * 50, "y", "e" * 50, "x", "g" * 80]
        result = batch(cli, uuid4(), prompts, 4, 96, group_by_length=grouped)
    assert result["mode"] == "packed" and result["parallel"] == 3
    assert len(calls) == (1 if failure else 3) and result["unsent"] == (4 if failure else 0)
    assert all(("error" in item) == failure for item in result["items"])
    assert len({item["id"] for item in result["items"]}) == (3 if failure else 7)
    assert [item["prompt"] for item in calls[0]["items"]] == (
        ["x", "y", "x"] if grouped else prompts[:3]
    )
    if grouped:
        assert result["unsent_prompts"] == ([1, 3, 5, 7] if failure else [])
        numbers = [item["prompt_number"] for item in result["items"]]
        assert numbers == ([2, 4, 6] if failure else list(range(1, 8)))
        ids = [item["id"] for item in calls[0]["items"]]
        assert [r["id"] for r in result["items"] if r["prompt_number"] in {2, 4, 6}] == ids
        if not failure:
            assert calls[-1]["messages"][0]["content"] == prompts[-1]
            assert result["items"][0]["id"] == calls[1]["items"][2]["id"]
    else:
        assert "unsent_prompts" not in result
        assert all("prompt_number" not in item for item in result["items"])


@pytest.mark.parametrize("method", ["grpo_env", "sft_env"])
def test_harbor_prepare_and_stage_are_bound_to_the_approved_split(aws_managed, method, monkeypatch):
    from dataclasses import replace

    from faraday_compute import harbor_bridge
    from faraday_compute.environment_demo import example
    from faraday_compute.environment_service import EnvironmentService
    from faraday_compute.managed_models import ManagedRunCreate, ManagedRunOptions
    from faraday_compute.sagemaker_training import load_config

    runs, _, cloud, _ = aws_managed
    runs.settings = replace(runs.settings, workflow_engine="harbor")
    source = EnvironmentService(runs.settings, runs.inference)
    spec, content = example(runs.settings.tenant)
    spec = spec.model_copy(
        update={"policy": spec.policy.model_copy(update={"project": runs.profile.project})}
    )
    manifest = source.create(spec, content)
    options = ManagedRunOptions(
        name="workflow",
        dataset=manifest["id"],
        method=method,
        model="tiny",
        batch_size=4,
        gradient_accumulation_steps=1,
        max_steps=32,
    )
    runs.profile.models[0].methods.append(method)
    with pytest.raises(Conflict, match="not qualified"):
        runs.prepare(options)
    monkeypatch.setattr(harbor_bridge, "runtime_available", lambda: True)
    aws = runs.profile.compute.aws
    aws.harbor_workflows = True
    aws.enable_thinking = False
    aws.synthetic_only = True
    quote = runs.prepare(options)
    assert not quote["reserved"] and quote["training_file"] == "train.grpo.jsonl"
    assert quote["request"]["source"] == {"kind": "environments", "id": manifest["id"]}
    assert quote["request"]["evaluation"]["max_tokens"] == 48
    assert quote["request"]["recipe"]["num_generations"] == 4
    record = runs.submit(ManagedRunCreate.model_validate(quote["request"]), "tester")
    run = runs.journal.get(record["id"])
    staged = runs.files.stage(run)
    monkeypatch.setenv("FARADAY_TRAINING_CONFIG_SHA256", staged["config_sha256"])
    config = load_config(runs.files.folder(run["id"]) / "control/training.json")
    assert config["workflow_protocol"] == "harbor-json-v1" and config["enable_thinking"] is False
    assert config["dataset_sha256"] == manifest["files"]["train.grpo.jsonl"]
    assert runs.files.held_out(run)[1] == manifest["files"]["test.tasks.jsonl"]
    assert not cloud.calls


def test_short_answer_preview_preserves_idle_limit_and_has_full_gate(aws_managed):
    from faraday_compute.managed_models import ManagedRunOptions
    from faraday_compute.managed_sagemaker_models import SessionDefaults

    runs, backend, _, request = aws_managed
    backend.aws.enable_thinking = False
    backend.aws.evaluation_batch_size = 10
    backend.aws.session_defaults = SessionDefaults(
        sft_model="tiny", sft_steps=210, metric="json_match", serving_requests=32, idle_seconds=300
    )
    options = dict(name="review", dataset=request.source.id, method="sft", short_answers=True)
    assert runs.catalog()["short_answers"]
    preview = runs.prepare(ManagedRunOptions(**options))
    r = preview["request"]
    assert not preview["reserved"] and preview["idle_seconds"] == 300
    assert r["recipe"]["max_length"] == 512 and r["recipe"]["max_steps"] == 64
    assert r["evaluation"]["metric"] == "exact_match"
    assert r["evaluation"]["min_score"] == 1 and r["evaluation"]["max_tokens"] == 32
    assert r["serving_requests"] == 16 and backend.aws.evaluation_width({"request": r}) == 10
    with pytest.raises(ValueError, match="Short answers"):
        ManagedRunOptions(**options, metric="contains")
    with pytest.raises(ValueError, match="Short answers"):
        ManagedRunOptions(**{**options, "method": "dpo"})
    backend.aws.enable_thinking = True
    assert not runs.catalog()["short_answers"]
    with pytest.raises(Conflict, match="thinking disabled"):
        runs.prepare(ManagedRunOptions(**options))


@pytest.mark.parametrize("size_delta", [-1, 0, 1])
def test_training_archive_is_streamed_once_and_verified_before_publication(
    aws_managed, monkeypatch, size_delta
):
    import hashlib

    runs, backend, cloud, _ = aws_managed
    run, job, key = direct_output(aws_managed, monkeypatch)
    folder = runs.files.folder(run["id"])
    response = cloud.get_object(Key=key, Bucket=backend.aws.bucket, ExpectedBucketOwner=ACCOUNT)
    data = response["Body"].getvalue()

    class NetworkBody(io.BytesIO):
        def read(self, size=-1):
            assert 0 < size <= 1024 * 1024
            assert not list(folder.glob(".aws-import-*/model.tar.gz"))
            return super().read(size)

        def seek(self, *args):
            raise AssertionError("Cannot rewind S3 response")

    body = NetworkBody(data)
    response.update(Body=body, ContentLength=len(data) + size_delta)
    monkeypatch.setattr(cloud, "get_object", lambda **kwargs: response)
    if size_delta:
        with pytest.raises(Conflict, match="declared size|truncated"):
            backend.storage.collect(run, job)
        assert not (folder / "output" / "training-artifact.json").exists()
    else:
        assert backend.storage.collect(run, job)["sha256"] == hashlib.sha256(data).hexdigest()
    assert body.closed and not list(folder.glob(".aws-import-*"))


def test_archive_read_ahead_cannot_hide_trailing_content(tmp_path):
    import gzip
    import tarfile

    from faraday_compute.managed_sagemaker_storage import extract_artifact

    stream = io.BytesIO()
    with tarfile.open(fileobj=stream, mode="w") as archive:
        archive.addfile(tarfile.TarInfo("run/training-artifact.json"))
    data = gzip.compress(stream.getvalue() + b"unexpected")
    with pytest.raises(Conflict, match="Unexpected data"):
        extract_artifact(io.BytesIO(data), tmp_path, 1024)


@pytest.mark.parametrize("passes", [True, False])
def test_stop_after_evaluation_never_exposes_endpoint(aws_managed, monkeypatch, passes):
    from faraday_compute.managed_models import ManagedRunOptions

    runs, backend, cloud, request = aws_managed
    options = ManagedRunOptions(
        name="save-only",
        dataset=request.source.id,
        method="sft",
        serving_requests=0,
    )
    quote = runs.prepare(options)
    assert quote["save_after_evaluation"] and quote["request"]["serving_requests"] == 0
    assert quote["inference_hold_usd"] == "0.000000" and not quote["reserved"]
    assert Decimal(quote["compute_hold_usd"]) > 0 and "idle_seconds" not in quote
    before = runs.catalog()["inference_allowance"]
    saved = request.model_copy(update={"serving_requests": 0})
    run, key = evaluating((runs, backend, cloud, saved), monkeypatch, pass_gate=passes)
    ident = run["id"]
    runs.controller.tick(ident)
    current = runs.get(ident)
    assert current["phase"] == "stopping"
    assert current["progress"]["evaluation"]["gate_passed"] is passes
    assert "endpoint" not in current["progress"]
    assert "idle_seconds" not in current
    with runs.store.connection() as db:
        assert db.execute("SELECT count(*) FROM inference_endpoints").fetchone()[0] == 0
    for _ in range(2):
        runs.controller.tick(ident)
    assert cloud.objects[key]["EndpointStatus"] == "Deleting"
    cloud.objects.pop(key)
    for _ in range(5):
        runs.controller.tick(ident)
    assert runs.get(ident)["phase"] == ("stopped" if passes else "evaluation_failed")
    assert runs.catalog()["inference_allowance"] == before
    if passes:
        fresh = SavedServing(runs).quote(ident, 900, 4, prefer_warm=True)
        assert fresh["action"] == "start" and fresh["idle_seconds"] == 300
        resumed = SavedServing(runs).submit(ident, review_session(runs, ident), "operator")
        assert resumed["request"]["serving_requests"] == 3
        assert resumed["idle_seconds"] == 300
    else:
        with pytest.raises(Conflict, match="passing evaluation"):
            SavedServing(runs).quote(ident, 900, 3)


def test_restart_uses_guaranteed_idle_limit_even_when_client_omits_it(stopped_model, monkeypatch):
    runs, cloud, parent = stopped_model
    service = SavedServing(runs)
    assert runs.get(parent)["idle_seconds"] == 300
    assert runs.catalog()["idle_limit_seconds"] == 300
    assert service.quote(parent, 900, 3, idle=0)["idle_seconds"] == 300
    with pytest.raises(Conflict, match="at most 300"):
        service.quote(parent, 900, 3, idle=301)
    body = review_session(runs, parent)
    identifier = service.submit(parent, body, "operator")["id"]
    assert runs.journal.get(identifier)["serving_from"]["idle_seconds"] == 300
    assert service.submit(parent, body, "operator")["id"] == identifier
    for _ in range(3):
        runs.controller.tick(identifier)
    key = next(k for k in cloud.objects if isinstance(k, tuple) and k[0] == "endpoint")
    cloud.objects[key]["EndpointStatus"] = "InService"
    runs.controller.tick(identifier)
    runs.controller.tick(identifier)
    session = ModelInventory(runs).get(parent)["serving"]
    assert session["available"]
    stamp = session["idle_expires_at"]
    monkeypatch.setattr(time, "time", lambda: stamp - 1)
    runs.controller.tick(identifier)
    assert runs.get(identifier)["phase"] == "serving"
    monkeypatch.setattr(time, "time", lambda: stamp)
    for _ in range(3):
        runs.controller.tick(identifier)
    assert runs.get(identifier)["phase"] == "stopping"
    assert cloud.objects[key]["EndpointStatus"] == "Deleting"


@pytest.mark.parametrize(("aws_managed", "packed_model"), [(24, 24), (8, 24)], indirect=True)
def test_explicit_short_file_respects_shared_budget(aws_managed, packed_model):
    from faraday_compute.inference_packed import PromptBatch, dispatch_batch
    from faraday_compute.trained_serving import ServingLimits

    runs, _, cloud, _ = aws_managed
    service, template, calls = packed_model
    endpoint = service.endpoint(template.model)
    assert endpoint["config"]["limits"]["max_concurrency"] == 24
    contract = next(item for name, item in cloud.calls if name == "create_model")
    env = contract["PrimaryContainer"]["Environment"]
    limits = ServingLimits.model_validate_json(env["FARADAY_SERVING_LIMITS"])
    assert limits.inference_batch_size == limits.evaluation_batch_size == 24
    items = [{"id": uuid4(), "prompt": f"Record {i}"} for i in range(24)]
    batch = PromptBatch(model=template.model, max_tokens=28, items=items)
    if endpoint["budget"]["config"]["max_concurrency"] == 8:
        with pytest.raises(InferenceError) as error:
            dispatch_batch(service, batch)
        assert error.value.code == "budget_busy"
        assert not calls and not service.requests()
        assert service.endpoint(template.model)["budget"]["pending"] == 0
        return
    result = dispatch_batch(service, batch)
    assert len(calls) == 1 and len(calls[0]) == 24
    assert [row["id"] for row in result["items"]] == [str(i["id"]) for i in items]
    receipts = service.requests()
    assert len(receipts) == 24
    assert all(t["batch_size"] == 24 and t["status"] == "completed" for t in receipts)
    assert runs.inference.endpoint(template.model)["budget"]["pending"] == 0


@pytest.mark.parametrize("packed_model", [32], indirect=True)
def test_quantity_selection_uses_managed_batch_and_single_routes(packed_model, monkeypatch):
    import threading

    from faraday_compute.aws_inference import AwsCompleter
    from faraday_compute.inference_api import inference_router
    from faraday_compute.quantity_batch import ReviewedSelection, select_quantities
    from faraday_compute.quantity_references import QuantityRow

    service, batch, calls = packed_model
    app = FastAPI()

    @app.middleware("http")
    async def operator(request, call_next):
        request.state.principal = {"method": "operator"}
        return await call_next(request)

    app.include_router(inference_router(service, threading.Event()))
    stub = AwsCompleter.evaluate_batch

    def respond(self, target, bodies, *, explicit):
        assert explicit
        replies = stub(self, target, bodies, explicit=explicit)
        for reply, body in zip(replies, bodies, strict=True):
            text = body["messages"][-1]["content"]
            reply["choices"][0]["message"]["content"] = (
                "[2,1]" if text.startswith("[shipped]") else "[1,2]"
            )
        return replies

    def single(self, target, messages, **kwargs):
        response = respond(self, target, [{"messages": messages}], explicit=True)
        return self.parse_reply(target, messages, response[0])

    monkeypatch.setattr(AwsCompleter, "evaluate_batch", respond)
    monkeypatch.setattr(AwsCompleter, "__call__", single)
    rows = [
        QuantityRow((("ordered", 9001), ("shipped", 9002))),
        QuantityRow((("shipped", 9003), ("ordered", 9004))),
        QuantityRow((("ordered", 9005), ("shipped", 9006), ("returned", 9007))),
        QuantityRow((("ordered", 9008), ("shipped", 9009))),
    ]
    plan = ReviewedSelection(("ordered", "shipped"), rows[0], (1, 2))
    with TestClient(app) as client:
        values = select_quantities(client, batch.model, plan, rows, width=2)
    assert [v.values for v in values] == [(9001, 9002), (9004, 9003), (9005, 9006), (9008, 9009)]
    assert [len(c) for c in calls] == [2, 1]
    assert not any(
        str(n) in str(b["messages"]) for c in calls for b in c for n in range(9001, 9010)
    )
    assert {v.request_id for v in values} == {r["id"] for r in service.requests()}
    assert len(service.requests()) == 3


def test_instance_selection_is_scoped_and_keeps_existing_holds(aws_managed):
    from faraday_compute.managed_models import ManagedRunOptions

    runs, _, cloud, request = aws_managed
    assert runs.catalog()["compute_rate"]["instance_types"] == ["ml.g6.xlarge", "ml.g5.xlarge"]
    assert "instance_type" not in request.model_dump(mode="json")
    options = ManagedRunOptions(name="orders", dataset=request.source.id, method="auto")
    auto = runs.prepare(options)
    assert "instance_type" not in auto["request"]
    selected = runs.prepare(options.model_copy(update={"instance_type": "ml.g5.xlarge"}))
    assert selected["request"]["instance_type"] == "ml.g5.xlarge"
    for field in ("compute_hold_usd", "inference_hold_usd"):
        assert selected[field] == auto[field]
    other = request.model_copy(update={"instance_type": "ml.g6.2xlarge"})
    with pytest.raises(Conflict, match="approved GPU"):
        runs.prepare(other)
    with pytest.raises(Conflict, match="approved GPU"):
        runs.submit(other, "test")
    assert not runs.list()["items"] and not cloud.calls


def test_larger_instances_require_opt_in_and_follow_both_aws_pool_limits(aws_managed):
    from faraday_compute.managed_sagemaker_contracts import instance_order
    from faraday_compute.managed_sagemaker_models import SageMakerCompute

    runs, backend, cloud, request = aws_managed
    for sku in ("ml.g5.4xlarge", "ml.g6.4xlarge"):
        with pytest.raises(Conflict, match="approved GPU"):
            runs.prepare(request.model_copy(update={"instance_type": sku}))
    assert not cloud.calls
    cfg = backend.aws.model_dump(mode="json")
    choices = ["ml.g6.xlarge", "ml.g5.xlarge", "ml.g6.2xlarge", "ml.g6.4xlarge", "ml.g5.4xlarge"]
    with pytest.raises(ValueError):
        SageMakerCompute.model_validate({**cfg, "instance_types": choices + ["ml.g5.2xlarge"]})
    aws = SageMakerCompute.model_validate({**cfg, "instance_types": choices})
    for stage in ("training", "serving"):
        assert instance_order(aws, {}, stage) == choices
        for sku in choices[-2:]:
            assert instance_order(aws, {"request": {"instance_type": sku}}, stage) == [sku]
    assert instance_order(aws, {"serving_from": {"l4_only": True}}, "serving") == [
        "ml.g6.xlarge",
        "ml.g6.2xlarge",
        "ml.g6.4xlarge",
    ]


def test_pin_is_bound_to_the_run_and_both_aws_stages(aws_managed, monkeypatch):
    from faraday_compute import aws_inference

    runs, backend, cloud, original = aws_managed
    request = original.model_copy(update={"instance_type": "ml.g5.xlarge"})
    run, job = exported((runs, backend, cloud, request))
    assert job["ResourceConfig"]["InstancePreferences"] == [{"InstanceType": "ml.g5.xlarge"}]
    assert runs.submit(request, "test")["id"] == run["id"]
    with pytest.raises(Conflict, match="different choices"):
        runs.submit(original, "test")
    for _ in range(6):
        runs.controller.tick(run["id"])
        if any(name == "create_endpoint" for name, _ in cloud.calls):
            break
    config = next(payload for name, payload in cloud.calls if name == "create_endpoint_config")
    assert config["ProductionVariants"][0]["InstancePools"] == [
        {"InstanceType": "ml.g5.xlarge", "Priority": 1}
    ]
    key = next(k for k in cloud.objects if isinstance(k, tuple) and k[0] == "endpoint")
    endpoint = cloud.objects[key]
    endpoint["EndpointStatus"] = "InService"
    endpoint["ProductionVariants"] = [
        {"InstancePools": [{"InstanceType": "ml.g6.xlarge", "CurrentInstanceCount": 1}]}
    ]
    with pytest.raises(Conflict, match="selected GPU"):
        backend.candidate_ready(runs.journal.get(run["id"]))
    endpoint["ProductionVariants"][0]["InstancePools"][0]["InstanceType"] = "ml.g5.xlarge"
    monkeypatch.setattr(
        aws_inference,
        "AwsConnection",
        lambda _: SimpleNamespace(
            identity=lambda: None, model_access=lambda: {"deployment_sha256": "d" * 64}
        ),
    )
    assert backend.candidate_ready(runs.journal.get(run["id"]))
    variant = endpoint["ProductionVariants"][0]
    variant["CapacityReservationConfig"] = {
        "CapacityReservationPreference": "capacity-reservations-only"
    }
    with pytest.raises(Conflict, match="on-demand"):
        backend.candidate_ready(runs.journal.get(run["id"]))
    del variant["CapacityReservationConfig"]

    # A confirmed mismatch must clean up the owned endpoint, including its run slot.
    endpoint["ProductionVariants"][0]["InstancePools"][0]["CurrentInstanceCount"] = 2
    runs.controller.tick(run["id"])
    stopping = runs.journal.get(run["id"])
    assert stopping["phase"] == "stopping"
    assert "selected GPU" in stopping["result"]["reason"]
    runs.controller.tick(run["id"])
    assert endpoint["EndpointStatus"] == "Deleting"
    del cloud.objects[key]
    for _ in range(6):
        runs.controller.tick(run["id"])
    failed = runs.journal.get(run["id"])
    assert failed["phase"] == "failed" and failed["result"]["cleanup_complete"]


@pytest.mark.parametrize(
    "field,value", [("TrainingPlanArn", "unapproved"), ("KeepAlivePeriodInSeconds", 600)]
)
def test_unapproved_capacity_cannot_publish_training_artifacts(aws_managed, field, value):
    runs, _, cloud, _ = aws_managed
    run, job = exported(aws_managed)
    job["ResourceConfig"][field] = value
    if field == "KeepAlivePeriodInSeconds":
        job["WarmPoolStatus"] = {"Status": "Available"}
    runs.controller.tick(run["id"])
    assert "artifact" not in runs.journal.get(run["id"])["result"]
    assert runs.get(run["id"])["phase"] == "stopping"
    if field == "KeepAlivePeriodInSeconds":
        for _ in range(2):
            runs.controller.tick(run["id"])
            assert runs.get(run["id"])["phase"] == "stopping"
        assert [
            args["TrainingJobName"]
            for action, args in cloud.calls
            if action == "update_training_job"
        ] == [job["TrainingJobName"]]
        assert job["ResourceConfig"][field] == 0
        job["WarmPoolStatus"] = {"Status": "Terminated"}
    for _ in range(4):
        runs.controller.tick(run["id"])
    failed = runs.journal.get(run["id"])
    assert failed["phase"] == "failed" and failed["result"]["cleanup_complete"]
    assert not any(name == "create_endpoint" for name, _ in cloud.calls)


@pytest.mark.parametrize("status", [None, "InUse", "Reused", "Unknown"])
def test_uncertain_or_transferred_warm_pool_is_never_released(aws_managed, status):
    runs, _, cloud, _ = aws_managed
    run, job = exported(aws_managed)
    job["ResourceConfig"]["KeepAlivePeriodInSeconds"] = 60
    if status:
        job["WarmPoolStatus"] = {"Status": status}
    if status == "Reused":
        job["WarmPoolStatus"]["ReusedByJob"] = "other-job"
    for _ in range(3):
        runs.controller.tick(run["id"])
    assert runs.get(run["id"])["phase"] == "stopping"
    assert not any(action == "update_training_job" for action, _ in cloud.calls)


def test_wrong_gpu_cannot_publish_training_artifacts(aws_managed):
    runs, backend, cloud, original = aws_managed
    request = original.model_copy(update={"instance_type": "ml.g6.xlarge"})
    run, job = exported((runs, backend, cloud, request))
    assert job["ResourceConfig"]["SelectedInstanceType"] == "ml.g5.xlarge"
    runs.controller.tick(run["id"])
    assert "artifact" not in runs.journal.get(run["id"])["result"]
    assert runs.get(run["id"])["phase"] == "stopping"
    for _ in range(4):
        runs.controller.tick(run["id"])
    failed = runs.journal.get(run["id"])
    assert failed["phase"] == "failed" and failed["result"]["cleanup_complete"]
    assert not any(name == "create_endpoint" for name, _ in cloud.calls)


def late_upload(fixture, monkeypatch, *, serving_requests=0):
    runs, backend, cloud, request = fixture
    fixture = (
        runs,
        backend,
        cloud,
        request.model_copy(update={"serving_requests": serving_requests}),
    )
    run, job, key = direct_output(fixture, monkeypatch)
    ident = run["id"]
    deadline = run["result"]["training_deadline"]
    when = datetime.fromtimestamp(deadline, UTC)
    job["SecondaryStatusTransitions"] = [
        {
            "Status": "Uploading",
            "StartTime": when - timedelta(seconds=20),
            "EndTime": when + timedelta(seconds=30),
        }
    ]
    runs.controller.save(ident, result={"provider_status": "saving_weights"})
    runs.controller.stopping(ident, "Training deadline reached")
    for _ in range(5):
        runs.controller.tick(ident)
    runs.controller.tick(ident)
    failed = runs.journal.get(ident)
    assert failed["phase"] == "failed" and failed["result"]["cleanup_complete"]
    receipt = backend.storage.collect(failed, job)
    return (
        failed,
        job,
        key,
        dict(
            cap=Decimal(4),
            artifact_sha256=receipt["artifact_sha256"],
            revision=failed["revision"],
            confirm_evaluation=True,
        ),
    )


@pytest.mark.parametrize("passes", [True, False])
def test_late_upload_uses_same_job_and_original_evaluation_only(aws_managed, monkeypatch, passes):
    from faraday_compute.managed_upload import recover_upload

    runs, backend, cloud, request = aws_managed
    failed, job, _, options = late_upload(aws_managed, monkeypatch)
    ident = failed["id"]
    with pytest.raises(Conflict, match="Invalid managed run transition"):
        runs.controller.save(ident, phase="verifying")
    now = recover_upload(runs, ident, **options)
    assert now["phase"] == "verifying" and now["compute"] == failed["compute"]
    assert "cleanup_complete" not in now["result"]
    assert now["result"]["upload_recovery"]["previous_digest"] == failed["digest"]
    with pytest.raises(Conflict):
        recover_upload(runs, ident, **options)
    _, key = evaluating(aws_managed, monkeypatch, pass_gate=passes, prepared=(now, job))
    for _ in range(3):
        runs.controller.tick(ident)
    assert cloud.objects[key]["EndpointStatus"] == "Deleting"
    cloud.objects.pop(key)
    for _ in range(6):
        runs.controller.tick(ident)
    latest = runs.journal.get(ident)
    assert latest["phase"] == ("stopped" if passes else "evaluation_failed")
    assert latest["result"]["evaluation"]["gate_passed"] is passes
    assert latest["result"]["cleanup_complete"] and latest["compute"] == failed["compute"]
    assert "endpoint" not in latest["result"]
    assert sum(name == "create_training_job" for name, _ in cloud.calls) == 1
    assert sum(name == "create_endpoint" for name, _ in cloud.calls) == 1
    assert sum(e["action"] == "upload_recovered" for e in runs.journal.events(ident)) == 1


@pytest.mark.parametrize(
    "change",
    [
        "cap",
        "fingerprint",
        "stop",
        "deadline",
        "billing",
        "paused",
        "revision",
        "candidate",
        "confirm",
        "pending",
        "usage",
        "not_isolated",
        "hold_changed_during_read",
        "invalid_amount",
        "missing_fingerprint",
    ],
)
def test_late_upload_rejects_changed_authority(aws_managed, monkeypatch, change):
    from faraday_compute.managed_upload import recover_upload

    runs, backend, cloud, _ = aws_managed
    failed, job, _, options = late_upload(aws_managed, monkeypatch)
    ident = failed["id"]

    def settle():
        runs.journal.reconcile(ident, "serving", Decimal(0), "observed no spend", 0, "test")

    if change == "invalid_amount":
        options["cap"] = Decimal("sNaN")
    if change == "missing_fingerprint":
        options["artifact_sha256"] = None
    if change == "cap":
        options["cap"] += Decimal("0.01")
    if change == "fingerprint":
        options["artifact_sha256"] = "0" * 64
    if change == "confirm":
        options["confirm_evaluation"] = False
    if change == "pending":
        job["TrainingJobStatus"] = "Stopping"
    if change == "usage":
        del job["BillableTimeInSeconds"]
    if change == "not_isolated":
        job["EnableNetworkIsolation"] = False
    if change == "revision":
        options["revision"] -= 1
    if change == "billing":
        settle()
    if change == "paused":
        monkeypatch.setattr(runs, "placement_blocked", lambda: True)
    if change == "deadline":
        job["SecondaryStatusTransitions"] = []
    if change == "stop":
        latest = runs.controller.save(ident, stop=True)
        options["revision"] = latest["revision"]
    if change == "candidate":
        with runs.store.connection() as db:
            # A partial endpoint intent must block recovery even when its body is unreadable.
            db.execute(
                "INSERT INTO managed_operations VALUES(?,?,?)", (ident, "candidate/Job", "{}")
            )
    if change == "hold_changed_during_read":
        read = backend.observe

        def observe(*args):
            seen = read(*args)
            settle()
            return seen

        monkeypatch.setattr(backend, "observe", observe)
    with pytest.raises(Conflict):
        recover_upload(runs, ident, **options)
    assert runs.journal.get(ident)["phase"] == "failed"
    assert not any(n == "create_endpoint" for n, _ in cloud.calls)


def test_aws_staging_and_recovery_refuse_other_tenants_before_io(aws_managed):
    runs, backend, cloud, _ = aws_managed
    run = staged(aws_managed)
    foreign = {**run, "tenant": runs.profile.tenant + "-east"}
    old_calls = list(cloud.calls)
    with pytest.raises(Conflict, match="workspace"):
        backend.contracts(foreign, "training", run["result"]["training_deadline"], None)
    with pytest.raises(Conflict, match="workspace"):
        backend.candidate_url(foreign)
    contract = backend.storage.inputs(run)
    contract["files"][-1]["key"] = f"{backend.aws.prefix}/{foreign['tenant']}/models/foreign"
    with pytest.raises(Conflict, match="workspace"):
        backend.storage.ensure_inputs(contract)
    assert cloud.calls == old_calls

    receipt = runs.controller.dispatch(run, "training", run["result"]["training_deadline"])
    old_calls = list(cloud.calls)
    for fn in (backend.observe, backend.remove):
        with pytest.raises(Conflict, match="outside this run"):
            fn(uuid4().hex, "training", receipt)
        with pytest.raises(Conflict, match="outside this run"):
            fn(run["id"], "candidate", receipt)
        altered = copy.deepcopy(receipt)
        altered["request"]["Tags"][1]["Value"] = foreign["tenant"]
        with pytest.raises(Conflict, match="contract"):
            fn(run["id"], "training", altered)
    with pytest.raises(Conflict, match="contract"):
        backend.ensure(contract, allow_create=True)
    # The same provider, role and receipt cannot be polled through another tenant's journal.
    journal = backend.runs.journal
    other = type(journal)(runs.store, foreign["tenant"])
    replacement = copy.copy(runs)
    replacement.journal = other
    isolated = SageMakerBackend(replacement, Session(cloud))
    with pytest.raises(Conflict, match="workspace"):
        isolated.observe(run["id"], "training", receipt)
    assert cloud.calls == old_calls


def test_aws_role_documents_scope_listing_and_resource_use(aws_managed):
    from faraday_compute.managed_sagemaker_policy import policies

    runs, backend, _, _ = aws_managed
    policy = policies(runs.profile)
    for role in ("workload", "execution"):
        (statement,) = [s for s in policy[role]["Statement"] if "s3:ListBucket" in s["Action"]]
        assert statement["Condition"] == {
            "StringLike": {"s3:prefix": f"{backend.aws.prefix}/{runs.profile.tenant}/*"},
            "StringEquals": {"s3:ResourceAccount": backend.aws.account_id},
        }
    for role in ("workload", "cleanup"):
        for rule in policy[role]["Statement"]:
            for action in rule["Action"]:
                if action.startswith(("sagemaker:Delete", "sagemaker:Invoke", "sagemaker:Stop")):
                    assert rule["Condition"]["StringEquals"] == {
                        "aws:ResourceTag/faraday.compute/tenant": runs.profile.tenant
                    }
                if action == "sagemaker:CreateTrainingJob":
                    assert rule["Condition"]["NumericEqualsIfExists"] == {
                        "sagemaker:KeepAlivePeriod": 0
                    }
                if action == "sagemaker:UpdateTrainingJob":
                    assert rule["Condition"] == {
                        "StringEquals": {
                            "aws:ResourceTag/faraday.compute/tenant": runs.profile.tenant
                        },
                        "NumericEquals": {"sagemaker:KeepAlivePeriod": 0},
                        "BoolIfExists": {"sagemaker:EnableRemoteDebug": "false"},
                    }
                if action == "sagemaker:AddTags":
                    assert set(rule["Condition"]["StringEquals"]["sagemaker:TaggingAction"]) == {
                        "CreateModel",
                        "CreateTrainingJob",
                        "CreateEndpoint",
                        "CreateEndpointConfig",
                    }
    with pytest.raises(ValueError, match="distinct workload"):
        type(backend.aws).model_validate(
            {**backend.aws.model_dump(), "execution_role_arn": backend.aws.cleanup_role_arn}
        )


def finished_training(fixture, monkeypatch):
    runs, backend, cloud, request = fixture
    saved = request.model_copy(update={"serving_requests": 0})
    fixture = (runs, backend, cloud, saved)
    pair = exported(fixture)
    run, job = pair
    job["SecondaryStatus"] = "Completed"
    _, endpoint = evaluating(fixture, monkeypatch, pass_gate=False, prepared=pair)
    for _ in range(3):
        runs.controller.tick(run["id"])
    assert cloud.objects.pop(endpoint)["EndpointStatus"] == "Deleting"
    for _ in range(5):
        runs.controller.tick(run["id"])
    current = runs.journal.get(run["id"])
    assert current["phase"] == "evaluation_failed" and current["result"]["cleanup_complete"]
    cloud.calls.clear()
    return current, job


def test_verify_training_usage_requires_admin_and_never_settles(aws_managed, monkeypatch):
    runs, _, cloud, _ = aws_managed
    run, job = finished_training(aws_managed, monkeypatch)
    app = FastAPI()
    app.include_router(managed_router(runs))
    role = "operator"

    @app.middleware("http")
    async def session(request, call_next):
        request.state.principal = {"method": "cloudflare_access"}
        request.state.workspace_role = role
        return await call_next(request)

    endpoint = f"/v1/managed-runs/{run['id']}/training-meter/verify"
    body = {"revision": run["revision"]}
    with TestClient(app) as client:
        assert client.post(endpoint, json=body).status_code == 403
        role = "admin"
        assert client.post(endpoint, json={**body, "charge": 0}).status_code == 422
        assert client.post(endpoint, json={"revision": True}).status_code == 422
        assert not cloud.calls
        response = client.post(endpoint, json=body)
        assert response.status_code == 200
        data = response.json()
        assert data.pop("checked_at")
        assert data == {
            "run_id": run["id"],
            "revision": run["revision"],
            "instance": "ml.g5.xlarge",
            "billable_seconds": 360,
            "status": "usage_verified",
        }
        assert job["TrainingJobArn"] not in response.text and ACCOUNT not in response.text
        assert sorted(c[0] for c in cloud.calls) == sorted(
            [
                "get_caller_identity",
                "describe_training_job",
                "list_tags",
                "get_schedule",
                "get_schedule",
                "describe_endpoint",
                "describe_endpoint_config",
                "describe_model",
            ]
        )
        assert runs.journal.get(run["id"]) == run


def test_meter_rejects_stale_foreign_and_ambiguous_receipts(aws_managed, monkeypatch):
    from faraday_compute.managed_meter import verify_training_meter

    runs, backend, cloud, _ = aws_managed
    run, job = finished_training(aws_managed, monkeypatch)
    key = run["id"], run["revision"]
    with pytest.raises(Conflict):
        verify_training_meter(runs, key[0], key[1] - 1)
    with pytest.raises(KeyError):
        verify_training_meter(runs, uuid4().hex, key[1])
    assert not cloud.calls
    for field, changed in (
        ("TrainingJobStatus", "Stopped"),
        ("SecondaryStatus", "Starting"),
        ("BillableTimeInSeconds", 361),
        ("BillableTimeInSeconds", True),
        ("EnableNetworkIsolation", False),
        ("EnableManagedSpotTraining", True),
        ("TrainingJobArn", "another job"),
        ("Tags", []),
        ("CreationTime", job["CreationTime"] + timedelta(seconds=1)),
        ("ResourceConfig", {**job["ResourceConfig"], "SelectedInstanceCount": 2}),
        ("ResourceConfig", {**job["ResourceConfig"], "SelectedInstanceType": "ml.g6.xlarge"}),
        ("WarmPoolStatus", {"Status": "Available"}),
    ):
        with monkeypatch.context() as patch:
            patch.setitem(job, field, changed)
            with pytest.raises(Conflict):
                verify_training_meter(runs, *key)
    cloud.hidden = True
    with pytest.raises(Conflict):
        verify_training_meter(runs, *key)
    cloud.hidden = False
    with monkeypatch.context() as patch:
        patch.setattr(backend.session, "method", "sso")
        with pytest.raises(Conflict):
            verify_training_meter(runs, *key)
    with monkeypatch.context() as patch:
        patch.setattr(cloud, "get_schedule", lambda **_: {"State": "DISABLED"})
        with pytest.raises(Conflict, match="still reports"):
            verify_training_meter(runs, *key)

    def denied(**kwargs):
        raise error("AccessDenied", "private details")

    with monkeypatch.context() as patch:
        patch.setattr(cloud, "get_schedule", denied)
        with pytest.raises(Conflict, match="AWS could not confirm") as exc:
            verify_training_meter(runs, *key)
        assert "private details" not in str(exc.value)
    assert runs.journal.get(key[0]) == run
    original = backend.identity

    def settle_during_read():
        original()
        runs.journal.reconcile(key[0], "training", Decimal("0.1"), "fixture", 0, "operator")

    monkeypatch.setattr(backend, "identity", settle_during_read)
    with pytest.raises(Conflict):
        verify_training_meter(runs, *key)
    cloud.calls.clear()
    with pytest.raises(Conflict):
        verify_training_meter(runs, *key)
    assert not cloud.calls


def test_mcp_explicitly_checks_training_usage_through_api(aws_managed, settings, monkeypatch):
    import asyncio

    from test_workspace_mcp import operator, stdio, tool

    from faraday_compute import api

    runs, _, cloud, _ = aws_managed
    run, _ = finished_training(aws_managed, monkeypatch)
    monkeypatch.setattr(api, "ManagedRuns", lambda *args: runs)
    monkeypatch.setattr(api, "ManagedController", lambda *args: runs.controller)
    monkeypatch.setattr(runs.controller, "start", lambda: None)
    monkeypatch.setattr(runs.controller, "close", lambda: None)
    with operator(settings) as http:

        async def exercise():
            async with stdio(http, settings) as client:
                first = await tool(client, "training_status", run_id=run["id"])
                assert "training_meter" not in first and not cloud.calls
                checked = await tool(
                    client, "training_status", run_id=run["id"], verify_aws_usage=True
                )
                meter = checked.pop("training_meter")
                assert meter["billable_seconds"] == 360 and meter["status"] == "usage_verified"
                assert ACCOUNT not in str(meter) and checked == first

        asyncio.run(exercise())
    assert runs.journal.get(run["id"]) == run


@pytest.mark.parametrize("passes", [True, False])
def test_late_upload_reconfirms_original_session_after_evaluation(aws_managed, monkeypatch, passes):
    from faraday_compute.managed_upload import recover_upload

    runs, _, cloud, _ = aws_managed
    failed, job, _, options = late_upload(aws_managed, monkeypatch, serving_requests=4)
    ident = failed["id"]
    options.update(confirm_serving_requests=4, confirm_request_hold_usd=Decimal("0.04"))
    now = recover_upload(runs, ident, **options)
    assert now["request"] == failed["request"] and now["workflow"] == failed["workflow"]
    review = now["result"]["upload_recovery"]
    assert review["serving_requests"] == 4 and review["request_hold_usd"] == "0.040000"
    _, key = evaluating(aws_managed, monkeypatch, pass_gate=passes, prepared=(now, job))
    runs.controller.tick(ident)
    current = runs.journal.get(ident)
    if passes:
        assert current["phase"] == "serving"
        assert current["result"]["endpoint"]["model"]
        runs.controller.stopping(ident, "Session finished")
    else:
        assert "endpoint" not in current["result"]
    for _ in range(4):
        runs.controller.tick(ident)
    assert cloud.objects[key]["EndpointStatus"] == "Deleting"
    cloud.objects.pop(key)
    for _ in range(6):
        runs.controller.tick(ident)
    latest = runs.journal.get(ident)
    assert latest["result"]["cleanup_complete"] and latest["compute"] == failed["compute"]
    assert latest["result"]["evaluation"]["gate_passed"] is passes
    assert sum(name == "create_training_job" for name, _ in cloud.calls) == 1
    assert sum(name == "create_endpoint" for name, _ in cloud.calls) == 1
    with pytest.raises(Conflict):
        recover_upload(runs, ident, **options)


def test_late_upload_requires_exact_live_request_budget(aws_managed, monkeypatch):
    from faraday_compute.managed_upload import recover_upload

    runs, _, cloud, _ = aws_managed
    failed, _, _, options = late_upload(aws_managed, monkeypatch, serving_requests=4)
    ident = failed["id"]
    with pytest.raises(Conflict):
        recover_upload(runs, ident, **options)
    for count, cap in [
        (0, "0.04"),
        (4, "0"),
        (3, "0.03"),
        (5, "0.05"),
        (4, "0.05"),
        (4, "NaN"),
        (True, "0.01"),
    ]:
        with pytest.raises(Conflict):
            recover_upload(
                runs,
                ident,
                **options,
                confirm_serving_requests=count,
                confirm_request_hold_usd=Decimal(cap),
            )
    assert runs.journal.get(ident) == failed
    assert not any(n == "create_endpoint" for n, _ in cloud.calls)


@pytest.mark.parametrize("change", ["funds", "rate"])
def test_late_upload_rechecks_live_funding_after_aws_read(aws_managed, monkeypatch, change):
    from faraday_compute.managed_upload import recover_upload

    runs, backend, cloud, _ = aws_managed
    failed, _, _, options = late_upload(aws_managed, monkeypatch, serving_requests=4)
    observe = backend.observe
    original_budget = runs.require_inference_budget

    def changed_budget(db):
        budget = original_budget(db)
        if change == "rate":
            budget["config"]["reserve_per_request_usd"] = "0.02"
        else:
            budget["available_usd"] = "0.03"
        return budget

    def read(*args):
        observation = observe(*args)
        monkeypatch.setattr(runs, "require_inference_budget", changed_budget)
        return observation

    monkeypatch.setattr(backend, "observe", read)
    with pytest.raises(Conflict, match="request"):
        recover_upload(
            runs,
            failed["id"],
            **options,
            confirm_serving_requests=4,
            confirm_request_hold_usd=Decimal("0.04"),
        )
    assert runs.journal.get(failed["id"]) == failed
    assert not any(n == "create_endpoint" for n, _ in cloud.calls)


def test_sharded_host_freezes_limits_and_blocks_training(aws_managed):
    from faraday_compute.managed_sagemaker_contracts import serving_contracts, training_contracts

    runs, backend, _, _ = aws_managed
    run, _ = exported(aws_managed)
    for _ in range(5):
        runs.controller.tick(run["id"])
        if runs.get(run["id"])["phase"] == "candidate":
            break
    runs.controller.tick(run["id"])
    active = runs.journal.get(run["id"])
    backend.aws.instance_types = ["ml.g7e.12xlarge"]
    backend.aws.serving_precision = "int4"
    contracts = serving_contracts(backend, active, active["result"]["lease_expires_at"])
    env = contracts[2]["request"]["PrimaryContainer"]["Environment"]
    limits = json.loads(env["FARADAY_SERVING_LIMITS"])
    assert limits["gpu_count"] == 2 and limits["serving_precision"] == "int4"
    variant = contracts[3]["request"]["ProductionVariants"][0]
    assert variant["InitialInstanceCount"] == 1
    assert variant["InstancePools"] == [{"InstanceType": "ml.g7e.12xlarge", "Priority": 1}]
    with pytest.raises(Conflict, match="training worker requires one GPU"):
        training_contracts(backend, active, 0)
