"""Re-fit a pinned adapter in a fenced GPU child and serve only the blind panel."""

import base64
import hashlib
import json
import math
import random
import sys
import tempfile
import time
from pathlib import Path

FILE = "raw-fit.json"
STEPS = 336
PART = 256 * 1024
BATCH = 16


def validate(data):
    if (
        not isinstance(data, dict)
        or set(data) != {"scope", "train", "test"}
        or len(data["scope"]) != 64
        or len(data["train"]) != 768
        or len(data["test"]) != 1024
    ):
        raise ValueError("Invalid run manifest")
    pairs = []
    for fields, label in data["train"]:
        if label not in ("ship", "hold"):
            raise ValueError("Invalid target")
        pairs.append(fields)
    pairs.extend(data["test"])
    if not all(
        type(v) is list and len(v) == 2 and all(type(x) is str and 0 < len(x) <= 384 for x in v)
        for v in pairs
    ) or len({v[0] for v in pairs}) != len(pairs):
        raise ValueError("Expected disjoint paired worksheets")


def validate_query(q, ready):
    if not isinstance(q, dict) or q.get("binding") != ready["binding"]:
        raise ValueError("Wrong workspace")
    if set(q) == {"binding", "part"}:
        if type(q["part"]) is not int or not 0 <= q["part"] < ready["parts"]:
            raise ValueError("Unknown checkpoint chunk")
        return
    if (
        set(q) != {"binding", "indices", "view", "id"}
        or type(q["view"]) is not int
        or q["view"] not in (0, 1)
        or not isinstance(q["id"], str)
        or len(q["id"]) != 32
        or type(q["indices"]) is not list
        or not 1 <= len(q["indices"]) <= 8
        or any(type(i) is not int or not 0 <= i < 1024 for i in q["indices"])
    ):
        raise ValueError("Expected a sealed evaluation batch")


def serve(folder, net, token, proof):
    import gpu
    import replica
    import torch
    from peft import PeftModel

    data = json.loads((folder / FILE).read_bytes())
    validate(data)
    seed = 26122510
    torch.manual_seed(seed)
    rng = random.Random(seed)
    labels = ["ship", "hold"]
    targets = [token.encode(x, add_special_tokens=False) for x in labels]
    if any(len(t) != 1 for t in targets) or targets[0] == targets[1]:
        raise ValueError("Expected two distinct tokens")
    index = torch.tensor([t[0] for t in targets], device="cuda")
    pad = token.pad_token_id

    def encode(text):
        return token.apply_chat_template(
            [dict(role="user", content=text)],
            tokenize=True,
            add_generation_prompt=True,
            return_dict=False,
            enable_thinking=False,
        )

    def batch(rows):
        n = max(map(len, rows))
        return torch.tensor([[pad] * (n - len(r)) + r for r in rows], device="cuda")

    def logits(model, rows):
        x = batch(rows)
        return (
            model(input_ids=x, attention_mask=x.ne(pad).long(), use_cache=False, logits_to_keep=1)
            .logits[:, -1, :]
            .index_select(1, index)
            .float()
        )

    @torch.inference_mode()
    def predict(model, prompts):
        started = time.monotonic()
        rows = [encode(x) for x in prompts]
        scores = logits(model, rows)
        if not torch.isfinite(scores).all():
            raise ValueError("Invalid classification")
        answers = [labels[i] for i in scores.argmax(dim=1).tolist()]
        return answers, [len(r) for r in rows], (time.monotonic() - started) * 1000

    samples = [
        (encode(text), labels.index(label)) for fields, label in data["train"] for text in fields
    ]
    predict(net, [t[0][0] for t in data["train"][:BATCH]])
    # Same inputs, padding and width as the post-refit measurement on each view.
    baseline = {}
    for view, name in enumerate(("raw", "inventory")):
        baseline[name] = []
        for i in range(0, len(data["test"]), 8):
            prompts = [t[view] for t in data["test"][i : i + 8]]
            baseline[name].extend(predict(net, prompts)[0])
    params = []
    for name, param in net.named_parameters():
        if ".lora_A." in name or ".lora_B." in name:
            param.requires_grad_(True)
            params.append(param)
        elif param.requires_grad:
            raise RuntimeError("Base weights must remain frozen")
    if len(params) != 32 or not all(p.is_cuda and p.dtype == torch.float32 for p in params):
        raise RuntimeError("Incorrect adapter layout")
    opt = torch.optim.AdamW(params, lr=0.00012, weight_decay=0)
    losses = []
    started = time.monotonic()
    net.train()
    # Mix both views first, then consolidate on the feature representation used at serving.
    inventory = samples[1::2]
    for epoch in (samples, samples, inventory, inventory, inventory):
        rng.shuffle(epoch)
        for pos in range(0, len(epoch), BATCH):
            group = epoch[pos : pos + BATCH]
            opt.zero_grad(set_to_none=True)
            scores = logits(net, [r[0] for r in group])
            y = torch.tensor([r[1] for r in group], device="cuda")
            loss = torch.nn.functional.cross_entropy(scores, y)
            loss.backward()
            torch.nn.utils.clip_grad_norm_(params, 1.0, error_if_nonfinite=True)
            opt.step()
            losses.append(loss.item())
    if len(losses) != STEPS or not all(map(math.isfinite, losses)):
        raise RuntimeError("Incomplete training")
    seconds = time.monotonic() - started
    del loss, scores, opt, params
    net.eval()
    warm = [r[0][1] for r in data["train"][:BATCH]]
    before = predict(net, warm)[0]
    with tempfile.TemporaryDirectory(dir="/tmp") as tmp:
        net.save_pretrained(tmp, safe_serialization=True, save_embedding_layers=False)
        body = (Path(tmp) / "adapter_model.safetensors").read_bytes()
        config = (Path(tmp) / "adapter_config.json").read_text()
        sha = hashlib.sha256(body).hexdigest()
        if sha == replica.ADAPTER or not 0 < len(body) < 10_000_000:
            raise ValueError("Invalid refit")
        base = net.unload()
        net = PeftModel.from_pretrained(base, tmp, is_trainable=False, local_files_only=True).eval()
    if predict(net, warm)[0] != before:
        raise RuntimeError("Reload failed")
    ready = dict(
        gpu=torch.cuda.get_device_name(0),
        isolation=proof,
        manifest=gpu.digest(data),
        binding=gpu.digest([data["scope"], gpu.digest(data), sha]),
        sha=sha,
        original=replica.ADAPTER,
        parts=math.ceil(len(body) / PART),
        config=config,
        steps=STEPS,
        first_loss=sum(losses[:24]) / 24,
        last_loss=sum(losses[-24:]) / 24,
        train_seconds=seconds,
        baseline=baseline,
        reloaded=True,
    )
    print("FC " + json.dumps(ready, allow_nan=False), flush=True)
    for line in sys.stdin:
        q = json.loads(line)
        validate_query(q, ready)
        if "part" in q:
            start = q["part"] * PART
            reply = dict(**q, body=base64.b64encode(body[start : start + PART]).decode())
        else:
            prompts = [data["test"][i][q["view"]] for i in q["indices"]]
            answers, tokens, elapsed = predict(net, prompts)
            reply = dict(
                **q, inputs=gpu.digest(prompts), answers=answers, tokens=tokens, ms=elapsed
            )
        print("FC " + json.dumps(reply, allow_nan=False), flush=True)
