"""Private CodeBuild entry point for one fixed synthetic run. Never called by the browser."""

import base64
import hashlib
import http.client
import io
import json
import os
import re
import ssl
import subprocess
import sys
import tarfile
import tempfile
import time
import uuid
from contextlib import closing
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path

from botocore.config import Config
from botocore.exceptions import ClientError

from deploy.qualification import gpu, shade_node, verify

from . import fleet, ledger, lora, targets
from .access import aws


class Unavailable(Exception):
    """No create request was sent and no GPU was allocated."""


class Cancelled(Exception):
    """Cancellation confirmed, no remaining rental."""


class WorkerFailed(Exception):
    """A confirmed terminal worker failure, no remaining rental."""


class Dispatch:
    def __init__(self):
        self.provider = os.environ["PROVIDER"]
        self.key = os.environ["APPROVAL_ID"]
        self.bucket = os.environ["POLICY_BUCKET"]
        self.base = fleet.prefix(dict(job_id=self.key), self.provider)
        self.storage = aws("s3")
        self.started = time.monotonic()
        self.sent = False
        self.job = ledger.load()[0][self.key]
        self.route = self.job["routes"][len(self.job["attempts"]) - 1]
        self.deadline = min(self.job["stop_at"], self.job["attempts"][-1]["started"] + 1800)

    def put(self, name, data, **kw):
        self.storage.put_object(
            Bucket=self.bucket, Key=self.base + name, Body=data, ServerSideEncryption="AES256", **kw
        )

    def read(self, name, limit):
        obj = self.storage.get_object(Bucket=self.bucket, Key=self.base + name)
        with closing(obj["Body"]) as stream:
            data = stream.read(limit + 1)
        if len(data) > limit:
            raise ValueError("Unexpected upload")
        return data

    def status(self, stage, state="running", released=False, **kw):
        body = dict(
            job_id=self.key,
            provider=self.provider,
            stage=stage,
            state=state,
            elapsed_s=round(time.monotonic() - self.started, 2),
            released=released,
            **kw,
        )
        self.put("state.json", json.dumps(body, allow_nan=False).encode())

    def cancelled(self):
        current = ledger.load()[0][self.key]
        return (
            current.get("cancel")
            or current["state"] in fleet.FINISHED
            or current["attempts"][-1]["provider"] != self.provider
            or time.time() >= self.deadline
        )

    def check_window(self, seconds):
        if self.cancelled():
            raise Cancelled
        now = time.time()
        if now >= self.job.get("launch_until", self.deadline) or now + seconds + 45 > self.deadline:
            raise Unavailable

    def authorize(self):
        active = self.job["attempts"][-1]
        if (
            self.job["recipe"] != fleet.WORK
            or self.job["job_id"] != self.key
            or self.job["worker_sha"] != gpu.sha(Path(gpu.__file__))
            or self.route["provider"] != self.provider
            or active["provider"] != self.provider
            or active["state"] not in ("submitting", "unconfirmed", "running")
            or self.route["runtime_s"] != fleet.LIMITS[self.provider]
        ):
            raise ValueError("Unapproved attempt")
        # Even an independently replayed build may never acquire the same rental twice.
        self.put("claim", b"claimed", IfNoneMatch="*")

    def credential(self):
        item = aws("ssm").get_parameter(
            Name="/faraday/studio/" + os.environ["PARAMETER"], WithDecryption=True
        )["Parameter"]
        if item["Type"] != "SecureString":
            raise ValueError("Private parameter required")
        return json.loads(item["Value"])


def release_modal(folder, env, app, expected):
    """Stop only the exact ephemeral app we launched. Observe removal independently."""
    if not re.fullmatch(r"ap-[a-zA-Z0-9]+", app):
        raise ValueError("Invalid app identity")

    def run(*args):
        return subprocess.run(
            [str(folder / "env/bin/modal"), "app", *args],
            env=env,
            timeout=18,
            check=True,
            capture_output=True,
        ).stdout

    requested = False
    until = time.monotonic() + 75
    while time.monotonic() < until:
        try:
            apps = json.loads(run("list", "--json"))
        except (subprocess.TimeoutExpired, subprocess.CalledProcessError):
            time.sleep(2)
            continue
        for item in apps:
            row = {k.lower().replace(" ", "_"): v for k, v in item.items()}
            if row.get("app_id") != app:
                continue
            if row.get("description") != expected:
                raise RuntimeError("App identity changed")
            if row["state"] == "stopped" and int(row["tasks"]) == 0:
                return
            if not requested and row["state"] not in ("stopped", "stopping"):
                requested = True
                try:
                    run("stop", "--yes", app)
                except (subprocess.TimeoutExpired, subprocess.CalledProcessError):
                    # The server may already have accepted the request. Only poll from here.
                    pass
        time.sleep(2)
    raise RuntimeError("Modal termination unconfirmed")


