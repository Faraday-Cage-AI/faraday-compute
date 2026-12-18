import base64
import hashlib
import io
import json
import zipfile
from pathlib import Path
from types import SimpleNamespace
from uuid import uuid4

import pytest
from botocore.exceptions import ClientError

ACCOUNT = "123456789012"
REGION = "us-east-1"


@pytest.fixture(autouse=True)
def include_deployment_scripts(monkeypatch):
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[1]))


def release():
    from deploy.aws.studio import build

    name = "fc-auto-" + "d" * 20
    profile = dict(
        tenant="test",
        project="orders",
        model_choice="small",
        method="sft",
        base_model_path="/opt/ml/input/data/model",
        base_model_sha256="a" * 64,
        source_id="b" * 64,
        aws=dict(
            function_arn=f"arn:aws:lambda:{REGION}:{ACCOUNT}:function:{name}:1",
            job=dict(region=REGION, job_name=name, hold_cents=10, runtime_seconds=1050),
            preset=dict(draft_id=uuid4(), draft_digest="c" * 64),
        ),
    )
    return build.Release(
        account=ACCOUNT,
        region=REGION,
        bucket="test-private",
        prefix="pilot/",
        release="1" * 40,
        tenant="test",
        profiles=[profile],
    )


def test_role_only_grants_one_object_and_reviewed_version():
    from deploy.aws.studio import build

    config = release()
    plan, template = build.manifest(config, b"code", b"assets")
    assert plan["arn"].endswith(":1")
    resources = template["Resources"]
    assert {v["Type"] for v in resources.values()} == {
        "AWS::IAM::Role",
        "AWS::Lambda::Function",
        "AWS::Lambda::Version",
    }
    policies = resources["Execution"]["Properties"]["Policies"]
    read, write, invoke = policies[0]["PolicyDocument"]["Statement"]
    assert read["Resource"] == write["Resource"] == "arn:aws:s3:::test-private/pilot/workspace.zip"
    assert write["Condition"]["Null"] == {"s3:if-match": "false"}
    variables = resources["Server"]["Properties"]["Environment"]["Variables"]
    assert variables["FARADAY_DATABASE_URL"] == {"Ref": "DatabaseUrl"}
    assert variables["FARADAY_DATABASE_SCHEMA"] == "home"
    assert template["Parameters"]["DatabaseUrl"]["NoEcho"] is True
    assert invoke["Resource"] == [config.profiles[0].aws.function_arn]
    with pytest.raises(ValueError):
        build.targets(config.model_copy(update={"account": "999999999999"}))


def test_package_ships_database_migrations(tmp_path):
    import faraday_compute
    from deploy.aws.studio import build

    source = Path(faraday_compute.__file__).parent
    names = {name for name, _ in build.package(release(), source, tmp_path, b"")}
    assert "faraday_compute/migrations/control/0001_initial.sql" in names
    assert "faraday_compute/migrations/workspace/0001_initial.sql" in names


class Store:
    def __init__(self, raw):
        self.raw = raw
        self.writes = 0
        self.reads = 0
        self.conflict = False

    def get_object(self, **kwargs):
        self.reads += 1
        return dict(Body=io.BytesIO(self.raw), ETag='"old"', ServerSideEncryption="AES256")

    def put_object(self, *, IfMatch, ServerSideEncryption, Body, **kwargs):
        assert IfMatch == '"old"' and ServerSideEncryption == "AES256"
        if self.conflict:
            raise ClientError({"Error": {"Code": "PreconditionFailed"}}, "PutObject")
        self.writes += 1
        self.raw = Body
        return {"ETag": '"new"'}


def decoded(item):
    assert item["status"] == 200
    return json.loads(base64.b64decode(item["body"]))


def test_snapshot_and_durable_synthetic_write(tmp_path, monkeypatch):
    from deploy.aws.studio import runtime

    store = Store(runtime.freeze(tmp_path))
    monkeypatch.setattr(runtime, "storage", lambda: store)
    for name in ("BUCKET", "WORKSPACE", "TENANT"):
        monkeypatch.setenv(name, "test")
    monkeypatch.setenv("FARADAY_IMPROVEMENT_PROFILES", "")
    initial = runtime.handler({"studio": "initial"}, None)["initial"]
    assert store.reads == 1 and store.writes == 0
    assert all(item["status"] == 200 for item in initial.values())
    assert "/v1/data/demo" in decoded(initial["/openapi.json"])["paths"]
    assert decoded(initial["/v1/data/workspace"])["synthetic_only"]
    event = dict(method="POST", path="/v1/data/demo", query="", body="e30=")
    assert runtime.handler(dict(event, if_match='"earlier"'), None)["status"] == 409
    assert store.writes == 0
    event["if_match"] = '"old"'
    response = runtime.handler(event, None)
    assert response["status"] == 201 and store.writes == 1
    expected = json.loads(base64.b64decode(response["body"]))["dataset"]["id"]
    ws = decoded(
        runtime.handler(dict(method="GET", path="/v1/data/workspace", query="", body=""), None)
    )
    assert expected in {item["id"] for item in ws["artifacts"]}
    assert not ws["errors"] and store.writes == 1
    # An archive replaced outside this function is still reported as a conflict.
    store.conflict = True
    assert runtime.handler(event, None)["status"] == 409
    assert store.writes == 1


