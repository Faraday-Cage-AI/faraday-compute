"""Outbound-only, fixed mailbox for synthetic data on a disposable VM."""

import hashlib
import io
import json
import os
import subprocess
import sys
import tarfile
import time
import urllib.request
from pathlib import Path

from shade_node import NoRedirect, command, upload


def download(url, limit):
    with urllib.request.build_opener(NoRedirect).open(url, timeout=10) as response:
        data = response.read(limit + 1)
    if len(data) > limit:
        raise ValueError("Too large")
    return data


def serve_worker():
    from replica import Replica

    worker = Replica(Path("model").resolve())
    print(json.dumps(worker.ready), flush=True)
    for line in sys.stdin:
        print(json.dumps(worker.request(json.loads(line))), flush=True)


def run():
    ctx = json.loads(Path("urls.json").read_bytes())
    Path("urls.json").unlink()

    def report(step, **details):
        upload(ctx["progress"], json.dumps(dict(step=step, **details)).encode())

    stage = "bootstrap"
    try:
        report(stage)
        pkg = download(ctx["bundle"], 8 * 1024**2)
        if hashlib.sha256(pkg).hexdigest() != ctx["sha"]:
            raise ValueError("Mismatched bundle")
        with tarfile.open(fileobj=io.BytesIO(pkg), mode="r:gz") as files:
            Path("adapter").mkdir()
            for k in (
                "gpu.py",
                "replica.py",
                "adapter/adapter_config.json",
                "adapter/adapter_model.safetensors",
            ):
                item = files.getmember(k)
                if not item.isfile() or item.size > 6 * 1024**2:
                    raise ValueError("Bad member")
                Path(k).write_bytes(files.extractfile(item).read())
        driver = int(
            command(["nvidia-smi", "--query-gpu=driver_version", "--format=csv,noheader"])
            .strip()
            .split(".")[0]
        )
        if driver < 570:
            raise ValueError("Driver")
        cu = "cu130" if driver >= 580 else "cu128"
        stage = "install"
        report(stage, driver=driver)
        command(["python3", "-m", "pip", "install", "-q", "--target", "tool", "uv==0.9.18"])
        uv = "tool/bin/uv"
        command([uv, "venv", "--python", "3.12", "env"])
        install = [uv, "pip", "install", "--python", "env/bin/python"]
        command(
            [*install, "torch==2.14.1", "--index-url", "https://download.pytorch.org/whl/" + cu],
            timeout=350,
        )
        command([*install, "transformers==5.26.0", "peft==0.22.0", "accelerate==1.16.0"])
        stage = "weights"
        report(stage)
        command(
            [
                "env/bin/python",
                "-c",
                (
                    "from huggingface_hub import snapshot_download;import gpu,shutil;"
                    "snapshot_download(repo_id=gpu.MODEL,revision=gpu.REVISION,token=False,"
                    "local_dir='model',allow_patterns=['*.json','*.txt','*.safetensors',"
                    "'LICENSE','README.md']);shutil.rmtree('model/.cache',ignore_errors=True);"
                    "gpu.base_identity(gpu.Path('model'))"
                ),
            ],
            timeout=330,
        )
        stage = "worker"
        report(stage)
        env = {
            k: v
            for k, v in os.environ.items()
            if k in ("PATH", "CUDA_HOME", "LD_LIBRARY_PATH", "NVIDIA_VISIBLE_DEVICES", "LANG")
        }
        with subprocess.Popen(
            ["env/bin/python", "-u", "replica_shade.py", "serve"],
            env=env,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
        ) as child:
            ready = json.loads(child.stdout.readline())
            report("ready", **ready)
            last = None
            stage = "serve"
            while time.time() < ctx["expires"]:
                try:
                    message = json.loads(download(ctx["read"], 4096))
                except (OSError, TimeoutError):
                    time.sleep(0.15)
                    continue
                if message["nonce"] == last:
                    time.sleep(0.035)
                    continue
                last = message["nonce"]
                query = message["query"]
                if query == {"drill": "close"}:
                    break
                if query == {"drill": "idle"}:
                    continue
                child.stdin.write(json.dumps(query).encode() + b"\n")
                child.stdin.flush()
                reply = json.loads(child.stdout.readline())
                upload(ctx["write"], json.dumps(dict(nonce=last, result=reply)).encode())
            child.stdin.close()
            child.wait(timeout=15)
    except Exception as exc:
        report("failed", stage=stage, kind=type(exc).__name__)
        raise


if __name__ == "__main__":
    if sys.argv[1:] == ["serve"]:
        serve_worker()
    else:
        run()
