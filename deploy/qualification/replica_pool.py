"""Temporary transports for one private, fixed-cost AWS-hosted load exercise."""

import base64
import hashlib
import io
import json
import os
import re
import select
import subprocess
import sys
import tarfile
import threading
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack, contextmanager
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path

from botocore.config import Config
from botocore.exceptions import (
    ClientError,
    ConnectionClosedError,
    ConnectTimeoutError,
    EndpointConnectionError,
    ReadTimeoutError,
)

from deploy.aws.cloud import controller, live, ownership
from deploy.qualification import (
    blackout,
    continuation,
    interrupted,
    isolated_switch,
    outage,
    replica,
    shade_node,
    traffic,
    verify,
)

HERE = Path(__file__).parent


def package(files):
    stream = io.BytesIO()
    with tarfile.open(fileobj=stream, mode="w:gz") as tar:
        for name, data in files.items():
            item = tarfile.TarInfo(name)
            item.size = len(data)
            item.mode = 0o600
            tar.addfile(item, io.BytesIO(data))
    return stream.getvalue()


def pull(proc, timeout, pending):
    """Read whole protocol frames under one deadline, including any buffered after logs."""
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        newline = pending.find(b"\n")
        if newline >= 0:
            line = bytes(pending[:newline])
            del pending[: newline + 1]
            if line.startswith(b"FC "):
                return json.loads(line[3:])
            continue
        if len(pending) >= continuation.LIMIT:
            raise ValueError("Modal response frame too large")
        remaining = max(0, end - time.monotonic())
        if not select.select([proc.stdout], [], [], remaining)[0]:
            break
        # Never mix BufferedReader.readline with select. An SDK log and
        # response may arrive together, leaving no readable OS bytes.
        chunk = os.read(proc.stdout.fileno(), min(65536, continuation.LIMIT - len(pending)))
        if not chunk:
            raise live.Unavailable("Modal process ended")
        pending.extend(chunk)
    raise TimeoutError("Modal request deadline")


def emit(proc, query):
    proc.stdin.write(json.dumps(query).encode() + b"\n")
    proc.stdin.flush()


def prepare_modal(folder, creds):
    minimal = dict(
        HOME=str(folder),
        PATH=os.environ["PATH"],
        LANG="C.UTF-8",
        TERM="dumb",
        NO_COLOR="1",
        COLUMNS="240",
        PYTHONUNBUFFERED="1",
    )
    exe = str(folder / "env/bin/python")
    # Modal serializes the class in this interpreter. Its minor version has to
    # match the worker image even on hosts with a different system Python.
    uv = str(folder / "bootstrap/bin/uv")
    bootstrap = str(folder / "bootstrap")
    for command in (
        [sys.executable, "-m", "pip", "install", "-q", "--target", bootstrap, "uv==0.9.18"],
        [uv, "venv", "--managed-python", "--python", "3.12", "--seed", str(folder / "env")],
        [exe, "-c", "import sys;sys.exit(sys.version_info[:2] != (3, 12))"],
        [exe, "-m", "pip", "install", "-q", "modal==1.7.0"],
    ):
        subprocess.run(command, check=True, env=minimal, timeout=150)
    env = dict(minimal, MODAL_TOKEN_ID=creds["token_id"], MODAL_TOKEN_SECRET=creds["token_secret"])
    check = subprocess.run(
        [str(folder / "env/bin/modal"), "token", "info"],
        env=env,
        check=True,
        timeout=40,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
    )
    info = re.sub(r"\x1b\[[0-9;]*[A-Za-z]", "", check.stdout.decode())
    if not re.search(r"(?m)^Workspace:\s+datta\s+\(", info):
        raise ValueError("Unexpected Modal workspace")
    return exe, env


