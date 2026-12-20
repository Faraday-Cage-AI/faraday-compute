"""Single-workspace, synthetic Studio pilot. Private Lambda Invoke is the auth boundary.

Records live in the Postgres schema named by ``FARADAY_DATABASE_SCHEMA``; the S3 archive
holds only the workspace's files.
"""

import asyncio
import base64
import io
import json
import os
import re
import secrets
import tempfile
import zipfile
from contextlib import closing, nullcontext
from functools import cache
from pathlib import Path, PurePosixPath
from urllib.parse import urlsplit

import botocore.session
from botocore.config import Config
from botocore.exceptions import ClientError

from faraday_compute.api import create_app
from faraday_compute.config import Settings
from faraday_compute.db import LockBusy, database

ROOT = Path(__file__).parent
MAX_STATE = 24 * 1024**2
MAX_FILES = 4000
# Studio.refresh reads these together. Serve all from the same workspace revision.
INITIAL = (
    "/v1/traces/retention",
    "/v1/data/workspace",
    "/v1/plans",
    "/v1/training-drafts",
    "/v1/managed-runs/catalog",
    "/v1/managed-runs",
    "/v1/training-records?limit=100",
    "/v1/learning/corrections",
    "/v1/learning/capabilities",
    "/v1/learning/reports",
    "/v1/learning/load-tests",
    "/v1/decisions/policies",
    "/v1/decisions/scorecards",
    "/v1/cluster/profiles",
    "/v1/inference/endpoints",
    "/v1/inference/requests",
    "/v1/inference/aliases",
    "/v1/environments",
    "/v1/environments/reports",
    "/v1/environments/worker",
    "/v1/traces",
    "/v1/inference/trace-delivery",
    "/v1/trace-credentials",
    "/openapi.json",
)
WRITES = {
    "/v1/data/demo",
    "/v1/data/synthetic-examples",
    "/v1/data/datasets",
    "/v1/training-drafts",
    "/v1/improvements",
}
PREVIEW = "/v1/improvements/preview"
EDIT = re.compile(r"/v1/training-drafts/[a-f0-9]{8}(?:-[a-f0-9]{4}){3}-[a-f0-9]{12}")
POLL = re.compile(r"/v1/improvements/([a-f0-9]{64})")


def unpack(raw, root):
    with zipfile.ZipFile(io.BytesIO(raw)) as archive:
        entries = archive.infolist()
        if len(entries) > MAX_FILES or sum(e.file_size for e in entries) > MAX_STATE:
            raise ValueError("Workspace too large")
        for entry in entries:
            name = PurePosixPath(entry.filename)
            if not name.parts or name.is_absolute() or ".." in name.parts or entry.is_dir():
                raise ValueError("Invalid workspace path")
            target = root / name
            target.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
            if name.name.endswith((".sqlite3", ".sqlite3-wal", ".sqlite3-shm")):
                # Pre-Postgres archive: import its records with `faraday db import-sqlite`.
                raise ValueError("Workspace archive contains a SQLite database")
            with target.open("xb") as out:
                out.write(archive.read(entry))


def freeze(root):
    buf = io.BytesIO()
    size = 0
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED, compresslevel=3) as out:
        for f in sorted(root.rglob("*")):
            if f.is_symlink():
                raise ValueError("Invalid workspace link")
            if not f.is_file() or f.name.endswith(".lock"):
                continue
            size += f.stat().st_size
            if size > MAX_STATE or len(out.filelist) >= MAX_FILES:
                raise ValueError("Workspace too large")
            out.writestr(f.relative_to(root).as_posix(), f.read_bytes())
    if buf.tell() > MAX_STATE:
        raise ValueError("Snapshot too large")
    return buf.getvalue()


def reply(status, data):
    return {"status": status, "body": base64.b64encode(data).decode()}


def error(status):
    detail = {
        403: "This action is disabled on the private AWS pilot.",
        409: "Workspace changed. Refresh before continuing.",
    }
    return reply(
        status, json.dumps({"detail": detail.get(status, "AWS Studio request failed.")}).encode()
    )


async def request(app, token, method, path, query, body):
    headers = [
        (b"authorization", b"Bearer " + token.encode()),
        (b"host", b"localhost"),
        (b"content-type", b"application/json"),
        (b"content-length", str(len(body)).encode()),
    ]
    scope = dict(
        type="http",
        asgi={"version": "3.0", "spec_version": "2.4"},
        http_version="1.1",
        client=("127.0.0.1", 12345),
        server=("localhost", 80),
        scheme="http",
        method=method,
        path=path,
        raw_path=path.encode(),
        root_path="",
        query_string=query.encode("ascii"),
        headers=headers,
    )
    sent = False
    response = bytearray()
    status = None

    async def send(msg):
        nonlocal status
        if msg["type"] == "http.response.start":
            status = msg["status"]
        if msg["type"] == "http.response.body":
            response.extend(msg.get("body", b""))
            if len(response) > 3_000_000:
                raise ValueError("Response too large")

    async def receive():
        nonlocal sent
        if not sent:
            sent = True
            return dict(type="http.request", body=body, more_body=False)
        await asyncio.Event().wait()

    await app(scope, receive, send)
    if status is None or token.encode() in response:
        raise ValueError("Unsafe response")
    return reply(status, response)