def supervise_modal(dispatch, folder, env, py, started):
    """If launch acknowledgement is lost, keep the hold and forbid a second rental."""
    cancelled = False
    try:
        with subprocess.Popen(
            [py, "invoke.py"],
            cwd=folder,
            env=env,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        ) as proc:
            try:
                while proc.poll() is None:
                    if dispatch.cancelled() or time.monotonic() - started > 1280:
                        cancelled = True
                        break
                    time.sleep(4)
            finally:
                if proc.poll() is None:
                    proc.terminate()
                    try:
                        proc.wait(12)
                    except subprocess.TimeoutExpired:
                        proc.kill()
                        proc.wait(8)
    finally:
        # Also run on corrupt downloads, lost replies, cancellation or ledger outage.
        app = (folder / "app-id").read_text()
        release_modal(folder, env, app, "faraday-qualification")
    if cancelled:
        raise Cancelled
    if proc.returncode:
        raise WorkerFailed


def modal_run(dispatch):
    with tempfile.TemporaryDirectory() as tmp:
        d = Path(tmp)
        env = dict(
            HOME=tmp,
            PATH=os.environ["PATH"],
            LANG="C.UTF-8",
            TERM="dumb",
            NO_COLOR="1",
            COLUMNS="240",
            PYTHONUNBUFFERED="1",
        )

        def cmd(args):
            return subprocess.run(
                args,
                cwd=tmp,
                env=env,
                timeout=150,
                check=True,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
            ).stdout.decode()

        dispatch.status("Preparing private Modal worker")
        cmd([sys.executable, "-m", "pip", "install", "--target", tmp + "/boot", "uv==0.9.18"])
        cmd(
            [
                tmp + "/boot/bin/uv",
                "venv",
                "--managed-python",
                "--python",
                "3.12",
                "--seed",
                tmp + "/env",
            ]
        )
        py = tmp + "/env/bin/python"
        cmd([py, "-m", "pip", "install", "modal==1.7.0"])
        folder = d / "deploy" / "qualification"
        folder.mkdir(parents=True)
        for name in ("gpu.py", "modal_job.py", "verify.py"):
            (folder / name).write_bytes(Path(gpu.__file__).with_name(name).read_bytes())
        token = dispatch.credential()
        env.update(MODAL_TOKEN_ID=token["token_id"], MODAL_TOKEN_SECRET=token["token_secret"])
        info = re.sub(r"\x1b\[[0-9;]*[A-Za-z]", "", cmd([tmp + "/env/bin/modal", "token", "info"]))
        if not re.search(
            r"(?m)^Workspace:\s+" + re.escape(os.environ["WORKSPACE"]) + r"\s+\(", info
        ):
            raise ValueError("Wrong workspace")
        (d / "invoke.py").write_text(
            "import pathlib,modal\nfrom deploy.qualification.modal_job import run_once\n"
            "if __name__=='__main__':\n with modal.enable_output():\n"
            "  save=lambda app_id:pathlib.Path('app-id').write_text(app_id)\n"
            "  data,_=run_once('balance',on_start=save)\n"
            " pathlib.Path('model.tar.gz').write_bytes(data)\n"
        )
        dispatch.check_window(dispatch.route["runtime_s"])
        dispatch.status("Training and reloading on Modal")
        started = time.monotonic()
        # Do not retry a lost remote call. The ephemeral app owns its GPU timeout.
        dispatch.sent = True
        supervise_modal(dispatch, d, env, py, started)
        data = (d / "model.tar.gz").read_bytes()
        cost = (time.monotonic() - started) * dispatch.route["hourly_usd"] / 3600
        dispatch.put("model.tar.gz", data, IfNoneMatch="*")
        return data, round(cost, 6), "Modal application time at reviewed rate"