def test_concurrent_persisting_request_is_refused_before_reading(database_url, tmp_path):
    from deploy.aws.studio import runtime
    from faraday_compute.db import database

    store = Store(runtime.freeze(tmp_path))
    with database(database_url).session_lock("home", "aws-studio"):
        result = runtime.api(event("POST", "/v1/data/demo"), store, {}, "test")
    assert result["status"] == 409 and store.reads == 0


@pytest.mark.parametrize(
    "path", ["/v1/../etc", "/v1/jobs", "/v1//data/demo", "/v1/traces", "/openapi.json"]
)
def test_reject_unreviewed_mutations_before_read(path):
    from deploy.aws.studio import runtime

    result = runtime.api(dict(method="POST", path=path, query="", body=""), None, {}, "test")
    assert result["status"] == 403


def test_invalid_archive_cannot_escape(tmp_path):
    from deploy.aws.studio import build, runtime

    with pytest.raises(ValueError):
        runtime.unpack(build.archive([("../escape", b"")]), tmp_path)
    with pytest.raises(zipfile.BadZipFile):
        runtime.unpack(b"invalid", tmp_path)
    with pytest.raises(ValueError, match="SQLite"):
        runtime.unpack(build.archive([("state.sqlite3", b"")]), tmp_path / "legacy")


class Session:
    def __init__(self, assets, account=ACCOUNT):
        self.account = account
        self.assets = assets
        self.calls = []

    def create_client(self, service, config):
        assert config.retries == {"total_max_attempts": 1}
        return self

    def get_caller_identity(self):
        return {"Account": self.account}

    def invoke(self, FunctionName, Payload):
        from deploy.aws.studio import runtime

        assert FunctionName.endswith(":1")
        event = json.loads(Payload)
        self.calls.append(event)
        if event == {"studio": "assets"}:
            result = dict(bundle=base64.b64encode(self.assets).decode(), release="1" * 40)
        elif event == {"studio": "initial"}:
            result = dict(
                initial={
                    f"/v1/{path}": runtime.reply(200, b"old")
                    for path in ("plans", "training-drafts", "traces")
                }
            )
        else:
            result = runtime.reply(200, b"live")
        return dict(
            ExecutedVersion="1", StatusCode=200, Payload=io.BytesIO(json.dumps(result).encode())
        )


def test_client_pins_identity_and_invalidates_on_write():
    from deploy.aws.studio import bridge, build

    assets = build.archive([("studio/200.html", b"studio")])
    plan, _ = build.manifest(release(), b"code", assets)
    wrong = Session(assets, account="999999999999")
    with pytest.raises(ValueError, match="profile"):
        bridge.Bridge(plan, wrong)
    assert not wrong.calls
    with pytest.raises(ValueError, match="release"):
        bridge.Bridge({**plan, "asset": hashlib.sha256(b"wrong").hexdigest()}, Session(assets))
    session = Session(assets)
    client = bridge.Bridge(plan, session)
    assert client.api("/v1/plans") == client.api("/v1/traces") == (200, b"old")
    assert len(session.calls) == 2
    client.api("/v1/data/demo", "POST", b"{}")
    assert client.api("/v1/training-drafts") == (200, b"live")
    assert len(session.calls) == 4
    assert client.key not in json.dumps(session.calls)


def event(method, path, body=None):
    payload = json.dumps(body).encode() if body else b""
    return dict(method=method, path=path, query="", body=base64.b64encode(payload).decode())


def test_draft_edit_uses_digest_and_survives_reopen(tmp_path):
    from deploy.aws.studio import bridge, runtime

    store = Store(runtime.freeze(tmp_path))
    path = "/v1/training-drafts"
    created = runtime.api(event("POST", path, {"spec": {"name": "first"}}), store, {}, "test")
    assert created["status"] == 201
    draft = json.loads(base64.b64decode(created["body"]))
    path += "/" + draft["id"]
    update = {"spec": {"name": "second"}, "expected_digest": draft["digest"]}
    edited = decoded(runtime.api(event("PATCH", path, update), store, {}, "test"))
    assert edited["spec"]["name"] == "second"
    assert decoded(runtime.api(event("GET", path), store, {}, "test")) == edited
    update["spec"]["name"] = "stale"
    assert runtime.api(event("PATCH", path, update), store, {}, "test")["status"] == 409
    assert runtime.api(event("PATCH", "/v1/training-drafts"), store, {}, "test")["status"] == 403
    assert store.writes == 2
    assert bridge.Handler.do_PATCH is bridge.Handler.route


def test_poll_saves_changed_progress_only(tmp_path, monkeypatch):
    from deploy.aws.studio import runtime

    run = "f" * 64
    path = Path("test") / "improvements" / run / "progress.json"
    (tmp_path / path).parent.mkdir(parents=True)
    (tmp_path / path).write_bytes(b"starting")
    store = Store(runtime.freeze(tmp_path))
    seen = []

    def app(settings):
        return SimpleNamespace(state=SimpleNamespace(folder=settings.data_dir))

    async def poll(app, *args):
        progress = app.state.folder / path
        seen.append(progress.read_bytes())
        progress.write_bytes(b"completed")
        return runtime.reply(200, b"{}")

    monkeypatch.setattr(runtime, "create_app", app)
    monkeypatch.setattr(runtime, "request", poll)
    for _ in range(2):
        runtime.api(event("GET", "/v1/improvements/" + run), store, {}, "test")
    assert store.writes == 1 and seen == [b"starting", b"completed"]
