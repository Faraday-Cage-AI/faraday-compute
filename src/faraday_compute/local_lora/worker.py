"""Private subprocess for the optional Apple GPU example. Requires the MLX environment."""

import gc
import math
import os
import random
import signal
from io import BytesIO
from pathlib import Path
from time import perf_counter

import mlx.core as mx
import mlx.nn as nn
import mlx.optimizers as optim
from mlx.utils import tree_flatten
from mlx_lm.tuner.trainer import default_loss
from mlx_lm.tuner.utils import linear_to_lora_layers
from mlx_lm.utils import load_model
from pydantic import TypeAdapter
from transformers import AutoTokenizer

from ..compute_policy import require_local_compute
from ..managed_files import read_file
from ..mlx_batch import generate_local
from ..source_data import encode as canonical
from .prediction import DEADLINE, Answers, InferenceInput, PairedInput, PairedOutput, WorkerOutput
from .recipe import (
    LIMIT_SECONDS,
    RECIPE,
    Prediction,
    Progress,
    Report,
    digest,
    examples,
    snapshot,
)
from .reviewed import MAX_LABEL, Batch, Choice, ReviewedReport
from .runs import MAX_ADAPTER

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
    if len(prefix + target) >= 512:
        raise ValueError("Unexpected training example")
    return prefix, target


def fit(model, tokenizer, training, recipe):
    require_local_compute()
    progress("training")
    start = perf_counter()
    rng = random.Random(RECIPE["seed"])
    attach(model)
    optimizer = optim.AdamW(learning_rate=RECIPE["learning_rate"])
    model.train()
    loss_grad = nn.value_and_grad(model, default_loss)
    items = [encode(tokenizer, p, a) for p, a in training]
    batch = RECIPE["batch"]
    steps = 0
    for _ in range(recipe["epochs"]):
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
    if steps != recipe["steps"]:
        raise ValueError("Incomplete training")
    mx.save_safetensors(str(ADAPTER), dict(tree_flatten(model.trainable_parameters())))
    return round(perf_counter() - start, 3)


def generate(model, tokenizer, prompt, labels, max_tokens, *, indexed=True):
    result = generate_local(
        model,
        tokenizer,
        [[{"role": "user", "content": prompt}]],
        allowed_answers=[labels],
        max_tokens=max_tokens,
        batch_size=1,
        prefill_size=1,
        cache_step=32,
    )
    item = result.rows[0]
    valid = item.finish == "stop" and item.text in labels
    ms = round(1000 * result.elapsed_seconds, 2)
    if indexed:
        return Choice(index=labels.index(item.text) if valid else None, ms=ms)
    return Prediction(label=item.text if valid else "invalid", ms=ms)


def predict_batch(model, tokenizer, batch):
    # Completion times include waiting within a pass. They are not single-request latencies.
    labels = batch.labels
    # Bound the largest padded prefill on longer inputs. Each request is isolated.
    longest = max(len(prompt.encode()) for prompt in batch.prompts)
    width = 32 if longest <= 128 else 16 if longest <= 256 else 8
    result = generate_local(
        model,
        tokenizer,
        [[{"role": "user", "content": prompt}] for prompt in batch.prompts],
        allowed_answers=[labels] * len(batch.prompts),
        max_tokens=MAX_LABEL + 1,
        batch_size=width,
        prefill_size=width,
        cache_step=32,
        direct_labels=True,
    )
    return [
        Choice(
            index=labels.index(item.text)
            if item.finish == "stop" and item.text in labels
            else None,
            ms=round(seconds * 1000, 2),
        )
        for item, seconds in zip(result.rows, result.completion_seconds, strict=True)
    ]


def measure(phase, model, tokenizer, batch, max_tokens):
    progress(phase)
    model.eval()
    answers = []
    labels = batch.labels if batch else ("hold", "release")
    prompts = batch.prompts if batch else [prompt for prompt, _ in examples(audit=True)]
    for prompt in prompts:
        answers.append(
            generate(model, tokenizer, prompt, labels, max_tokens, indexed=batch is not None)
        )
        progress(phase, len(answers))
    return answers


def reload_adapter(model, *, data=None, params=None):
    if params is None:
        params = attach(model)
    weights = (
        mx.load(BytesIO(data), format="safetensors") if data is not None else mx.load(str(ADAPTER))
    )
    if weights.keys() != params.keys() or any(
        weights[k].shape != v.shape or weights[k].dtype != v.dtype for k, v in params.items()
    ):
        raise ValueError("Incomplete adapter")
    model.load_weights(list(weights.items()), strict=False)
    mx.eval(model.parameters())
    if not all(
        mx.array_equal(weights[k], v).item() for k, v in tree_flatten(model.trainable_parameters())
    ):
        raise ValueError("Adapter failed to reload")
    model.eval()
    return params


