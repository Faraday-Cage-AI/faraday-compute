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
    timeout=1000,
    scaledown_window=2,
    retries=0,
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
        timeout=970,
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
    return proc.stdout


if __name__ == "__main__":
    with app.run():
        print("APP " + app.app_id, flush=True)
        result = evaluate.remote(sys.stdin.buffer.read(1_000_000))
        print("RECEIPT " + result.decode().strip(), flush=True)
