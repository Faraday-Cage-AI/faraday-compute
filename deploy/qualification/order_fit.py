"""Bounded Qwen3 LoRA study. The CUDA worker receives no test labels."""

import base64
import hashlib
import json
import math
import random
import sys
import tempfile
import time
from pathlib import Path

INPUT_SHA = "b9372763a8c215216d5299b310e0f7d328a3365873de9e63c9f4f6e8f4ca8ccb"
BOUNDARY_SHA = "938c50da92d1c9c1421fd953ba1797fe2ee02a19be6834c87aa1910309c1fca7"
PARENT_SHA = "3562532484cd569b7411f321d531054309b87ab98d769345c6d38627a1c73283"
PARENT_CONFIG = "bd6b63946bf57242ad523e60d95ad7394516d105618a2ce2fdebbe3f092e857b"
CONTINUE_EPOCHS = 4
EPOCHS = 5
SEED = 261223175
WIDTH = 16
LABELS = ("hold", "ship")


def receive(parts):
    """Assemble a bounded, digest-checked result on the private controller."""
    expected = next(parts, None)
    if type(expected) is not bytes or len(expected) != 32:
        raise ValueError("Missing receipt checksum")
    data = bytearray()
    for part in parts:
        if (
            type(part) is not bytes
            or not 0 < len(part) <= 262144
            or len(data) + len(part) > 20_000_000
        ):
            raise ValueError("Invalid result chunk")
        data.extend(part)
    if not data or hashlib.sha256(data).digest() != expected:
        raise ValueError("Incomplete training receipt")
    return bytes(data)


def read_input(data):
    digest = hashlib.sha256(data).hexdigest()
    if digest == BOUNDARY_SHA:
        payload = json.loads(data)
        train, test = payload["train"], payload["test"]
        if (
            len(train) != 2304
            or len(test) != 2832
            or any(set(t) != {"v1", "answer"} or t["answer"] not in LABELS for t in train)
            or any(set(t) != {"id", "v1"} for t in test)
        ):
            raise ValueError("Invalid continuation split")
        return train, test
    if digest != INPUT_SHA:
        raise ValueError("Unrecognized study")
    payload = json.loads(data)
    if (
        len(payload["train"]) != 480
        or len(payload["test"]) != 1408
        or any(set(t) != {"raw", "id", "supplied", "v1"} for t in payload["test"])
    ):
        raise ValueError("Invalid split")
    return payload["train"], payload["test"]


def label(ids, vocab):
    """Accept one exact token, EOS, and only batch padding after EOS."""
    if (
        type(ids) is list
        and 2 <= len(ids) <= 4
        and all(type(t) is int for t in ids)
        and ids[1] == vocab["eos"]
        and all(t == vocab["pad"] for t in ids[2:])
    ):
        for value in LABELS:
            if ids[0] == vocab[value]:
                return value
    return "invalid"