def shade(path, key, payload=None):
    with closing(
        http.client.HTTPSConnection(
            "api.shadeform.ai", timeout=15, context=ssl.create_default_context()
        )
    ) as conn:
        conn.request(
            "GET" if payload is None else "POST",
            path,
            None if payload is None else json.dumps(payload),
            {"X-API-KEY": key, "Content-Type": "application/json"},
        )
        reply = conn.getresponse()
        raw = reply.read(8 * 1024 * 1024 + 1)
        if not 200 <= reply.status < 300 or len(raw) > 8 * 1024 * 1024:
            raise ValueError("Provider response")
        return json.loads(raw) if raw else {}


def available(catalog, route):
    matches = []
    for row in catalog["instance_types"]:
        cfg = row.get("configuration")
        if (
            row["cloud"] != "massedcompute"
            or row["deployment_type"] != "vm"
            or row["shade_instance_type"] != "L40S"
            or targets.single_nvidia_gpu(row) != "L40S"
            or cfg.get("memory_in_gb", 0) < 48
            or cfg.get("storage_in_gb", 0) < 250
        ):
            continue
        for offer in row.get("availability") or []:
            if (
                offer.get("region") == route["region"]
                and offer.get("rental_type") == "on_demand"
                and offer.get("available") is True
            ):
                rate = row["hourly_price"]
                if not targets.verified_price(rate, offer):
                    return False
                matches.append(Decimal(rate) / 100)
    return matches == [Decimal(str(route["hourly_usd"]))]


def script(dispatch):
    import boto3

    transport = boto3.client(
        "s3",
        region_name=os.environ["AWS_REGION"],
        endpoint_url="https://s3." + os.environ["AWS_REGION"] + ".amazonaws.com",
        config=Config(signature_version="s3v4", s3={"addressing_style": "virtual"}),
    )

    def form(name, limit):
        return transport.generate_presigned_post(
            Bucket=dispatch.bucket,
            Key=dispatch.base + name,
            Fields={"x-amz-server-side-encryption": "AES256"},
            Conditions=[
                {"x-amz-server-side-encryption": "AES256"},
                ["content-length-range", 1, limit],
            ],
            ExpiresIn=1050,
        )

    forms = dict(
        progress=form("stage.json", 4096),
        artifact=form("model.tar.gz", verify.MAX_BYTES),
        worker=dispatch.job["worker_sha"],
    )
    stream = io.BytesIO()
    with tarfile.open(fileobj=stream, mode="w:gz") as archive:
        for path, raw in (
            ("gpu.py", Path(gpu.__file__).read_bytes()),
            ("shade_node.py", Path(shade_node.__file__).read_bytes()),
            (
                "worker_proof.py",
                Path(shade_node.__file__).with_name("worker_proof.py").read_bytes(),
            ),
            (
                "worker_egress.py",
                Path(shade_node.__file__).with_name("worker_egress.py").read_bytes(),
            ),
            ("uploads.json", json.dumps(forms).encode()),
        ):
            member = tarfile.TarInfo(path)
            member.mode = 0o600
            member.size = len(raw)
            archive.addfile(member, io.BytesIO(raw))
    content = (
        """#!/bin/bash
set -euo pipefail
umask 077
d=$(mktemp -d /var/tmp/faraday.XXXXXXXX)
cd "$d"
base64 -d <<'PACKAGE' | tar xzf -
"""
        + base64.b64encode(stream.getvalue()).decode()
        + """
PACKAGE
timeout 930 python3 shade_node.py > job.log 2>&1
"""
    )
    return base64.b64encode(content.encode()).decode()


def release_shade(find, delete, iid, name):
    """Retry reads through a management outage. Never delete a different rental."""
    until = time.monotonic() + 150
    requested = False
    while time.monotonic() < until:
        try:
            rows = find()
        except (OSError, ValueError, http.client.HTTPException):
            time.sleep(5)
            continue
        if not rows:
            return
        if len(rows) != 1 or rows[0].get("id") != iid or rows[0].get("name") != name:
            raise RuntimeError("Unexpected Shadeform identity")
        if not requested and rows[0].get("status") not in ("deleting", "deleted"):
            try:
                delete()
                requested = True
            except (OSError, ValueError, http.client.HTTPException):
                # Check the exact rental again before any subsequent stop.
                pass
        time.sleep(5)
    raise RuntimeError("Shadeform shutdown unconfirmed")


