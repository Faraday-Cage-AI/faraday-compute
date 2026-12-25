"""Bounded, real-time order classifier. No staged questions, results or training labels."""

import json
import math
import re
import sys
import time

FILE = "live-order.json"
SHA = re.compile("[a-f0-9]{64}")
FORM = re.compile(
    r"Order ([0-9]{1,9}) \| Reserved ([0-9]{1,9}) \| Stock ([0-9]{1,9})\n"
    r"Balance ([+-][0-9]{1,10}) \| Sign (plus|zero|minus)\nQA [A-Z]"
)


def valid(text):
    match = FORM.fullmatch(text) if type(text) is str else None
    if not match:
        return False
    order, reserved, stock = map(int, match.groups()[:3])
    balance = stock - reserved - order
    sign = "minus" if balance < 0 else "plus" if balance > 0 else "zero"
    return match[4] == f"{balance:+d}" and match[5] == sign


def inventory_views(text):
    """Encode the observed facts and two threshold views for this classifier.

    Keep QA and the shortage/exact/surplus relation. In the derived features
    only, project the balance to one unit either side of the stock threshold
    to avoid digit-dependent errors. Never replace the actual order or label.
    """
    if not valid(text):
        raise ValueError("Invalid inventory facts")
    match = FORM.fullmatch(text)
    order, reserved, stock = map(int, match.groups()[:3])
    balance = stock - reserved - order
    delta = (balance > 0) - (balance < 0)
    views = [text]
    for base in (100, 500):
        offset = min(base + reserved % 211, 999999999 - order - delta)
        views.append(
            f"Order {order} | Reserved {offset} | Stock {order + offset + delta}\n"
            f"Balance {delta:+d} | Sign {match[5]}\nQA {text[-1]}"
        )
    return views


def combine(predictions):
    if (
        not predictions
        or len(predictions) % 3
        or any(p not in ("ship", "hold") for p in predictions)
    ):
        raise ValueError("Invalid prediction group")
    return [
        a if a in (b, c) else b
        for a, b, c in zip(predictions[::3], predictions[1::3], predictions[2::3], strict=True)
    ]


def checked(query, binding):
    if (
        not isinstance(query, dict)
        or set(query) != {"id", "binding", "orders"}
        or query["binding"] != binding
        or not isinstance(query["id"], str)
        or not re.fullmatch("[0-9a-f]{32}", query["id"])
        or type(query["orders"]) is not list
        or not 1 <= len(query["orders"]) <= 8
        or not all(valid(text) for text in query["orders"])
    ):
        raise ValueError("Unrecognized live order batch")
    return query["orders"]


def manifest(folder, gpu):
    plan = json.loads((folder / FILE).read_bytes())
    if (
        set(plan) != {"scope", "sha", "config"}
        or not all(isinstance(v, str) and SHA.fullmatch(v) for v in plan.values())
        or gpu.sha(folder / "adapter_model.safetensors") != plan["sha"]
        or gpu.sha(folder / "adapter_config.json") != plan["config"]
        or (folder / "raw-fit.json").exists()
        or (folder / "paired-input.json").exists()
    ):
        raise ValueError("Unverified order session")
    return plan


def serve(plan, net, token, proof):
    import gpu
    import torch

    binding = gpu.digest(plan)
    labels = ("ship", "hold")
    tokens = [token.encode(label, add_special_tokens=False) for label in labels]
    if any(len(x) != 1 for x in tokens) or tokens[0] == tokens[1]:
        raise ValueError("Expected two different answer tokens")
    choices = torch.tensor([x[0] for x in tokens], device="cuda")
    pad = token.pad_token_id
    ready = dict(
        gpu=torch.cuda.get_device_name(0),
        sha=plan["sha"],
        binding=binding,
        isolation=proof,
        mode="live-orders",
    )
    print("FC " + json.dumps(ready), flush=True)
    with torch.inference_mode():
        for line in sys.stdin:
            query = json.loads(line)
            batch = checked(query, binding)
            start = time.monotonic()
            rows = [
                token.apply_chat_template(
                    [{"role": "user", "content": text}],
                    tokenize=True,
                    add_generation_prompt=True,
                    return_dict=False,
                    enable_thinking=False,
                )
                for order in batch
                for text in inventory_views(order)
            ]
            length = max(map(len, rows))
            x = torch.tensor([[pad] * (length - len(r)) + r for r in rows], device="cuda")
            scores = (
                net(input_ids=x, attention_mask=x.ne(pad).long(), use_cache=False, logits_to_keep=1)
                .logits[:, -1, :]
                .index_select(1, choices)
                .float()
            )
            if not torch.isfinite(scores).all():
                raise ValueError("Invalid model scores")
            predictions = [labels[k] for k in scores.argmax(dim=1).tolist()]
            elapsed = (time.monotonic() - start) * 1000
            if not math.isfinite(elapsed) or elapsed <= 0:
                raise ValueError("Invalid classifier timing")
            reply = dict(
                id=query["id"],
                binding=binding,
                inputs=gpu.digest(batch),
                answers=combine(predictions),
                original=predictions[::3],
                tokens=[sum(map(len, rows[i : i + 3])) for i in range(0, len(rows), 3)],
                ms=elapsed,
            )
            print("FC " + json.dumps(reply, allow_nan=False), flush=True)
