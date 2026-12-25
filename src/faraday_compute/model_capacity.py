"""Size new SageMaker profiles from the actual reviewed snapshot.

A planning estimate for dense BF16 weights. This never selects a more expensive
GPU, changes a signed profile or treats a memory estimate as a placement test.
"""

from pathlib import Path
from typing import get_args

from .managed_files import require_model_files
from .managed_sagemaker_models import SageMakerInstance
from .model_snapshot import inspect_model
from .serving_devices import SHARDED_HOSTS

GIB = 1024**3
# Per-device memory. Training is single-device. Only reviewed serving pools can split layers.
# https://docs.aws.amazon.com/ec2/latest/instancetypes/ac.html
_MEMORY_GIB = {"g5": 22, "g6": 22, "g6e": 44, "p5": 80, "g7e": 96}


def gib(size: int) -> int:
    return (size + GIB - 1) // GIB


def snapshot_capacity(snapshot: dict, *, hosting: bool = False) -> dict:
    """Plan for the input, merged output, adapter, compressed copy and workspace."""
    size = snapshot["bytes"]
    weights = sum(v["bytes"] for k, v in snapshot["files"].items() if k.endswith(".safetensors"))
    if not 0 < weights <= size:
        raise ValueError("Expected a complete, nonempty model snapshot")
    # Leave space for the adapter, tokenizer, metrics and archive overhead.
    output = max(4, gib(size + (size + 3) // 4) + 1)
    volume = max(30, gib(size) + (0 if hosting else 2 * output) + 8)
    if volume > 500:
        raise ValueError(
            f"This snapshot needs an estimated {volume} GiB. "
            "Choose a larger storage backend before approving the run."
        )
    # Include runtime and attention headroom. KV cache, long sequences, optimizer
    # state and a reward model may require additional memory on the actual recipe.
    memory = gib(weights) + max(4, gib((weights + 4) // 5))
    choices = [
        name
        for name in get_args(SageMakerInstance)
        if (hosting or name not in SHARDED_HOSTS)
        and _MEMORY_GIB[name.split(".")[1]] * SHARDED_HOSTS.get(name, 1) >= memory
    ]
    if hosting:
        # Staging is an uncompressed prefix. No merged training archive is produced.
        return {
            "snapshot_sha256": snapshot["sha256"],
            "snapshot_bytes": size,
            "weights_bytes": weights,
            "estimated_device_gib": memory,
            "candidate_instances": choices,
            "gpus_per_instance": {name: SHARDED_HOSTS.get(name, 1) for name in choices},
            "storage": {"volume_gib": volume, "format": "S3Prefix"},
            "basis": "Hosting only. Verify BF16 placement per card before packing.",
        }
    return {
        "snapshot_sha256": snapshot["sha256"],
        "snapshot_bytes": size,
        "weights_bytes": weights,
        "estimated_device_gib": memory,
        "candidate_instances": choices,
        "storage": {
            "volume_gib": volume,
            "max_artifact_bytes": output * GIB,
            "use_training_archive": output > 4,
        },
        "basis": "One GPU, dense BF16. Verify runtime, context and batch before launch.",
    }


def plan_model(source: Path, *, hosting: bool = False) -> dict:
    require_model_files(source, aws=True, role="source")
    return snapshot_capacity(inspect_model(source), hosting=hosting)