def shade_run(dispatch):
    key = dispatch.credential()["key"]
    route = dispatch.route
    name = "fc-route-" + dispatch.key

    def find():
        return [
            x for x in shade("/v1/instances?search=" + name, key)["instances"] if x["name"] == name
        ]

    if find():
        dispatch.sent = True
        raise ValueError("Unexpected prior launch")
    if not available(shade("/v1/instances/types?available=true", key), route):
        raise Unavailable
    dispatch.check_window(route["runtime_s"])
    stop = int(time.time()) + route["runtime_s"]
    spec = dict(
        name=name,
        cloud="massedcompute",
        shade_cloud=True,
        region=route["region"],
        shade_instance_type=route["sku"],
        rental_type="on_demand",
        auto_delete=dict(
            spend_threshold="0.85",
            date_threshold=datetime.fromtimestamp(stop, UTC).strftime("%Y-%m-%dT%H:%M:%SZ"),
        ),
        launch_configuration=dict(
            type="script", script_configuration=dict(base64_script=script(dispatch))
        ),
    )
    dispatch.status("Requesting Shadeform L40S")
    dispatch.sent = True
    try:
        iid = str(uuid.UUID(shade("/v1/instances/create", key, spec)["id"]))
    except Exception:
        matches = find()
        if len(matches) != 1:
            raise
        iid = str(uuid.UUID(matches[0]["id"]))
    base = "/v1/instances/" + iid
    data = None
    cost = None
    cancelled = False
    try:
        while time.time() < stop - 20:
            if dispatch.cancelled():
                cancelled = True
                break
            row = shade(base + "/info", key)
            guard = row["auto_delete"]
            if (
                row["name"] != name
                or row["id"] != iid
                or row["shade_instance_type"] != route["sku"]
                or row["region"] != route["region"]
                or row["shade_cloud"] is not True
                or row.get("rental_type") not in (None, "on_demand")
                or Decimal(row["hourly_price"]) / 100 != Decimal(str(route["hourly_usd"]))
                or Decimal(guard["spend_threshold"]) != Decimal("0.85")
                or datetime.fromisoformat(
                    guard["date_threshold"].replace("Z", "+00:00")
                ).timestamp()
                > stop
            ):
                raise ValueError("Unexpected allocation")
            cost = row.get("cost_estimate")
            try:
                progress = json.loads(dispatch.read("stage.json", 4096))
            except ClientError as exc:
                if exc.response["ResponseMetadata"]["HTTPStatusCode"] not in (403, 404):
                    raise
                progress = {}
            stage = progress.get("step")
            if stage == "failed" or row["status"] in ("deleted", "deleting", "failed", "error"):
                break
            if stage == "done":
                shade_node.require_isolation(progress.get("isolation"))
                data = dispatch.read("model.tar.gz", verify.MAX_BYTES)
                if hashlib.sha256(data).hexdigest() != progress["sha"]:
                    raise ValueError("Wrong upload")
                break
            label = {
                "boot": "Booting VM",
                "install": "Preparing runtime",
                "weights": "Loading weights",
                "training": "Training and reloading",
            }.get(stage, "Waiting for capacity")
            dispatch.status(label)
            time.sleep(8)
    finally:
        release_shade(find, lambda: shade(base + "/delete", key, {}), iid, name)
    if cancelled:
        raise Cancelled
    if not data or cost is None:
        raise WorkerFailed
    return data, round(float(cost), 6), "Shadeform estimate before deletion"


def run():
    d = Dispatch()
    d.authorize()
    try:
        d.check_window(d.route["runtime_s"])
        data, cost, basis = modal_run(d) if d.provider == "modal" else shade_run(d)
        lora.verified_result(d.job, data, fleet.DEVICES[d.provider])
        d.status(
            "Checkpoint verified",
            "completed",
            True,
            digest=hashlib.sha256(data).hexdigest(),
            compute_usd=cost,
            cost_basis=basis,
        )
    except Unavailable:
        d.status("No matching capacity at quoted rate", "unavailable", True)
    except Cancelled:
        d.status("Cancelled", "stopped", True)
    except WorkerFailed:
        d.status("Worker failed after allocation", "failed", True)
    except Exception:
        if not d.sent:
            d.status("Controller unavailable before GPU request", "unavailable", True)
            return
        d.status("Verify provider before continuing", "unconfirmed")
        raise SystemExit(2) from None
