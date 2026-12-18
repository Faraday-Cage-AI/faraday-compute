"""Ephemeral, synthetic-only Shadeform VM. No cloud credentials or customer inputs."""

import hashlib
import io
import json
import os
import subprocess
import tarfile
import urllib.request
import uuid
from pathlib import Path


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args):
        return None


def upload(form, data):
    boundary = uuid.uuid4().hex
    body = []
    for k, v in form["fields"].items():
        body.append(
            (f'--{boundary}\r\nContent-Disposition: form-data; name="{k}"\r\n\r\n{v}\r\n').encode()
        )
    body.extend(
        [
            (
                f'--{boundary}\r\nContent-Disposition: form-data; name="file"; '
                'filename="result"\r\nContent-Type: application/octet-stream\r\n\r\n'
            ).encode(),
            data,
            f"\r\n--{boundary}--\r\n".encode(),
        ]
    )
    req = urllib.request.Request(
        form["url"],
        data=b"".join(body),
        headers={"Content-Type": "multipart/form-data; boundary=" + boundary},
    )
    with urllib.request.build_opener(NoRedirect).open(req, timeout=20) as res:
        if res.status not in (200, 201, 204):
            raise ValueError("Upload failed")


def command(args, timeout=180, env=None):
    return subprocess.run(
        args, check=True, timeout=timeout, env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT
    ).stdout.decode()


def run():
    inputs = json.loads(Path("uploads.json").read_bytes())
    Path("uploads.json").unlink()

    def stage(value, **kw):
        upload(inputs["progress"], json.dumps(dict(step=value, **kw)).encode())

    try:
        stage("boot")
        if hashlib.sha256(Path("gpu.py").read_bytes()).hexdigest() != inputs["worker"]:
            raise ValueError("Unreviewed worker")
        driver = int(
            command(["nvidia-smi", "--query-gpu=driver_version", "--format=csv,noheader"])
            .strip()
            .split(".")[0]
        )
        if driver < 570:
            raise ValueError("Unsupported GPU driver")
        cu = "cu130" if driver >= 580 else "cu128"
        command(["python3", "-m", "pip", "install", "--target", "tool", "uv==0.9.18"])
        uv = "tool/bin/uv"
        command([uv, "venv", "--python", "3.12", "env"])
        stage("install")
        install = [uv, "pip", "install", "--python", "env/bin/python"]
        command(
            [*install, "torch==2.14.1", "--index-url", "https://download.pytorch.org/whl/" + cu],
            timeout=350,
        )
        command([*install, "transformers==5.26.0", "peft==0.22.0", "accelerate==1.16.0"])
        stage("weights")
        command(
            [
                "env/bin/python",
                "-c",
                (
                    "from huggingface_hub import snapshot_download;import gpu,shutil;"
                    "snapshot_download(repo_id=gpu.MODEL,revision=gpu.REVISION,token=False,"
                    "local_dir='model',allow_patterns=['*.json','*.txt','*.safetensors','LICENSE','README.md']);"
                    "shutil.rmtree('model/.cache',ignore_errors=True);gpu.base_identity(gpu.Path('model'))"
                ),
            ],
            timeout=300,
        )
        stage("training")
        safe = {
            "PATH",
            "LD_LIBRARY_PATH",
            "CUDA_VISIBLE_DEVICES",
            "NVIDIA_VISIBLE_DEVICES",
            "CUDA_HOME",
            "LANG",
        }
        env = {k: v for k, v in os.environ.items() if k in safe}
        env.update(
            HOME=str(Path.cwd()),
            MODEL_DIR=str(Path("model").resolve()),
            ORDER_PROTOCOL="balance",
            RESULT_DIR=str(Path("output").resolve()),
            HF_HUB_OFFLINE="1",
            HF_HUB_DISABLE_TELEMETRY="1",
            USE_HUB_KERNELS="0",
            DO_NOT_TRACK="1",
        )
        command(["env/bin/python", "-I", "gpu.py"], timeout=480, env=env)
        stream = io.BytesIO()
        with tarfile.open(fileobj=stream, mode="w:gz") as tar:
            for name in (
                "result.json",
                "base.json",
                "lora.json",
                "adapter/adapter_config.json",
                "adapter/adapter_model.safetensors",
            ):
                tar.add("output/" + name, arcname=name, recursive=False)
        data = stream.getvalue()
        upload(inputs["artifact"], data)
        stage("done", sha=hashlib.sha256(data).hexdigest())
    except Exception:
        stage("failed")
        raise


if __name__ == "__main__":
    run()
