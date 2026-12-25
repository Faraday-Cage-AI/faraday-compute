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
                for text in batch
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
            answers = [labels[k] for k in scores.argmax(dim=1).tolist()]
            elapsed = (time.monotonic() - start) * 1000
            if not math.isfinite(elapsed) or elapsed <= 0:
                raise ValueError("Invalid classifier timing")
            reply = dict(
                id=query["id"],
                binding=binding,
                inputs=gpu.digest(batch),
                answers=answers,
                tokens=list(map(len, rows)),
                ms=elapsed,
            )
            print("FC " + json.dumps(reply, allow_nan=False), flush=True)
