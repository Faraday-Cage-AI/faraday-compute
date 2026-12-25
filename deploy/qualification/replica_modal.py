"""One private, ephemeral Modal replica for the synthetic exercise."""

import json
import sys
from pathlib import Path

import modal

app = modal.App("faraday-inference-drill")
image = (
    modal.Image.debian_slim(python_version="3.12")
    .pip_install("torch==2.14.1", index_url="https://download.pytorch.org/whl/cu130")
    .pip_install("transformers==5.26.0", "peft==0.22.0", "accelerate==1.16.0")
    .add_local_file("gpu.py", "/opt/qual/gpu.py", copy=True)
    .run_commands(
        'cd /opt/qual && python -c "from huggingface_hub import snapshot_download; '
        "from pathlib import Path; import gpu, shutil; "
        "snapshot_download(repo_id=gpu.MODEL,revision=gpu.REVISION,local_dir='model',"
        "allow_patterns=['*.json','*.txt','*.safetensors','LICENSE','README.md'],token=False); "
        "shutil.rmtree('model/.cache',ignore_errors=True); "
        "gpu.base_identity(Path('model'))\" && rm -rf /root/.cache/huggingface"
    )
    .add_local_file("continuation.py", "/opt/qual/continuation.py", copy=True)
    .add_local_file("replica.py", "/opt/qual/replica.py", copy=True)
    .add_local_file("paired_orders.py", "/opt/qual/paired_orders.py", copy=True)
    .add_local_file("recovered_orders.py", "/opt/qual/recovered_orders.py", copy=True)
    .add_local_file("worker_egress.py", "/opt/qual/worker_egress.py", copy=True)
    .add_local_file("worker_proof.py", "/opt/qual/worker_proof.py", copy=True)
    .add_local_dir("adapter", "/opt/qual/adapter", copy=True)
    .run_commands("chmod -R a+rX /opt/qual")
    .env({"FARADAY_QUALIFY_ISOLATION": "1"})
)


refit = (Path(__file__).resolve().parent / "adapter/raw-fit.json").is_file()
if refit:
    image = image.add_local_file(
        "raw_worker.py", "/opt/qual/raw_worker.py", copy=True
    ).run_commands("chmod a+r /opt/qual/raw_worker.py")


live_orders = (Path(__file__).resolve().parent / "adapter/live-order.json").is_file()
if live_orders:
    image = image.add_local_file(
        "live_orders.py", "/opt/qual/live_orders.py", copy=True
    ).run_commands("chmod a+r /opt/qual/live_orders.py")


@app.cls(
    image=image,
    gpu="L4",
    cpu=4,
    memory=24576,
    timeout=360 if refit else 180,
    retries=0,
    max_containers=1,
    min_containers=0,
    scaledown_window=95 if refit or live_orders else 260,
    block_network=True,
    serialized=True,
)
class Serve:
    @modal.enter()
    def enter(self):
        import sys

        sys.path.insert(0, "/opt/qual")
        from replica import Replica

        self.worker = Replica("/opt/qual/model")

    @modal.method()
    def infer(self, query):
        if query == {"drill": "ready"}:
            return self.worker.ready
        return self.worker.request(query)


def emit(result):
    print("FC " + json.dumps(result), flush=True)


if __name__ == "__main__":
    with app.run():
        remote = Serve()
        emit(dict(app_id=app.app_id, ready=remote.infer.remote({"drill": "ready"})))
        for line in sys.stdin:
            query = json.loads(line)
            if query == {"drill": "close"}:
                break
            emit(remote.infer.remote(query))