def checked_adapter(path, expected):
    data = read_file(path, MAX_ADAPTER)
    if digest(data) != expected:
        raise RuntimeError("Adapter mismatch")
    return data


def infer(model, tokenizer, batch):
    data = checked_adapter(ADAPTER, batch.adapter_sha256)
    prior = None
    if isinstance(batch, PairedInput):
        # Open only the verified sibling of this run and load the exact bytes we checked.
        path = Path.cwd().parent / batch.earlier.run_id.hex / ADAPTER
        prior_data = checked_adapter(path, batch.earlier.adapter_sha256)
        prior = InferenceInput(
            evaluate=True,
            adapter_sha256=batch.earlier.adapter_sha256,
            labels=batch.earlier.labels,
            prompts=getattr(batch.earlier, "prompts", batch.prompts),
        )

    def compare(inputs):
        if inputs.evaluate or len(inputs.prompts) > 1:
            return predict_batch(model, tokenizer, inputs)
        return [generate(model, tokenizer, inputs.prompts[0], inputs.labels, MAX_LABEL + 1)]

    def pairs(base, tuned):
        return [Answers(base=x, tuned=y) for x, y in zip(base, tuned, strict=True)]

    # Finish every base pass before attaching LoRA. Share one only when both
    # the vocabulary and the actual model inputs are identical.
    base = compare(batch)
    if prior:
        prior_base = (
            base
            if prior.labels == batch.labels and prior.prompts == batch.prompts
            else compare(prior)
        )
    params = reload_adapter(model, data=data)
    latest = pairs(base, compare(batch))
    if not prior:
        return WorkerOutput(predictions=latest)
    # Replace every LoRA tensor on the same frozen model, never stack adapters.
    reload_adapter(model, data=prior_data, params=params)
    return PairedOutput(predictions=latest, earlier=pairs(prior_base, compare(prior)))


def run(batch, recipe, output=None):
    os.umask(0o077)
    require_local_compute()
    signal.alarm(DEADLINE if output else LIMIT_SECONDS)
    if not mx.metal.is_available() or mx.default_device().type != mx.gpu:
        raise RuntimeError("Metal required")
    mx.set_cache_limit(512 * 1024**2)
    tokenizer = AutoTokenizer.from_pretrained(
        str(snapshot()), trust_remote_code=False, local_files_only=True
    )
    # Seed before loading the model. Initialization also consumes the MLX RNG.
    mx.random.seed(RECIPE["seed"])
    model = load()
    if output is not None:
        answers = infer(model, tokenizer, batch)
        with os.fdopen(int(output), "w") as target:
            target.write(answers.model_dump_json())
        return
    if batch:
        batch = batch.for_model()
    seconds = fit(model, tokenizer, batch.training if batch else examples(), recipe)
    del model
    gc.collect()
    mx.clear_cache()
    # Compare the adapter we can actually export, loaded on a fresh copy of the base.
    progress("baseline")
    model = load()
    # Use the approved raw recipe. Never parse the formatted inputs again as
    # original rows while constructing an additions index.
    max_tokens = recipe["max_tokens"] if batch else 12
    baseline = measure("baseline", model, tokenizer, batch, max_tokens)
    progress("checking")
    reload_adapter(model)
    report_type = ReviewedReport if batch else Report
    report = report_type(
        recipe_sha256=digest(canonical(recipe)),
        adapter_sha256=digest(ADAPTER.read_bytes()),
        train_seconds=seconds,
        baseline=baseline,
        tuned=measure("checking", model, tokenizer, batch, max_tokens),
    )
    Path("report.json").write_text(report.model_dump_json())


if __name__ == "__main__":
    # A hard operator crash must not allow an overlapping optimizer after restart.
    payload = None
    output = os.environ.get("LOCAL_LORA_OUTPUT_FD")
    if fd := os.environ.get("LOCAL_LORA_BATCH_FD"):
        with os.fdopen(int(fd), "rb") as stream:
            schema = TypeAdapter(PairedInput | InferenceInput) if output else TypeAdapter(Batch)
            payload = schema.validate_json(stream.read(1024 * 1024))
    recipe = payload.model_dump(mode="json") if output else payload.recipe() if payload else RECIPE
    if os.environ.get("LOCAL_LORA_RECIPE") != digest(canonical(recipe)):
        raise RuntimeError("Update the worker to match the operator")
    lease = int(os.environ["LOCAL_LORA_LEASE"])
    root = Path("../../..") if payload else Path("..")
    if not os.path.samestat(os.fstat(lease), (root / "gpu.lock").stat()):
        raise RuntimeError("Missing operator GPU lease")
    os.set_inheritable(lease, False)
    run(payload, recipe, output)
