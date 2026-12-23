"""Train two synthetic-only adapters in one isolated Modal process."""

import sys

import modal
from replica_modal import image

app = modal.App("faraday-orders-training")


@app.function(
    image=image.add_local_file("order_fit.py", "/opt/qual/order_fit.py", copy=True).run_commands(
        "chmod 0444 /opt/qual/order_fit.py"
    ),
    gpu="L4",
    cpu=4,
    memory=24576,
    max_containers=1,
    min_containers=0,
    timeout=750,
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
        [sys.executable, "-u", "/opt/qual/order_fit.py"],
        input=payload,
        env=env,
        timeout=720,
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

        lines = re.findall(rb'order_fit.py", line ([0-9]+)', proc.stderr)
        kind = next((k for k in kinds if k.encode() in proc.stderr), "Evaluation failed")
        raise RuntimeError(kind + " step " + (lines[-1].decode() if lines else "unknown"))
    # Keep results on the Modal stream. A single large return switches to a
    # blob upload, which is deliberately unreachable with egress blocked.
    import hashlib

    yield hashlib.sha256(proc.stdout).digest()
    for offset in range(0, len(proc.stdout), 262144):
        yield proc.stdout[offset : offset + 262144]


if __name__ == "__main__":
    from order_fit import receive

    with app.run():
        print("APP " + app.app_id, flush=True)
        result = receive(iter(evaluate.remote_gen(sys.stdin.buffer.read(1_000_000))))
        print("RECEIPT " + result.decode().strip(), flush=True)
