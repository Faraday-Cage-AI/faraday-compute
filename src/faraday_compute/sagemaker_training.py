"""Run the reviewed training contract without credentials or outbound connections."""

import json
import os
import sys
from pathlib import Path

from .connectors import strict_json
from .managed_files import read_file
from .source_data import sha


def load_config(path=Path("/opt/ml/input/data/control/training.json")):
    raw = read_file(path)
    if sha(raw) != os.environ.get("FARADAY_TRAINING_CONFIG_SHA256"):
        raise ValueError("Training configuration does not match the reviewed job")
    config = strict_json(raw.decode())
    expected = {
        "base_model_path": "/opt/ml/input/data/model",
        "dataset_path": "/opt/ml/input/data/data/train.jsonl",
        "output_path": "/opt/ml/model/run",
    }
    if any(config.get(k) != v for k, v in expected.items()):
        raise ValueError("Training paths must use the fixed isolated AWS channels")
    if config.get("method") in {"grpo_env", "sft_env"}:
        if (
            config.get("workflow_protocol") != "harbor-json-v1"
            or config.get("enable_thinking") is not False
        ):
            raise ValueError("Workflow training requires the reviewed Harbor JSON contract")
    elif config.get("method") not in {"sft", "dpo", "reward", "grpo"}:
        raise ValueError("This managed AWS worker does not support the requested method")
    if config.get("method") == "grpo" and config.get("reward_model_path") != (
        "/opt/ml/input/data/reward"
    ):
        raise ValueError("RL requires the verified reward channel")
    if not config.get("artifact_binding"):
        raise ValueError("Training requires its authorized artifact binding")
    return config


def main():
    from .isolated_worker import reject_aws_credentials
    from .model_snapshot import plain_path
    from .worker_cache import prepare_worker_cache
    from .worker_egress import lock_egress

    reject_aws_credentials()
    config = load_config()
    output = plain_path(Path(config["output_path"]))
    output.mkdir(mode=0o700, exist_ok=False)
    if os.geteuid() == 0:
        os.chown(output, 10000, 10000)
        os.chmod(output.parent, 0o755)
    prepare_worker_cache()
    proof = lock_egress()
    print(json.dumps({"worker_socket_restriction": proof}), file=sys.stderr, flush=True)
    import torch

    if not torch.cuda.is_available() or torch.cuda.device_count() != 1:
        raise RuntimeError("Managed AWS training requires exactly one CUDA GPU")
    from .training import train

    result = train(config)
    print(
        json.dumps(
            {
                "managed_training_complete": True,
                "gpu": torch.cuda.get_device_name(0),
                "workflow_counts": result.get("workflow_counts"),
                "artifact_sha256": result["artifact_sha256"],
                "model_sha256": result["model_sha256"],
            }
        ),
        flush=True,
    )


if __name__ == "__main__":
    main()