def run(data):
    import worker_proof

    proof = worker_proof.start()
    train, test = read_input(data)
    fixture = hashlib.sha256(data).hexdigest()
    continuing = fixture == BOUNDARY_SHA
    epochs = CONTINUE_EPOCHS if continuing else EPOCHS
    import gpu
    import replica
    import torch
    from peft import PeftModel
    from transformers import AutoModelForCausalLM, AutoTokenizer

    torch.set_num_threads(4)
    if torch.cuda.device_count() != 1 or not torch.cuda.is_bf16_supported():
        raise RuntimeError("Expected a single BF16 GPU")
    folder = Path(__file__).resolve().parent
    base, original = folder / "model", folder / "adapter"
    filename = "adapter_model.safetensors"
    parent = PARENT_SHA if continuing else replica.ADAPTER
    if continuing and gpu.sha(original / "adapter_config.json") != PARENT_CONFIG:
        raise ValueError("Wrong parent configuration")
    if gpu.sha(original / filename) != parent:
        raise ValueError("Wrong initial weights")
    result = dict(
        gpu=torch.cuda.get_device_name(0),
        base=gpu.base_identity(base),
        isolation=worker_proof.device(proof),
        fixture=fixture,
        adapter=parent,
        train_count=len(train),
        order_ids=[r["id"] for r in test],
        batch_size=WIDTH,
        training={},
        predictions={},
    )
    tok = AutoTokenizer.from_pretrained(base, local_files_only=True, trust_remote_code=False)
    pad, eos = tok.pad_token_id, tok.eos_token_id
    targets = [tok.encode(s, add_special_tokens=False) for s in LABELS]
    if any(len(a) != 1 for a in targets) or pad == eos:
        raise ValueError("Unexpected tokenizer")
    vocab = dict(hold=targets[0][0], ship=targets[1][0], pad=pad, eos=eos)
    result["vocab"] = vocab
    choices = torch.tensor([a[0] for a in targets], device="cuda")

    def now():
        torch.cuda.synchronize()
        return time.perf_counter()

    def prompt(text):
        return tok.apply_chat_template(
            [dict(role="user", content=text)],
            tokenize=True,
            add_generation_prompt=True,
            return_dict=False,
            enable_thinking=False,
        )

    def fit(model, view, output):
        torch.manual_seed(SEED)
        rng = random.Random(SEED)
        params = [p for p in model.parameters() if p.requires_grad]
        if not params or any(not p.is_cuda for p in params):
            raise RuntimeError("Missing trainable weights")
        optimizer = torch.optim.AdamW(params, lr=0.00006 if continuing else 0.0001, weight_decay=0)
        started = now()
        samples = []
        for row in train:
            ids = prompt(row[view])
            target = tok.encode(row["answer"], add_special_tokens=False) + [eos]
            samples.append((ids + target, [-100] * len(ids) + target))
        history = []
        for _ in range(epochs):
            model.train()
            rng.shuffle(samples)
            losses = []
            for i in range(0, len(samples), 8):
                block = samples[i : i + 8]
                n = max(len(x) for x, _ in block)
                x = torch.tensor([a + [pad] * (n - len(a)) for a, _ in block], device="cuda")
                y = torch.tensor([b + [-100] * (n - len(b)) for _, b in block], device="cuda")
                optimizer.zero_grad(set_to_none=True)
                loss = model(
                    input_ids=x, attention_mask=x.ne(pad).long(), labels=y, use_cache=False
                ).loss
                loss.backward()
                torch.nn.utils.clip_grad_norm_(params, 1, error_if_nonfinite=True)
                optimizer.step()
                losses.append(loss.detach().item())
                if not math.isfinite(losses[-1]):
                    raise RuntimeError("Training diverged")
            history.append(math.fsum(losses) / len(losses))
        elapsed = now() - started
        model.save_pretrained(output, safe_serialization=True, save_embedding_layers=False)
        digest = gpu.sha(output / filename)
        if digest == parent:
            raise ValueError("Unchanged adapter")
        return dict(
            steps=epochs * len(samples) // 8,
            loss=history,
            seconds=elapsed,
            parameters=sum(p.numel() for p in params),
            sha256=digest,
            weights=base64.b64encode((output / filename).read_bytes()).decode(),
            config=(output / "adapter_config.json").read_text(),
        )

    @torch.inference_mode()
    def evaluate(model, view):
        model.eval()
        rows = dict(labels=[], forced=[], tokens=[], batch_ms=[])
        # Exclude one training-only warmup batch from the measured interval.
        for i in range(-WIDTH, len(test), WIDTH):
            block = train[:WIDTH] if i < 0 else test[i : i + WIDTH]
            started = now()
            ids = [prompt(r[view if i >= 0 or continuing else "raw"]) for r in block]
            n = max(map(len, ids))
            x = torch.tensor([[pad] * (n - len(a)) + a for a in ids], device="cuda")
            y = model.generate(
                input_ids=x,
                attention_mask=x.ne(pad).long(),
                max_new_tokens=4,
                do_sample=False,
                pad_token_id=pad,
                eos_token_id=eos,
                use_cache=True,
                return_dict_in_generate=True,
                output_scores=True,
            )
            tokens = y.sequences[:, n:].tolist()
            scores = y.scores[0].index_select(1, choices)
            if not torch.isfinite(scores).all():
                raise ValueError("Nonfinite logits")
            forced = [LABELS[k] for k in scores.argmax(dim=-1).tolist()]
            answers = [label(b, vocab) for b in tokens]
            if i >= 0:
                rows["tokens"].extend(tokens)
                rows["labels"].extend(answers)
                rows["forced"].extend(forced)
                rows["batch_ms"].append((now() - started) * 1000)
        return rows

    net = AutoModelForCausalLM.from_pretrained(
        base,
        local_files_only=True,
        trust_remote_code=False,
        use_safetensors=True,
        use_kernels=False,
        attn_implementation="sdpa",
        dtype=torch.bfloat16,
    ).to("cuda")
    with tempfile.TemporaryDirectory(dir="/tmp") as tmp:
        paths = {"initial": original}
        # Unload without merging. Only the original experiment trains both views.
        for view in ("v1",) if continuing else ("raw", "v1"):
            paths[view] = Path(tmp) / view
            model = PeftModel.from_pretrained(
                net, str(original), local_files_only=True, is_trainable=True
            )
            result["training"][view] = fit(model, view, paths[view])
            net = model.unload()
            del model
        for variant, path in paths.items():
            model = PeftModel.from_pretrained(
                net, str(path), local_files_only=True, is_trainable=False
            )
            views = ("raw", "supplied", "v1") if variant == "initial" else (variant,)
            for view in ("v1",) if continuing else views:
                result["predictions"][variant + "_" + view] = evaluate(model, view)
            net = model.unload()
            del model
    return result


if __name__ == "__main__":
    print(json.dumps(run(sys.stdin.buffer.read(1_000_000)), allow_nan=False))