@contextmanager
def modal(folder, setup, summary, cuts=None):
    exe, env = setup
    summary["modal_start"] = time.time()
    with subprocess.Popen(
        [exe, "-u", "replica_modal.py"],
        cwd=folder,
        env=env,
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        bufsize=-1,
    ) as proc:
        try:
            pending = bytearray()
            first = pull(proc, 450 if (folder / "adapter/raw-fit.json").is_file() else 360, pending)
            summary.update(modal_app=first["app_id"], modal_ready=first["ready"])

            if cuts is not None:

                def remove():
                    return stop_app(folder, env, summary)

                cuts["modal"] = remove

            def send(query, timeout):
                try:
                    emit(proc, query)
                    return pull(proc, timeout, pending)
                except (BrokenPipeError, ConnectionResetError) as exc:
                    raise live.Unavailable("Modal disconnected") from exc

            yield send
        finally:
            try:
                if proc.poll() is None:
                    emit(proc, {"drill": "close"})
                    proc.wait(timeout=40)
            except (OSError, subprocess.TimeoutExpired):
                proc.terminate()
                try:
                    proc.wait(10)
                except subprocess.TimeoutExpired:
                    proc.kill()
                    proc.wait(10)
            # A client exit alone does not establish that the provider released the GPU.
            if not summary.get("modal_closed"):
                if "modal_app" in summary:
                    stop_app(folder, env, summary)
                else:
                    summary["modal_closed"] = False


def stop_app(folder, env, summary):
    controller.release_modal(folder, env, summary["modal_app"], "faraday-inference-drill")
    summary.update(modal_closed=True, modal_end=time.time())
    return True


def bootstrap(store, bucket, base, folder, expires):
    def form(name):
        return store.generate_presigned_post(
            Bucket=bucket,
            Key=base + name,
            Fields={"x-amz-server-side-encryption": "AES256"},
            Conditions=[
                {"x-amz-server-side-encryption": "AES256"},
                ["content-length-range", 1, continuation.LIMIT if name == "out" else 8192],
            ],
            ExpiresIn=1500,
        )

    def get(name):
        return store.generate_presigned_url(
            "get_object",
            Params={"Bucket": bucket, "Key": base + name},
            ExpiresIn=1500,
        )

    paired = (
        ("paired_orders.py", "recovered_orders.py", "adapter/paired-input.json")
        if (folder / "adapter/paired-input.json").is_file()
        else ()
    )
    if (folder / "adapter/raw-fit.json").is_file():
        if paired:
            raise ValueError("Choose only one exercise")
        paired = ("raw_worker.py", "adapter/raw-fit.json")
    if (folder / "adapter/live-order.json").is_file():
        if paired:
            raise ValueError("Choose only one exercise")
        paired = ("live_orders.py", "adapter/live-order.json")
    bits = package(
        {
            n: (folder / n).read_bytes()
            for n in (
                "gpu.py",
                "continuation.py",
                "replica.py",
                "worker_proof.py",
                "worker_egress.py",
                verify.CONFIG,
                verify.WEIGHTS,
                *paired,
            )
        }
    )
    store.put_object(
        Bucket=bucket,
        Key=base + "bundle",
        Body=bits,
        IfNoneMatch="*",
        ServerSideEncryption="AES256",
    )
    ctx = dict(
        bundle=get("bundle"),
        sha=hashlib.sha256(bits).hexdigest(),
        read=get("in"),
        write=form("out"),
        progress=form("progress"),
        expires=expires,
    )
    raw = package(
        {
            "replica_shade.py": (HERE / "replica_shade.py").read_bytes(),
            "shade_node.py": (HERE / "shade_node.py").read_bytes(),
            "urls.json": json.dumps(ctx).encode(),
        }
    )
    header = b"""#!/bin/bash
set -euo pipefail
umask 077
d=$(mktemp -d /var/tmp/fc.XXXXXXXX)
cd "$d"
base64 -d <<'PACKAGE' | tar xzf -
"""
    script = (
        header
        + base64.b64encode(raw)
        + b"\nPACKAGE\ntimeout 1350 python3 replica_shade.py > worker.log 2>&1\n"
    )
    return base64.b64encode(script).decode()


def shade_region(plan):
    """A second location is opt-in only for the public fixture. Never change fleet policy."""
    region = plan.get("qualification_region", "desmoines-usa-1")
    if region == "desmoines-usa-1" or (
        plan.get("exercise") == "isolated-switch" and region == "kansascity-usa-1"
    ):
        return region
    raise ValueError("Unapproved qualification region")


