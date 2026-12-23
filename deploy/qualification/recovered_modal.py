"""One bounded Modal evaluation of the operator-verified, public qualification artifacts."""

import json
import sys

import modal
from replica_modal import image

app = modal.App("faraday-orders-recheck")


@app.function(
    image=image.add_local_file(
        "recovered_orders.py", "/opt/qual/recovered_orders.py", copy=True
    ).run_commands("chmod 0444 /opt/qual/recovered_orders.py"),
    gpu="L4",
    cpu=4,
    memory=24576,
    max_containers=1,
    min_containers=0,
    timeout=300,
    scaledown_window=2,
    retries=0,
    block_network=True,
    serialized=True,
)
def evaluate(states):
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
        [sys.executable, "-u", "/opt/qual/recovered_orders.py"],
        input=json.dumps(states, allow_nan=False).encode(),
        env=env,
        timeout=280,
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
        raise RuntimeError(
            next((k for k in kinds if k.encode() in proc.stderr), "Evaluation failed")
        )
    return json.loads(proc.stdout)


if __name__ == "__main__":
    with app.run():
        print("APP " + app.app_id, flush=True)
        result = evaluate.remote(json.load(sys.stdin))
        print("RECEIPT " + json.dumps(result, allow_nan=False), flush=True)
