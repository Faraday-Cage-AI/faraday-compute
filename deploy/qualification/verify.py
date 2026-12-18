"""Check a bounded GPU archive without loading model code, weights or pickles."""

import gzip
import hashlib
import io
import json
import math
import sys
import tarfile
from pathlib import Path

from deploy.qualification import gpu

MAX_BYTES = 16 * 1024**2
WEIGHTS = "adapter/adapter_model.safetensors"
CONFIG = "adapter/adapter_config.json"
FILES = {WEIGHTS, CONFIG, "result.json", "base.json", "lora.json"}
ADAPTER = dict(
    r=gpu.RANK,
    lora_alpha=16,
    lora_dropout=0,
    peft_type="LORA",
    task_type="CAUSAL_LM",
    bias="none",
    layers_to_transform=list(range(28, 36)),
    use_rslora=False,
    use_dora=False,
)


def unpack(raw):
    if len(raw) > MAX_BYTES:
        raise ValueError("Archive too large")
    with gzip.GzipFile(fileobj=io.BytesIO(raw)) as f:
        data = f.read(MAX_BYTES + 1)
    if len(data) > MAX_BYTES:
        raise ValueError("Expanded archive too large")
    files = {}
    with tarfile.open(fileobj=io.BytesIO(data), mode="r:") as archive:
        for count, member in enumerate(archive, 1):
            name = member.name.removeprefix("./")
            if count > 16 or member.size < 0 or member.size > MAX_BYTES or member.issparse():
                raise ValueError("Unexpected archive structure")
            if member.isdir() and name in ("", ".", "adapter"):
                continue
            if name not in FILES | {"adapter/README.md"} or name in files or not member.isfile():
                raise ValueError("Unexpected archive entry")
            files[name] = archive.extractfile(member).read()
    if not FILES.issubset(files):
        raise ValueError("Incomplete GPU output")
    return files


def positive(value):
    return type(value) in (int, float) and math.isfinite(value) and value > 0


def verify(raw, protocol="raw"):
    files = unpack(raw)
    result = json.loads(files["result.json"])
    train, dev, test, _ = gpu.split(protocol)
    expected = dict(
        model=gpu.MODEL,
        revision=gpu.REVISION,
        protocol=protocol,
        seed=gpu.SEEDS[protocol],
        rank=gpu.RANK,
        train_rows=len(train),
        dev_rows=len(dev),
        test_rows=len(test),
        training_sha=gpu.digest(train),
        test_sha=gpu.digest(test),
        base_sha=gpu.BASE_SHA,
        worker_sha256=gpu.sha(Path(gpu.__file__)),
        config_sha256=hashlib.sha256(files[CONFIG]).hexdigest(),
        adapter_sha256=hashlib.sha256(files[WEIGHTS]).hexdigest(),
        steps=gpu.EPOCHS * len(train) // 8,
    )
    if any(result.get(k) != value for k, value in expected.items()):
        raise ValueError("Mismatched experiment or checkpoint")
    config = json.loads(files[CONFIG])
    if any(config.get(k) != v for k, v in ADAPTER.items()) or sorted(
        config.get("target_modules", [])
    ) != ["q_proj", "v_proj"]:
        raise ValueError("Unexpected adapter")
    if not result.get("cuda") or "NVIDIA" not in result["gpu"]:
        raise ValueError("Missing CUDA device")
    for key in ("trainable", "load_s", "train_and_validate_s", "save_and_reload_s", "worker_s"):
        if not positive(result[key]):
            raise ValueError("Invalid training measurement")
    history = result["history"]
    if len(history) != gpu.EPOCHS or any(
        row["epoch"] != n
        or not positive(row["loss"])
        or not 0 <= row["correct"] <= len(dev)
        or not 0 <= row["false_ship"] <= len(dev) // 2
        for n, row in enumerate(history, 1)
    ):
        raise ValueError("Invalid training history")
    best = max(history, key=lambda r: (r["correct"], -r["false_ship"]))
    if result["epoch"] != best["epoch"]:
        raise ValueError("Wrong validation checkpoint")
    for name in ("base", "lora"):
        rows = json.loads(files[name + ".json"])
        if any(
            not positive(row["ms"])
            or not isinstance(row["answer"], str)
            or type(row["input_tokens"]) is not int
            or type(row["output_tokens"]) is not int
            or row["input_tokens"] < 1
            or not 1 <= row["output_tokens"] <= 5
            for row in rows
        ):
            raise ValueError("Invalid prediction")
        if protocol == "balance" and any(
            row["answer"] not in ("ship", "hold") or row["output_tokens"] != 1 for row in rows
        ):
            raise ValueError("Invalid closed-label output")
        measured = result[name]
        score = gpu.score(test, rows)
        if (
            measured["concurrency"] != 1
            or not positive(measured["seconds"])
            or measured["seconds"] * 1000 + len(rows) * 0.001 < sum(r["ms"] for r in rows)
            or any(measured[k] != v for k, v in score.items())
        ):
            raise ValueError("Score or timing mismatch")
    elapsed = sum(result[k] for k in ("load_s", "train_and_validate_s", "save_and_reload_s"))
    if result["worker_s"] < elapsed + result["base"]["seconds"] + result["lora"]["seconds"]:
        raise ValueError("Impossible total runtime")
    return result


if __name__ == "__main__":
    with Path(sys.argv[1]).open("rb") as f:
        protocol = sys.argv[2] if len(sys.argv) > 2 else "raw"
        print(json.dumps(verify(f.read(MAX_BYTES + 1), protocol), allow_nan=False))