@contextmanager
def shade(
    key,
    name,
    folder,
    bucket,
    base,
    summary,
    progress,
    cuts=None,
    *,
    region="desmoines-usa-1",
    on_boot=None,
):
    import boto3

    s3 = boto3.client(
        "s3",
        region_name="us-east-1",
        endpoint_url="https://s3.us-east-1.amazonaws.com",
        config=Config(
            signature_version="s3v4",
            s3={"addressing_style": "virtual"},
            connect_timeout=2,
            read_timeout=3,
            retries={"total_max_attempts": 1},
        ),
    )

    def api(path, body=None):
        return controller.shade("/v1/instances" + path, key, body)

    def listed():
        return [r for r in api("?search=" + name)["instances"] if r["name"] == name]

    def write(query):
        nonce = uuid.uuid4().hex
        s3.put_object(
            Bucket=bucket,
            Key=base + "in",
            ServerSideEncryption="AES256",
            Body=json.dumps(dict(query=query, nonce=nonce)).encode(),
        )
        return nonce

    def read(filename):
        try:
            with s3.get_object(Bucket=bucket, Key=base + filename)["Body"] as f:
                return json.loads(f.read(continuation.LIMIT if filename == "out" else 8193))
        except ClientError as exc:
            if exc.response["ResponseMetadata"]["HTTPStatusCode"] in (403, 404):
                return {}
            raise

    def send(query, timeout):
        deadline = time.monotonic() + timeout
        nonce = write(query)
        while time.monotonic() < deadline:
            msg = read("out")
            if msg.get("nonce") == nonce:
                return msg["result"]
            time.sleep(0.022)
        raise TimeoutError("Shadeform reply overdue")

    route = dict(sku="L40S", region=region, hourly_usd=0.98)
    summary["shade_region"] = route["region"]
    if listed() or not controller.available(api("/types?available=true"), route):
        raise live.Unavailable("No exact capacity at approved price")
    refit = any((folder / "adapter" / f).is_file() for f in ("raw-fit.json", "live-order.json"))
    stop = int(time.time()) + (780 if refit else 1260)
    data = bootstrap(s3, bucket, base, folder, stop)
    write({"drill": "idle"})
    summary["shade_start"] = time.time()
    ceiling = "0.22" if refit else "0.85"
    params = dict(
        name=name,
        cloud="massedcompute",
        shade_cloud=True,
        region=route["region"],
        shade_instance_type="L40S",
        rental_type="on_demand",
        auto_delete=dict(
            spend_threshold=ceiling,
            date_threshold=datetime.fromtimestamp(stop, UTC).strftime("%Y-%m-%dT%H:%M:%SZ"),
        ),
        launch_configuration=dict(type="script", script_configuration=dict(base64_script=data)),
    )
    try:
        iid = str(uuid.UUID(api("/create", params)["id"]))
    except Exception:
        matches = listed()
        if len(matches) != 1:
            raise
        iid = str(uuid.UUID(matches[0]["id"]))
    path = "/" + iid
    summary["shade_id"] = iid

    def remove():
        if summary.get("shade_deleted"):
            return True
        current = listed()
        if any(x["id"] != iid for x in current):
            raise RuntimeError("Unexpected Shadeform identity")
        if current:
            try:
                summary["shade_estimate"] = api(path + "/info").get("cost_estimate")
            finally:
                if not summary.get("shade_requested"):
                    api(path + "/delete", {})
                    summary["shade_requested"] = True
        for _ in range(45):
            if not listed():
                summary.update(shade_deleted=True, shade_end=time.time())
                return True
            time.sleep(2)
        raise RuntimeError("Shadeform termination unconfirmed")

    if cuts is not None:
        cuts["shadeform"] = remove
    try:
        margin = 550
        if refit:
            margin = 310 if on_boot is not None else 470
        while time.time() < stop - margin:
            row = api(path + "/info")
            guard = row["auto_delete"]
            if (
                row["id"] != iid
                or row["name"] != name
                or row["shade_instance_type"] != "L40S"
                or row["region"] != route["region"]
                or row["shade_cloud"] is not True
                or row.get("rental_type") not in (None, "on_demand")
                or row["hourly_price"] != 98
                or Decimal(guard["spend_threshold"]) != Decimal(ceiling)
                or datetime.fromisoformat(
                    guard["date_threshold"].replace("Z", "+00:00")
                ).timestamp()
                > stop
            ):
                raise ValueError("Shadeform price or deadline changed")
            stage = read("progress")
            phase = stage.get("step", "starting")
            progress("shadeform", phase=phase, status=row["status"], region=region)
            if phase == "failed" or row["status"] in ("error", "deleting", "deleted"):
                raise RuntimeError("Shadeform boot failed")
            # An accepted rental can still fail before its bootstrap starts.
            # Overlap startup only after the VM has reported a working mailbox.
            if on_boot is not None and phase in ("install", "weights", "worker", "ready"):
                on_boot()
                on_boot = None
            if phase == "ready":
                shade_node.require_isolation(stage.get("isolation"))
                summary.update(shade_ready=stage)
                yield send
                return
            time.sleep(6)
        raise TimeoutError("Shadeform missed readiness deadline")
    finally:
        remove()


