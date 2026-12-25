"""Pinned, single-tenant order inference for the recovered-checkpoint benchmark.

Only the controller can provision the projection and panel. A read can select
one batch of synthetic orders, never send text, select weights or train.
"""

import base64
import json
import math
import re
import sys
from pathlib import Path

if __package__:
    from . import gpu, recovered_orders, replica
else:
    import gpu
    import recovered_orders
    import replica

COMMON = 2612242300
SEEDS = {"modal": 2612242307, "shadeform": 2612242308}
WIDTH = recovered_orders.WIDTH
COUNT = recovered_orders.COUNT
VIEWS = ("raw", "balance")
FILE = "paired-input.json"


def panels(provider):
    return {
        "matched": recovered_orders.fresh(seed=COMMON),
        "private": recovered_orders.fresh(seed=SEEDS[provider]),
    }


def indices(query):
    if (
        type(query) is not dict
        or set(query) != {"id", "indices", "panel", "view", "binding"}
        or query["panel"] not in ("matched", "private")
        or query["view"] not in VIEWS
        or not isinstance(query["binding"], str)
        or not re.fullmatch("[0-9a-f]{64}", query["binding"])
        or not isinstance(query["id"], str)
        or not re.fullmatch("[0-9a-f]{32}", query["id"])
        or type(query["indices"]) is not list
        or len(query["indices"]) != WIDTH
        or any(type(i) is not int or i < 0 or i >= COUNT for i in query["indices"])
        or query["indices"][0] % WIDTH
        or query["indices"] != list(range(query["indices"][0], query["indices"][0] + WIDTH))
    ):
        raise ValueError("Expected exactly one fixture batch")
    return query["indices"]


def projection_inputs(provider, saved, tensors):
    """One sibling per GPU. Never forward the optimizer, parent or peer weights."""
    return dict(
        provider=provider,
        original=saved["aws"]["before"],
        updated=saved[provider]["after"],
        tensors=[base64.b64encode(t).decode("ascii") for t in tensors[provider]],
    )


def decode(config):
    if (
        not isinstance(config, dict)
        or set(config) != {"provider", "original", "updated", "tensors"}
        or config["provider"] not in SEEDS
        or not all(
            isinstance(config[k], str) and re.fullmatch("[0-9a-f]{64}", config[k])
            for k in ("original", "updated")
        )
        or config["original"] == config["updated"]
        or not isinstance(config["tensors"], list)
        or len(config["tensors"]) != 2
    ):
        raise ValueError("Invalid tenant projection")
    parts = [base64.b64decode(value, validate=True) for value in config["tensors"]]
    if [len(t) for t in parts] != [81920, 32768] or recovered_orders.ck.digest(
        b"".join(parts)
    ) != config["updated"]:
        raise ValueError("Projection digest mismatch")
    return parts


def evaluate(rows, view, predict):
    decisions, times = [], []
    for start in range(0, len(rows), WIDTH):
        labels, elapsed = predict([r[view] for r in rows[start : start + WIDTH]])
        decisions.extend(labels)
        times.append(elapsed)
    return dict(labels=decisions, batch_ms=times)


def serve(config_path, net, token, device, evidence, dev, test):
    """Keep the verified step-eight projection resident until worker termination."""
    config = json.loads(Path(config_path).read_bytes())
    parts = decode(config)
    provider = config["provider"]
    if device != {"modal": "NVIDIA L4", "shadeform": "NVIDIA L40S"}[provider] or not evidence:
        raise RuntimeError("Unexpected worker")
    datasets = panels(provider)
    fixture = gpu.digest(datasets)
    binding = gpu.digest([provider, fixture, config["updated"]])
    predict, _ = replica.inference_kernels(net, token, [])
    warm = [r["prompt"] for r in dev[:WIDTH]]
    predict(warm)
    # Original and candidate use identical prompts, order, kernel and hardware.
    original = {view: evaluate(datasets["matched"], view, predict) for view in VIEWS}
    with recovered_orders.projection(net, parts, config["original"]):
        predict(warm)
        historical = evaluate(test, "prompt", predict)
        identity = dict(
            binding=binding,
            checkpoint=config["updated"],
            adapter=replica.ADAPTER,
            fixture=fixture,
            gpu=device,
            isolation=evidence,
        )
        print(
            "FC "
            + json.dumps(
                dict(**identity, original=original, historical=historical), allow_nan=False
            ),
            flush=True,
        )
        for line in sys.stdin:
            query = json.loads(line)
            positions = indices(query)
            if query["binding"] != binding:
                raise RuntimeError("Wrong workspace")
            rows = [datasets[query["panel"]][i] for i in positions]
            result, ms = predict([r[query["view"]] for r in rows])
            if not math.isfinite(ms) or ms <= 0:
                raise RuntimeError("Invalid GPU timing")
            response = dict(
                **identity,
                id=query["id"],
                inputs=gpu.digest([r["id"] for r in rows]),
                view=query["view"],
                answers=result,
                ms=ms,
            )
            print("FC " + json.dumps(response, allow_nan=False), flush=True)
