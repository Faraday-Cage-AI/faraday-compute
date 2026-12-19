"""Private, one-call Modal job. The caller owns the budget hold and artifact storage."""

import hashlib
import io
import os
import subprocess
import sys
import tarfile
import tempfile
from pathlib import Path

import modal

from deploy.qualification import gpu, verify

app = modal.App("faraday-qualification")
image = (
    modal.Image.debian_slim(python_version="3.12")
    .pip_install("torch==2.14.1", index_url="https://download.pytorch.org/whl/cu130")
    .pip_install("transformers==5.26.0", "peft==0.22.0", "accelerate==1.16.0")
    .add_local_file(Path(gpu.__file__), "/opt/qual/gpu.py", copy=True)
    .run_commands(
        'cd /opt/qual && python -c "from huggingface_hub import snapshot_download; '
        "from pathlib import Path; import gpu, shutil; "
        "snapshot_download(repo_id=gpu.MODEL,revision=gpu.REVISION,local_dir='model',"
        "allow_patterns=['*.json','*.txt','*.safetensors','LICENSE','README.md'],token=False); "
        "shutil.rmtree('model/.cache',ignore_errors=True); "
        "gpu.base_identity(Path('model'))\" && rm -rf /root/.cache/huggingface"
    )
)


@app.function(
    image=image,
    gpu="L4",
    cpu=4,
    memory=24576,
    timeout=1100,
    retries=0,
    min_containers=0,
    max_containers=1,
    scaledown_window=2,
    block_network=True,
    serialized=True,
)
def worker(protocol, code_sha):
    script = Path("/opt/qual/gpu.py")
    if (
        protocol not in ("raw", "balance")
        or hashlib.sha256(script.read_bytes()).hexdigest() != code_sha
    ):
        raise ValueError("Wrong worker inputs")
    allowed = {
        "PATH",
        "LD_LIBRARY_PATH",
        "CUDA_VISIBLE_DEVICES",
        "NVIDIA_VISIBLE_DEVICES",
        "CUDA_HOME",
        "LANG",
    }
    env = {k: v for k, v in os.environ.items() if k in allowed}
    with tempfile.TemporaryDirectory() as directory:
        env.update(
            MODEL_DIR="/opt/qual/model",
            RESULT_DIR=directory,
            HOME="/tmp",
            HF_HUB_OFFLINE="1",
            HF_HUB_DISABLE_TELEMETRY="1",
            USE_HUB_KERNELS="0",
            DO_NOT_TRACK="1",
            ORDER_PROTOCOL=protocol,
        )
        subprocess.run([sys.executable, str(script)], env=env, check=True, timeout=1050)
        stream = io.BytesIO()
        with tarfile.open(mode="w:gz", fileobj=stream) as tar:
            for name in (
                "result.json",
                "base.json",
                "lora.json",
                "adapter/adapter_config.json",
                "adapter/adapter_model.safetensors",
            ):
                tar.add(Path(directory) / name, arcname=name, recursive=False)
    # A single large return value would need a separate object-store connection.
    data = stream.getvalue()
    yield hashlib.sha256(data).digest()
    for offset in range(0, len(data), 262144):
        yield data[offset : offset + 262144]


def receive(pieces):
    expected = next(pieces)
    output = bytearray()
    for part in pieces:
        if (
            not isinstance(part, bytes)
            or not 0 < len(part) <= 262144
            or len(output) + len(part) > verify.MAX_BYTES
        ):
            raise ValueError("Unexpected checkpoint chunk")
        output.extend(part)
    if not output or hashlib.sha256(output).digest() != expected:
        raise ValueError("Checkpoint transfer failed")
    return bytes(output)


def run_once(protocol, *, on_start=None):
    if protocol not in gpu.SEEDS:
        raise ValueError("Unknown protocol")
    with app.run():
        if on_start is not None:
            on_start(app.app_id)
        chunks = worker.remote_gen(protocol, gpu.sha(Path(gpu.__file__)))
        raw = receive(iter(chunks))
    return raw, verify.verify(raw, protocol)