def transport_call(executor, send, query, timeout):
    """Bound the entire exchange including DNS, connect and response-body reads.

    A timeout quarantines this transport for the rest of the exercise. A late
    result from its one in-flight read cannot be returned to a new request.
    """
    if timeout <= 0:
        raise TimeoutError("Deadline reached")
    deadline = time.monotonic() + timeout
    future = executor.submit(send, query, timeout)
    try:
        return future.result(timeout=max(0, deadline - time.monotonic()))
    except (ConnectTimeoutError, ReadTimeoutError, TimeoutError) as exc:
        future.cancel()
        raise TimeoutError("Replica deadline") from exc
    except (EndpointConnectionError, ConnectionClosedError) as exc:
        raise live.Unavailable("Replica disconnected") from exc


def check_runtime(variants, name):
    # G5's default hosting driver cannot start this CUDA 13 training image.
    if (
        len(variants) != 1
        or variants[0].get("ModelName") != name
        or variants[0].get("InitialInstanceCount") != 1
        or variants[0].get("InstanceType") != "ml.g5.4xlarge"
        or variants[0].get("InferenceAmiVersion") != "al2023-ami-sagemaker-inference-gpu-4-1"
    ):
        raise ValueError("Expected one CUDA 13 A10G replica")


@contextmanager
def endpoint(name, watchdog, summary, progress, cuts=None):
    import boto3

    config = Config(connect_timeout=3, read_timeout=6, retries={"total_max_attempts": 1})
    sm = boto3.client("sagemaker", config=config)
    runtime = boto3.client(
        "sagemaker-runtime",
        config=Config(connect_timeout=0.8, read_timeout=2.0, retries={"total_max_attempts": 1}),
    )
    train_runtime = boto3.client(
        "sagemaker-runtime",
        config=Config(connect_timeout=2, read_timeout=46, retries={"total_max_attempts": 1}),
    )
    sf = boto3.client("stepfunctions", config=config)
    if not re.fullmatch(r"fc-load-[0-9]{6}-v[1-9]", name) or not watchdog.endswith(":" + name):
        raise ValueError("Unknown endpoint")
    spec = sm.describe_endpoint_config(EndpointConfigName=name)
    check_runtime(spec["ProductionVariants"], name)
    summary["started"] = time.time()
    summary["guard"] = sf.start_execution(stateMachineArn=watchdog, name=name, input="{}")[
        "executionArn"
    ]
    if sf.describe_execution(executionArn=summary["guard"])["status"] != "RUNNING":
        raise ValueError("Watchdog missing")

    def detail():
        try:
            return sm.describe_endpoint(EndpointName=name)
        except ClientError as exc:
            if (
                exc.response["Error"]["Code"] == "ValidationException"
                and "could not find" in str(exc).lower()
            ):
                return None
            raise

    def send(query, timeout):
        try:
            started = time.monotonic()
            channel = (
                train_runtime
                if query.get("drill") in (continuation.RECIPE, continuation.EPOCH)
                else runtime
            )
            with channel.invoke_endpoint(
                EndpointName=name, Body=json.dumps(query).encode(), ContentType="application/json"
            )["Body"] as response:
                remaining = timeout - (time.monotonic() - started)
                if remaining <= 0:
                    raise TimeoutError("Response too late")
                # The enclosing transport_call bounds the whole operation, including connect.
                return json.load(response)
        except ClientError as exc:
            if (
                exc.response["Error"]["Code"] in ("ValidationError", "ValidationException")
                and (summary.get("aws_deleted") or summary.get("aws_requested"))
                and (not (row := detail()) or row["EndpointStatus"] == "Deleting")
            ):
                raise live.Unavailable("Endpoint removed") from exc
            if exc.response.get("OriginalStatusCode") == 503 or exc.response["Error"]["Code"] in {
                "ServiceUnavailable",
                "ModelNotReadyException",
            }:
                raise live.Unavailable("SageMaker unavailable") from exc
            raise

    try:
        sm.create_endpoint(EndpointName=name, EndpointConfigName=name)

        def ready():
            while time.time() - summary["started"] < 780:
                row = detail()
                if row and row["EndpointStatus"] == "InService":
                    summary.update(aws_ready=time.time())
                    return send
                if row and row["EndpointStatus"] not in ("Creating", "SystemUpdating"):
                    raise RuntimeError("SageMaker startup failed")
                progress("aws", phase="Starting")
                time.sleep(8)
            raise TimeoutError("Startup limit")

        def remove():
            summary["aws_requested"] = True
            retire_endpoint(detail, lambda: sm.delete_endpoint(EndpointName=name), summary)
            return summary["aws_deleted"]

        if cuts is not None:
            cuts["aws"] = remove
        yield ready
    finally:
        if not summary.get("aws_deleted"):
            retire_endpoint(detail, lambda: sm.delete_endpoint(EndpointName=name), summary)


