"""Private subprocess for the optional Apple GPU example. Requires the MLX environment."""

import gc
import math
import os
import random
import signal
from pathlib import Path
from time import perf_counter

import mlx.core as mx
import mlx.nn as nn
import mlx.optimizers as optim
from mlx.utils import tree_flatten
from mlx_lm.tuner.trainer import default_loss
from mlx_lm.tuner.utils import linear_to_lora_layers
from mlx_lm.utils import load_model
from transformers import AutoTokenizer

from ..mlx_batch import generate_local
from .recipe import (
    LIMIT_SECONDS,
    PIN,
    RECIPE,
    STEPS,
    Prediction,
    Progress,
    Report,
    digest,
    examples,
    snapshot,
)

ADAPTER = Path("adapter.safetensors")


def progress(phase, completed=0):
    point = Progress(phase=phase, completed=completed)
    path = Path("progress.tmp")
    path.write_text(point.model_dump_json())
    path.replace("progress.json")


def load():
    model, _ = load_model(snapshot(), lazy=True, strict=True, trust_remote_code=False)
    if model.model_type != "qwen3":
        raise ValueError("Unexpected model")
    model.set_dtype(mx.float16)
    nn.quantize(
        model,
        bits=4,
        group_size=64,
        class_predicate=lambda name, layer: (
            name.startswith("model.layers.") and isinstance(layer, nn.Linear)
        ),
    )
    tensors = [v for _, v in tree_flatten(model.parameters())]
    limit = min(mx.device_info()["max_recommended_working_set_size"] // 3, 5 * 1024**3)
    if sum(v.nbytes for v in tensors) >= limit:
        raise ValueError("Insufficient GPU memory")
    model.eval()
    for tensor in tensors:
        mx.eval(tensor)
    mx.synchronize()
    return model


def attach(model):
    model.freeze()
    linear_to_lora_layers(
        model,
        RECIPE["layers"],
        {
            "rank": RECIPE["rank"],
            "scale": RECIPE["scale"],
            "dropout": 0.0,
            "keys": RECIPE["projections"],
        },
    )
    params = dict(tree_flatten(model.trainable_parameters()))
    if len(params) != RECIPE["layers"] * 4 or any("lora_" not in name for name in params):
        raise ValueError("Unexpected trainable layers")
    return params


def encode(tokenizer, prompt, label):
    chat = tokenizer.apply_chat_template(
        [{"role": "user", "content": prompt}],
        tokenize=False,
        add_generation_prompt=True,
        enable_thinking=False,
    )
    prefix = tokenizer.encode(chat, add_special_tokens=False)
    target = tokenizer.encode(label, add_special_tokens=False) + [
        tokenizer.convert_tokens_to_ids("<|im_end|>")
    ]
    if len(prefix + target) >= 128:
        raise ValueError("Unexpected training example")
    return prefix, target


def fit(model, tokenizer):
    progress("training")
    start = perf_counter()
    rng = random.Random(RECIPE["seed"])
    attach(model)
    optimizer = optim.AdamW(learning_rate=RECIPE["learning_rate"])
    model.train()
    loss_grad = nn.value_and_grad(model, default_loss)
    items = [encode(tokenizer, p, a) for p, a in examples()]
    batch = RECIPE["batch"]
    steps = 0
    for _ in range(RECIPE["epochs"]):
        rng.shuffle(items)
        for offset in range(0, len(items), batch):
            chosen = items[offset : offset + batch]
            size = max(len(x) + len(y) for x, y in chosen)
            data = mx.array(
                [x + y + [tokenizer.pad_token_id] * (size - len(x) - len(y)) for x, y in chosen]
            )
            lengths = mx.array([[len(x), len(x) + len(y) - 1] for x, y in chosen])
            (loss, ntoks), grad = loss_grad(model, data, lengths)
            optimizer.update(model, grad)
            mx.eval(model.parameters(), optimizer.state, loss, ntoks)
            if not math.isfinite(loss.item()) or ntoks.item() != sum(len(y) for _, y in chosen):
                raise ValueError("Check training loss or completion mask")
            steps += 1
            if steps % 2 == 0:
                progress("training", steps)
    if steps != STEPS:
        raise ValueError("Incomplete training")
    mx.save_safetensors(str(ADAPTER), dict(tree_flatten(model.trainable_parameters())))
    return round(perf_counter() - start, 3)


def measure(phase, model, tokenizer):
    progress(phase)
    model.eval()
    answers = []
    for prompt, _ in examples(audit=True):
        result = generate_local(
            model,
            tokenizer,
            [[{"role": "user", "content": prompt}]],
            allowed_answers=[("hold", "release")],
            max_tokens=12,
            batch_size=1,
            prefill_size=1,
            cache_step=32,
        )
        item = result.rows[0]
        valid = item.finish == "stop" and item.text in ("hold", "release")
        answers.append(
            Prediction(
                label=item.text if valid else "invalid", ms=round(1000 * result.elapsed_seconds, 2)
            )
        )
        progress(phase, len(answers))
    return answers


def run():
    os.umask(0o077)
    signal.alarm(LIMIT_SECONDS)
    if not mx.metal.is_available() or mx.default_device().type != mx.gpu:
        raise RuntimeError("Metal required")
    mx.set_cache_limit(512 * 1024**2)
    tokenizer = AutoTokenizer.from_pretrained(
        str(snapshot()), trust_remote_code=False, local_files_only=True
    )
    # Seed before loading the model. Initialization also consumes the MLX RNG.
    mx.random.seed(RECIPE["seed"])
    model = load()
    seconds = fit(model, tokenizer)
    del model
    gc.collect()
    mx.clear_cache()
    # Compare the adapter we can actually export, loaded on a fresh copy of the base.
    progress("baseline")
    model = load()
    baseline = measure("baseline", model, tokenizer)
    progress("checking")
    params = attach(model)
    weights = mx.load(str(ADAPTER))
    if weights.keys() != params.keys():
        raise ValueError("Incomplete adapter")
    model.load_weights(list(weights.items()), strict=False)
    mx.eval(model.parameters())
    if not all(
        mx.array_equal(weights[k], v).item() for k, v in tree_flatten(model.trainable_parameters())
    ):
        raise ValueError("Adapter failed to reload")
    report = Report(
        recipe_sha256=PIN,
        adapter_sha256=digest(ADAPTER.read_bytes()),
        train_seconds=seconds,
        baseline=baseline,
        tuned=measure("checking", model, tokenizer),
    )
    Path("report.json").write_text(report.model_dump_json())


if __name__ == "__main__":
    # A hard operator crash must not allow an overlapping optimizer after restart.
    if os.environ.get("LOCAL_LORA_RECIPE") != PIN:
        raise RuntimeError("Update the worker to match the operator")
    lease = int(os.environ["LOCAL_LORA_LEASE"])
    if not os.path.samestat(os.fstat(lease), Path("../gpu.lock").stat()):
        raise RuntimeError("Missing operator GPU lease")
    os.set_inheritable(lease, False)
    run()
