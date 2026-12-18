"""Deploy one pinned synthetic batch worker from a trusted cloud runner (Modal 1.7)."""

import json
import os
import re
import subprocess
import time

import modal

# Operator configuration contains no keys. Neither the request nor the registry
# can change the command, GPU shape, maximum time or approved ticket at runtime.
raw = os.environ["FARADAY_BATCH"]
cfg = json.loads(raw)
if not (
    set(cfg) == {"job_id", "image", "timeout", "region", "profile", "operation", "expires", "sku"}
    and re.fullmatch(r"[a-z0-9][a-z0-9./_-]{1,205}@sha256:[0-9a-f]{64}", cfg["image"])
    and cfg["operation"] in ("inference", "train")
    and cfg["sku"] in ("A10G", "L4", "L40S", "A100", "H100", "H200", "B200")
    and re.fullmatch(r"[a-zA-Z0-9_.-]{1,96}", cfg["profile"])
    and re.fullmatch("[0-9a-f]{32}", cfg["job_id"])
    and type(cfg["timeout"]) is int
    and 60 <= cfg["timeout"] <= 3600
    and type(cfg["expires"]) is int
):
    raise ValueError("Expected a bounded worker release")
app = modal.App("faraday-batch")
settings = [modal.Secret.from_dict({"FARADAY_BATCH": raw})]
calls = modal.Dict.from_name("faraday-batch-calls", create_if_missing=True)
api = modal.Image.debian_slim(python_version="3.12").pip_install("fastapi[standard]==0.165.1")
worker = modal.Image.from_registry(cfg["image"])


@app.function(
    image=worker,
    secrets=settings,
    gpu=cfg["sku"],
    region=cfg["region"],
    min_containers=0,
    max_containers=1,
    scaledown_window=2,
    block_network=True,
    restrict_modal_access=True,
    retries=0,
    timeout=cfg["timeout"],
    startup_timeout=cfg["timeout"],
)
def execute(deadline: int):
    # A delayed or rescheduled invocation cannot start a second full work window.
    left = min(cfg["timeout"], deadline - int(time.time()))
    if left <= 0:
        return "stopped"
    env = {**os.environ, "FARADAY_OPERATION": cfg["operation"], "FARADAY_PROFILE": cfg["profile"]}
    try:
        result = subprocess.run(
            ["/opt/faraday/run"],
            check=False,
            timeout=left,
            env=env,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
    except subprocess.TimeoutExpired:
        return "stopped"
    return "completed" if result.returncode == 0 else "failed"


def handle(data):
    if data == {"action": "health"}:
        return dict(service="faraday-batch", **cfg)
    key = data["job_id"]
    if key != cfg["job_id"]:
        raise ValueError("Unknown job")
    if data.get("action") == "start":
        now = int(time.time())
        deadline = data["deadline"]
        fields = ("image", "profile", "operation", "timeout")
        if (
            type(deadline) is not int
            or not now < deadline <= now + cfg["timeout"]
            or now >= cfg["expires"]
            or any(data[k] != cfg[k] for k in fields)
        ):
            raise ValueError("Expired or changed job")
        # Modal's atomic insert also guards against a network retry at the proxy.
        if calls.put(key, "pending", skip_if_exists=True):
            task = execute.spawn(deadline)
            calls[key] = task.object_id
        handle = calls[key]
        if handle == "pending":
            raise ValueError("Unconfirmed job")
        return dict(id=handle)
    handle = data["id"]
    if handle == "pending" or calls.get(key) != handle:
        raise ValueError("Wrong call")
    task = modal.FunctionCall.from_id(handle)
    if data["action"] == "stop":
        task.cancel(terminate_containers=True)
        return dict(id=handle, state="stopping")
    if data["action"] != "status":
        raise ValueError("Unknown action")
    try:
        state = task.get(timeout=0)
    except TimeoutError:
        state = "running"
    return dict(id=handle, state=state)


@app.function(
    image=api,
    secrets=settings,
    min_containers=0,
    max_containers=1,
    scaledown_window=5,
    retries=0,
    timeout=15,
)
@modal.fastapi_endpoint(method="POST", requires_proxy_auth=True)
def control(data: dict):
    from fastapi import HTTPException

    try:
        return handle(data)
    except (KeyError, TypeError, ValueError):
        raise HTTPException(409, "Check the reviewed job and its status.") from None
    except Exception:
        raise HTTPException(503, "Provider status unavailable.") from None