def retire_endpoint(detail, delete, summary):
    """Wait for a deletable state if a peer failed while SageMaker was starting."""
    requested = False
    for _ in range(195):
        row = detail()
        if not row:
            summary.update(aws_deleted=True, aws_end=time.time())
            return
        state = row["EndpointStatus"]
        if not requested and state in ("InService", "Failed", "OutOfService"):
            try:
                delete()
                requested = True
            except ClientError as error:
                if error.response["Error"]["Code"] not in (
                    "ValidationException",
                    "ThrottlingException",
                ):
                    raise
        time.sleep(4)
    # Leave the independent state machine armed. No success receipt until absent.
    summary["aws_deleted"] = False


def provider_blackout(send, cuts, progress):
    """Partition both lanes at the isolated coordinator. Never change provider networking."""
    _, truth = outage.identity()
    policy = live.Requirements(
        replica.ADAPTER, replica.FIXTURE, 16, 96, 90, 3, 1000, synthetic=True
    )
    rows = []
    for name, rate in outage.RATES.items():
        row, _ = traffic.calibrate(name, send, truth, rate, outage.OVERHEAD)
        rows.append(row)
        progress("calibrated", provider=name, correct=row.correct, p95=row.p95_ms)
    pool = live.ConcurrentPool(policy, rows, limit=4)
    ranking = [row.provider for row in pool.rank()]
    blocked = {p: threading.Event() for p in cuts}

    def isolate(p):
        blocked[p].set()

    def exchange(p, key, unit, remaining):
        if blocked[p].is_set():
            raise live.Unavailable
        reply = send(p, key, unit, remaining)
        if blocked[p].is_set():
            raise live.Unavailable
        return reply

    def release(p):
        if blocked[p].is_set():
            raise live.Unavailable
        return cuts[p]()

    progress("blackout", providers=ranking)
    report = blackout.run(
        pool,
        exchange,
        traffic.valid,
        {p: lambda p=p: release(p) for p in cuts},
        isolate,
        lambda p: blocked[p].clear(),
        seconds=60,
        clients=4,
        attempt_s=3,
        ttl=12,
        drain_s=200,
    )
    if report["retried"] != 2 or report["released"] != sorted(cuts):
        raise RuntimeError("Missing failover or shutdown confirmation")
    return dict(
        report,
        ranking=ranking,
        kind="coordinator_partition",
        synthetic_only=True,
        calibration=[
            dict(
                provider=r.provider,
                sku=r.device,
                correct=r.correct,
                unsafe=r.unsafe,
                p95_ms=r.p95_ms,
            )
            for r in rows
        ],
    )