async def initial(app, token):
    result = {}
    total = 0
    for path in INITIAL:
        url = urlsplit(path)
        item = await request(app, token, "GET", url.path, url.query, b"")
        total += len(item["body"])
        if total > 4_000_000:
            # The client reads omitted routes individually.
            break
        result[path] = item
    return {"initial": result}


def api(event, s3, key, tenant):
    bootstrap = event == {"studio": "initial"}
    method = path = body = poll = None
    write = False
    if not bootstrap:
        if set(event) - {"if_match"} != {"method", "path", "query", "body"} or not all(
            isinstance(x, str) for x in event.values()
        ):
            return error(400)
        path = event["path"]
        method = event["method"]
        if path != "/openapi.json" and (
            not re.fullmatch(r"/v1/[a-zA-Z0-9_/-]{1,360}", path) or "//" in path
        ):
            return error(403)
        write = (method == "POST" and path in WRITES) or (
            method == "PATCH" and EDIT.fullmatch(path) is not None
        )
        if not write and method != "GET" and not (method == "POST" and path == PREVIEW):
            return error(403)
        if len(event["query"]) > 3000 or len(event["body"]) > 1_400_000:
            return error(413)
        body = base64.b64decode(event["body"], validate=True)
        if method == "GET" and body:
            return error(400)
        poll = POLL.fullmatch(path) if method == "GET" else None
    settings = Settings(data_dir=Path(tempfile.gettempdir()), tenant=tenant)
    if not settings.database_url:
        raise ValueError("Set FARADAY_DATABASE_URL")
    # Records commit to Postgres before the archive is replaced. Serializing every
    # request that can persist keeps the archive's ETag check meaningful.
    guard = (
        database(settings.database_url).session_lock(settings.database_schema, "aws-studio")
        if write or poll
        else nullcontext()
    )
    try:
        with guard:
            return _serve(event, s3, key, settings, (method, path, body), write, poll)
    except LockBusy:
        return error(409)


def _serve(event, s3, key, settings, call, write, poll):
    method, path, body = call
    tenant = settings.tenant
    state = s3.get_object(**key)
    # A hosted edit must be based on the exact revision that has a verified
    # backup. The IfMatch in persist() handles a race after this read.
    if "if_match" in event and event["if_match"] != state["ETag"]:
        state["Body"].close()
        return error(409)
    with closing(state["Body"]) as stream:
        raw = stream.read(MAX_STATE + 1)
    if len(raw) > MAX_STATE or state.get("ServerSideEncryption") != "AES256":
        raise ValueError("Invalid workspace")
    with tempfile.TemporaryDirectory() as name:
        root = Path(name)
        unpack(raw, root)
        token = secrets.token_urlsafe(48)
        app = create_app(
            Settings(
                data_dir=root,
                tenant=tenant,
                token=token,
                database_url=settings.database_url,
                database_schema=settings.database_schema,
            )
        )
        app.state.synthetic_only = True
        if method is None:
            return asyncio.run(initial(app, token))
        etag = state["ETag"]

        def persist():
            nonlocal etag
            stored = s3.put_object(
                **key, Body=freeze(root), IfMatch=etag, ServerSideEncryption="AES256"
            )
            etag = stored["ETag"]

        app.state.persist_aws_intent = persist
        progress = root / tenant / "improvements" / poll[1] / "progress.json" if poll else None

        def current():
            return progress.read_bytes() if progress and progress.is_file() else None

        previous = current()
        result = asyncio.run(request(app, token, method, path, event["query"], body))
        # Polling can discover a new phase or the final billable result. Ordinary
        # reads and unchanged polls must never roll the workspace version.
        if 200 <= result["status"] < 300 and (write or current() != previous):
            persist()
        return result


@cache
def storage():
    return botocore.session.get_session().create_client(
        "s3",
        region_name=os.environ["AWS_REGION"],
        config=Config(ignore_configured_endpoint_urls=True, retries={"total_max_attempts": 1}),
    )


def handler(event, context):
    try:
        if event == {"studio": "assets"}:
            return dict(
                bundle=base64.b64encode((ROOT / "assets.zip").read_bytes()).decode(),
                release=os.environ["RELEASE"],
            )
        os.environ["FARADAY_IMPROVEMENT_PROFILES"] = str(ROOT / "profiles.json")
        return api(
            event,
            storage(),
            dict(Bucket=os.environ["BUCKET"], Key=os.environ["WORKSPACE"]),
            os.environ["TENANT"],
        )
    except ClientError as exc:
        if exc.response.get("Error", {}).get("Code") in (
            "PreconditionFailed",
            "ConditionalRequestConflict",
        ):
            return error(409)
        return error(503)
    except Exception:
        # No provider, request, workspace or SDK exception content in the invocation output.
        return error(500)
