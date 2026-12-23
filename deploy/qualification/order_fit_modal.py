"""Train or verify synthetic-only adapters in one isolated Modal process."""

import sys

import modal
from replica_modal import image

app = modal.App("faraday-orders-training")
# Set both the independent worker limit and the inner subprocess deadline.
CONTINUATION = sys.argv[1:] == ["--continue-orders"]
CHECK_MERGED = sys.argv[1:] == ["--check-merged"]
LIMIT = 180 if CHECK_MERGED else 420 if CONTINUATION else 750
WORKER = "order_serving_check.py" if CHECK_MERGED else "order_fit.py"
if CHECK_MERGED:
    # This staged directory contains tracked Python sources only.
    image = (
        image.pip_install(
            "fastapi==0.165.1",
            "pydantic==2.14.4",
            "psycopg[binary]==3.3.10",
            "psycopg-pool==3.3.4",
            "PyYAML==6.0.4",
            "httpx==0.29.0",
        )
        .add_local_dir("faraday_compute", "/opt/qual/faraday_compute", copy=True)
        .add_local_file("order_portable.py", "/opt/qual/order_portable.py", copy=True)
        .run_commands("chmod -R a+rX /opt/qual/faraday_compute /opt/qual/order_portable.py")
    )


@app.function(
    image=image.add_local_file(WORKER, "/opt/qual/" + WORKER, copy=True).run_commands(
        "chmod 0444 /opt/qual/" + WORKER
    ),
    gpu="L4",
    cpu=4,
    memory=24576,
    max_containers=1,
    min_containers=0,
    timeout=LIMIT,
    scaledown_window=2,
    # Modal generator functions reject even an explicit zero retry count.
    block_network=True,
    serialized=True,
)
def evaluate(payload):
    import os
    import subprocess
    import sys

    # Keep provider metadata out of the CUDA process, including its standard streams.
    env = {
        k: os.environ[k]
        for k in (
            "PATH",
            "CUDA_HOME",
            "CUDA_VISIBLE_DEVICES",
            "LANG",
            "LD_LIBRARY_PATH",
            "NVIDIA_VISIBLE_DEVICES",
        )
        if k in os.environ
    }
    env.update(
        HOME="/tmp",
        HF_HUB_OFFLINE="1",
        HF_HUB_DISABLE_TELEMETRY="1",
        DO_NOT_TRACK="1",
        USE_HUB_KERNELS="0",
        TOKENIZERS_PARALLELISM="false",
    )
    proc = subprocess.run(
        [sys.executable, "-u", "/opt/qual/" + WORKER],
        input=payload,
        env=env,
        timeout=LIMIT - (10 if CHECK_MERGED else 30),
        capture_output=True,
    )
    if proc.returncode:
        # Do not return private paths, credentials, input tensors, or traceback content.
        kinds = (
            "ValueError",
            "RuntimeError",
            "KeyError",
            "PermissionError",
            "OutOfMemoryError",
            "ImportError",
        )
        import re

        lines = re.findall(rb'order_(?:fit|serving_check)\.py", line ([0-9]+)', proc.stderr)
        kind = next((k for k in kinds if k.encode() in proc.stderr), "Evaluation failed")
        raise RuntimeError(kind + " step " + (lines[-1].decode() if lines else "unknown"))
    # Keep results on the Modal stream. A single large return switches to a
    # blob upload, which is deliberately unreachable with egress blocked.
    import hashlib

    yield hashlib.sha256(proc.stdout).digest()
    for offset in range(0, len(proc.stdout), 262144):
        yield proc.stdout[offset : offset + 262144]


if __name__ == "__main__":
    import hashlib

    from order_fit import BOUNDARY_SHA, INPUT_SHA, receive

    data = sys.stdin.buffer.read(1_000_000)
    if CHECK_MERGED:
        from order_serving_check import FIXTURE

        expected = FIXTURE
    else:
        expected = BOUNDARY_SHA if CONTINUATION else INPUT_SHA
    if hashlib.sha256(data).hexdigest() != expected:
        raise ValueError("Wrong dataset for selected run")

    with app.run():
        print("APP " + app.app_id, flush=True)
        result = receive(iter(evaluate.remote_gen(data)))
        print("RECEIPT " + result.decode().strip(), flush=True)