def exercise(folder, plan, secret, progress, write):
    """The caller already holds the full ceiling and a unique, conditional run claim."""
    name = plan["name"]
    # Pack the application worker policy from the checked-out revision, never
    # the user input or a downloaded helper. The staged copy is also in the
    # immutable AWS image. The other providers get these exact bytes.
    policy = HERE.parents[1] / "src/faraday_compute/worker_egress.py"
    if not (folder / "worker_egress.py").is_file():
        (folder / "worker_egress.py").write_bytes(policy.read_bytes())
    summary = {}
    try:
        progress("dependencies")
        setup = prepare_modal(folder, secret("modal-datta-deploy"))
        key = secret("shadeform")["key"]
        cuts = (
            {}
            if plan.get("exercise")
            in ("allocation-loss", "training-loss", "provider-blackout", "isolated-switch")
            else None
        )
        with ExitStack() as stack:
            progress("armed")
            region = shade_region(plan)
            ready = None

            def start_endpoint():
                nonlocal ready
                if ready is not None:
                    raise RuntimeError("Duplicate primary")
                ready = stack.enter_context(endpoint(name, plan["guard"], summary, progress, cuts))

            delayed = plan.get("exercise") == "isolated-switch"
            if not delayed:
                start_endpoint()
            shade_send = stack.enter_context(
                shade(
                    key,
                    name,
                    folder,
                    plan["bucket"],
                    plan["prefix"],
                    summary,
                    progress,
                    cuts,
                    region=region,
                    on_boot=start_endpoint if delayed else None,
                )
            )
            if ready is None:
                raise RuntimeError("No confirmed standby boot")
            aws_send = ready()
            progress("modal")
            modal_send = stack.enter_context(modal(folder, setup, summary, cuts))
            transports = dict(aws=aws_send, modal=modal_send, shadeform=shade_send)
            io_pool = stack.enter_context(ThreadPoolExecutor(max_workers=len(transports)))

            def call(provider, query, timeout):
                if (
                    time.time() - summary["started"] > 1340
                    or time.time() - summary["shade_start"] > 1210
                ):
                    raise TimeoutError("Shutdown margin reached")
                flag = {
                    "aws": "aws_deleted",
                    "modal": "modal_closed",
                    "shadeform": "shade_deleted",
                }[provider]
                reply = live.checked_exchange(
                    lambda: summary.get(flag) is True,
                    transport_call,
                    io_pool,
                    transports[provider],
                    query,
                    timeout,
                )
                if reply.get("unavailable") is True:
                    raise live.Unavailable(provider)
                return reply

            def send(provider, key, indices, timeout):
                return call(provider, dict(id=key, indices=list(indices)), timeout)

            def kill(provider):
                return call(provider, {"drill": "terminate"}, 20)

            if plan.get("exercise") == "provider-blackout":
                record = provider_blackout(send, cuts, progress)
                write("blackout.json", record)
                summary.update(
                    result=record, ranking=record["ranking"], faults=record["blocked_cleanup"]
                )
            elif cuts is None:
                record = traffic.run(send, kill, outage.RATES, progress)
                write("traffic.json", record)
                summary["result"] = traffic.verify(record)
                summary.update(ranking=record["ranking"], faults=record["faults"])
            else:
                import boto3

                store = boto3.client("s3", config=Config(retries={"total_max_attempts": 1}))
                args = store, plan["bucket"], plan["prefix"]

                def persist(step, obj):
                    return outage.commit(*args, step, obj)

                def reload(step, digest):
                    return outage.restore(*args, step, digest)

                def destroy(provider):
                    return cuts[provider]()

                def train(provider, query):
                    return call(provider, query, 50)

                if plan.get("exercise") == "isolated-switch":
                    claims = ownership.Registry(boto3.client("dynamodb"), plan["registry"])
                    record = isolated_switch.run(
                        name, summary, call, cuts, claims, persist, reload, progress, write
                    )
                    record["ranking"] = ["aws", *record["ranked"]]
                    summary.update(
                        result=record,
                        ranking=record["ranking"],
                        faults=["aws-worker", record["ranked"][0] + "-worker"],
                    )
                elif plan.get("exercise") == "training-loss":
                    record = interrupted.run(
                        train, destroy, persist, reload, plan["prices"], progress, write
                    )
                    write("training.json", record)
                    summary.update(ranking=record["ranking"], faults=record["interruptions"])
                    summary["result"] = interrupted.verify(record, reload)
                else:
                    record = outage.run(send, train, destroy, persist, reload, progress)
                    write("traffic.json", record)
                    summary.update(ranking=record["ranking"], faults=record["failures"])
                    summary["result"] = outage.verify(record, reload)
            progress("shutting_down", ranking=record["ranking"])
    finally:
        write("shutdown.json", summary)
    if not all(summary.get(k) for k in ("aws_deleted", "modal_closed", "shade_deleted")):
        raise RuntimeError("Confirm cleanup")
    return summary
