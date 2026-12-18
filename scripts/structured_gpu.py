"""Structured serving experiment. Run in a clean directory with offline HF snapshots.
The worker emits blind predictions. Labels and billing are joined by the evaluator.
"""

import argparse
import bisect
import gzip
import hashlib
import json
import math
import random
import time
from collections import Counter
from pathlib import Path

import peft
import torch
import transformers
from peft import LoraConfig, get_peft_model
from safetensors.torch import save_file
from torch.nn import functional as nn
from transformers import AutoModel, AutoTokenizer

from faraday_compute.compute_policy import require_local_compute
from faraday_compute.efficiency.codec import predict
from faraday_compute.efficiency.compiled import compile_scores, domain, package
from faraday_compute.efficiency.structured import (
    SYMBOLS,
    boundary,
    encode,
    examples,
    refit_cases,
    stream,
    varied,
)
from faraday_compute.model_snapshot import inspect_model

clock = time.monotonic
windows = (
    ("original", 32, 120, 60871),
    ("orders", 384, 28, 410371),
    ("varied", 384, 34, 17403),
    ("rush", 384, 24, 74103),
    ("orders", 768, 16, 650703),
    ("varied", 768, 18, 70911),
    ("boundary", 896, 16, 904937),
)


def hash_prompt(x):
    return hashlib.sha256(x.encode()).hexdigest()


def schedule(refit):
    if not refit:
        return windows
    return windows + (("varied", 512, 12, 2168421),)


def prepare(refit):
    held = set()
    for w in schedule(refit):
        held.update(hash_prompt(x.prompt) for x in stream(*w)[1])
    for name in ("raw", "stress"):
        if Path(name + ".jsonl").is_file():
            for line in Path(name + ".jsonl").read_text().splitlines():
                held.add(hash_prompt(json.loads(line)["input"]))
    Path("exclude-refit.json" if refit else "exclude.json").write_text(json.dumps(sorted(held)))


def supervised(refit):
    rng = random.Random(1024)
    seen = set(json.loads(Path("exclude-refit.json" if refit else "exclude.json").read_text()))
    outputs = []
    for size, seed in [(23040, 77889), (1000, 83141)]:
        rows = []
        hashes = []
        samples = varied(size, seed) + boundary(size // 2, seed + 2)
        if refit and not outputs:
            samples.extend(refit_cases(seed))
        for x in samples:
            h = hash_prompt(x.prompt)
            if h in seen:
                continue
            seen.add(h)
            hashes.append(h)
            for feat, label in examples(x):
                if feat[0] == "L" and label == 0 and rng.random() > 0.19:
                    continue
                rows.append((feat, label))
        outputs.append((rows, hashes))
    return outputs


def vocab_ids(tokenizer):
    choices = {}
    for letter in SYMBOLS:
        for text in (letter, " " + letter):
            ids = tokenizer.encode(text, add_special_tokens=False)
            if (
                len(ids) == 1
                and ids[0] not in choices.values()
                and ids[0] not in tokenizer.all_special_ids
            ):
                choices[letter] = ids[0]
                break
        if letter not in choices:
            raise ValueError("base tokenizer lacks distinct symbol tokens")
    return choices


def digits(symbols, text):
    return [symbols[ch] for ch in text]


def forward(model, head, x):
    last = model(input_ids=x, use_cache=False).last_hidden_state[:, -1].float()
    return head(nn.normalize(last, dim=-1) * math.sqrt(last.shape[-1]))


def fit(base, symbols, out, steps, refit):
    require_local_compute()
    config = base.config
    depth = config.num_hidden_layers
    device = base.device
    head = torch.nn.Linear(config.hidden_size, 3, device=device, dtype=torch.float32)
    head.weight.data.mul_(0.1)
    tune = LoraConfig(
        r=16,
        lora_alpha=32,
        lora_dropout=0.0,
        target_modules=[
            name
            for name, _ in base.named_modules()
            if any(name.startswith(f"layers.{i}.") for i in range(max(0, depth - 5), depth))
            and name.split(".")[-1] in {"q_proj", "k_proj", "v_proj", "o_proj"}
        ],
        bias="none",
    )
    net = get_peft_model(base, tune)
    params = [p for p in net.parameters() if p.requires_grad]
    print("parameters", net.get_nb_trainable_parameters())
    opt = torch.optim.AdamW(
        [
            dict(params=params, lr=0.00048 if refit else 0.00065),
            dict(params=list(head.parameters()), lr=0.0015 if refit else 0.002),
        ],
        weight_decay=0.002,
    )
    train, dev = supervised(refit)

    def tensors(source):
        return (
            torch.tensor([digits(symbols, x) for x, y in source[0]], device=device),
            torch.tensor([y for x, y in source[0]], device=device),
        )

    with gzip.open(out / "partitions.json.gz", "wt") as f:
        json.dump(dict(train=train[1], dev=dev[1]), f)
    x, y = tensors(train)
    dx, dy = tensors(dev)
    losses = []
    best = math.inf
    start = clock()
    net.train()
    for i in range(1, steps + 1):
        idx = torch.randint(x.size(0), (128,), device=device)
        opt.zero_grad(set_to_none=True)
        loss = nn.cross_entropy(forward(net, head, x[idx]), y[idx])
        loss.backward()
        torch.nn.utils.clip_grad_norm_(params + list(head.parameters()), 1.0)
        opt.step()
        if i == int(0.7 * steps):
            for group in opt.param_groups:
                group["lr"] *= 0.2
        if i % 60 and i != steps:
            continue
        net.eval()
        with torch.no_grad():
            z = torch.cat([forward(net, head, b) for b in dx.split(256)])
            le = nn.cross_entropy(z, dy).item()
            correct = int((z.argmax(1) == dy).sum())
        print("step", i, round(clock() - start, 2), le, correct, len(dy))
        losses.append(dict(steps=i, dev_loss=le, correct=correct, n=len(dy)))
        if le < best:
            best = le
            checkpoint = {
                k: p.detach().cpu().clone() for k, p in net.named_parameters() if p.requires_grad
            }
            readout = {k: p.detach().cpu().clone() for k, p in head.named_parameters()}
            selected = i
        net.train()
    if not math.isfinite(best):
        raise RuntimeError("invalid development loss")
    with torch.no_grad():
        for k, p in net.named_parameters():
            if k in checkpoint:
                p.copy_(checkpoint[k])
    head.load_state_dict(readout)
    net.eval()
    net.save_pretrained(out / "adapter", safe_serialization=True, save_embedding_layers=False)
    save_file(readout, out / "readout.safetensors")
    (out / "symbols.json").write_text(json.dumps(symbols))
    merged = net.merge_and_unload(safe_merge=True).eval()
    return (
        merged,
        head.eval(),
        dict(
            steps=steps,
            selected=selected,
            history=losses,
            train=len(train[1]),
            train_rows=len(y),
            development=len(dev[1]),
        ),
    )


@torch.inference_mode()
def engines(net, head, symbols, refit):
    if net.device.type == "cpu":
        return {}
    cache = {}
    sizes = (8, 16, 32, 48, 64, 80, 96, 112, 128, 160, 192, 224, 256) if refit else (16, 64, 256)
    for size in sizes:
        buf = torch.full((size, 4), symbols["A"], device=net.device, dtype=torch.long)
        stream_gpu = torch.cuda.Stream()
        stream_gpu.wait_stream(torch.cuda.current_stream())
        with torch.cuda.stream(stream_gpu):
            for _ in range(4):
                forward(net, head, buf)
        torch.cuda.synchronize()
        graph = torch.cuda.CUDAGraph()
        with torch.cuda.graph(graph, stream=stream_gpu):
            logits = forward(net, head, buf)
        cache[size] = (buf, graph, logits)
    return cache


@torch.inference_mode()
def serve(net, head, symbols, graphs, requests):
    inputs = [(kind, encode(kind, prompt)) for kind, prompt in requests]
    ids = [digits(symbols, feat) for _, rec in inputs for feat in rec.features]
    logits = []
    padded = 0
    for offset in range(0, len(ids), 256):
        chunk = ids[offset : offset + 256]
        x = torch.tensor(chunk, device=net.device)
        if graphs:
            size = next(s for s in graphs if s >= len(chunk))
            buf, graph, output = graphs[size]
            buf[: len(chunk)].copy_(x)
            graph.replay()
            logits.extend(output[: len(chunk)].tolist())
            padded += size
        else:
            logits.extend(forward(net, head, x).tolist())
            padded += len(chunk)
    offset = 0
    predictions = []
    for kind, record in inputs:
        n = len(record.features)
        predictions.append((predict(kind, record, logits[offset : offset + n]), n))
        offset += n
    return predictions, padded


def replay(infer, offsets, requests, seconds, wait=0.020):
    rows = []
    paid_rows = 0
    batches = 0
    busy = 0.0
    start = clock()
    while len(rows) < len(requests):
        i = len(rows)
        delay = start + offsets[i] + wait - clock()
        if delay > 0:
            time.sleep(delay)
        now = clock()
        end = min(i + 96, max(i + 1, bisect.bisect_right(offsets, now - start)))
        preds, padded = infer(requests[i:end])
        finish = clock() - start
        if len(preds) != end - i:
            raise ValueError("missing results")
        busy += start + finish - now
        paid_rows += padded
        batches += 1
        rows.extend((finish, p, n) for p, n in preds)
        if finish - offsets[i] > 12 and seconds > 1:
            raise TimeoutError("overloaded worker")
    if start + seconds > clock():
        time.sleep(start + seconds - clock())
    return dict(elapsed=clock() - start, busy=busy, padded=paid_rows, batches=batches, rows=rows)


@torch.inference_mode()
def export_head(net, head, symbols, out, refit, expanded=False):
    """Evaluate all features once, independent of the evaluation datasets."""
    start = clock()
    train, _ = supervised(refit)
    support = Counter(key for key, _ in train[0] if key[0] != "L")
    keys = list(domain())
    scores = {}
    for n in range(0, len(keys), 256):
        inputs = keys[n : n + 256]
        x = torch.tensor([digits(symbols, k) for k in inputs], device=net.device)
        scores.update(zip(inputs, forward(net, head, x).tolist(), strict=True))
    details = {}
    tables = {
        "direct": compile_scores(scores),
        "ensemble": compile_scores(scores, support=support),
    }
    if expanded:
        from faraday_compute.efficiency.expanded import compile_expanded

        tables["expanded"] = compile_expanded(scores, support)
    for name, blob in tables.items():
        code = package(blob)
        (out / (name + ".zip")).write_bytes(code)
        details[name] = {
            "table": hashlib.sha256(blob).hexdigest(),
            "zip": hashlib.sha256(code).hexdigest(),
        }
    details["seconds"] = clock() - start
    details["features"] = len(keys)
    (out / "compilation.json").write_text(json.dumps(details, indent=2))


def run(m, steps, refit, compile_head=False, expanded=False):
    require_local_compute()
    if steps < 1:
        raise ValueError("Choose positive training steps")
    source = json.loads(Path(m + ".done").read_text())
    inspect_model(Path("models") / m, source["sha256"])
    start = clock()
    out = Path("result") / (m + "-refit" if refit else m)
    out.mkdir(parents=True, exist_ok=False, mode=0o700)
    path = Path("models") / m
    torch.manual_seed(8901)
    random.seed(8901)
    tokenizer = AutoTokenizer.from_pretrained(path, local_files_only=True, trust_remote_code=False)
    symbols = vocab_ids(tokenizer)
    base = AutoModel.from_pretrained(
        path,
        local_files_only=True,
        trust_remote_code=False,
        use_safetensors=True,
        use_kernels=False,
        dtype=torch.bfloat16,
        device_map={"": "cuda"},
        attn_implementation="sdpa",
    )
    torch.cuda.synchronize()
    loaded = clock()
    print("load", m, type(base).__name__, round(loaded - start, 2))
    net, head, info = fit(base, symbols, out, steps, refit)
    torch.cuda.synchronize()
    trained = clock()
    try:
        graphs = engines(net, head, symbols, refit)
    except Exception as exc:
        print("using eager", type(exc).__name__, str(exc)[:160])
        graphs = {}

    def infer(requests):
        return serve(net, head, symbols, graphs, requests)

    for _ in range(3):
        infer([("available", "Available = 10, Required = 5")])
    ready = clock()
    meta = dict(
        base=source,
        refit=refit,
        gpu=torch.cuda.get_device_name(),
        framework=[torch.__version__, transformers.__version__, peft.__version__],
        load_s=loaded - start,
        fit_s=trained - loaded,
        warm_s=ready - trained,
        graphs=list(graphs),
        peak=torch.cuda.max_memory_allocated(),
        fit=info,
    )
    (out / "meta.json").write_text(json.dumps(meta))
    print("ready", m, round(ready - start, 1), meta["graphs"])

    def save(name, data):
        with gzip.open(out / (name + ".json.gz"), "wt") as f:
            json.dump(data, f)
        print(name, len(data["rows"]), round(data["elapsed"], 3), round(data["busy"], 3))

    for name in ("raw", "stress"):
        if not Path(name + ".jsonl").is_file():
            continue
        blind = [json.loads(line) for line in Path(name + ".jsonl").read_text().splitlines()]
        requests = [(x["task"], x["input"]) for x in blind]
        data = replay(infer, [i / 32 for i in range(len(requests))], requests, len(requests) / 32)
        data["ids"] = [x["id"] for x in blind]
        data["input_digest"] = hash_prompt(json.dumps(requests))
        save(name, data)
    for shape, rps, seconds, seed in schedule(refit):
        offsets, cases = stream(shape, rps, seconds, seed)
        requests = [(x.kind, x.prompt) for x in cases]
        digest = hashlib.sha256(
            json.dumps(
                [
                    (t, x.tenant, x.kind, x.prompt, x.answer)
                    for t, x in zip(offsets, cases, strict=True)
                ]
            ).encode()
        ).hexdigest()
        del cases
        name = f"{shape}-{rps}"
        try:
            result = replay(infer, offsets, requests, seconds, wait=0.035 if refit else 0.020)
        except TimeoutError:
            print(name, "overloaded")
            (out / (name + ".overload")).touch()
            continue
        result.update(dict(digest=digest, window=[shape, rps, seconds, seed]))
        save(name, result)
    if compile_head or expanded:
        export_head(net, head, symbols, out, refit, expanded)
    (out / "done").touch()


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("model", choices=("prepare", "4b", "8b", "14b", "23b"))
    parser.add_argument("--steps", type=int)
    parser.add_argument(
        "--refit",
        action="store_true",
        help="Expand training coverage and use finer graphs with a 35 ms pooled wait",
    )
    parser.add_argument(
        "--compile-head",
        action="store_true",
        help="Export direct and averaged symbol scores for CPU serving after the GPU replay",
    )
    parser.add_argument(
        "--expanded-head",
        action="store_true",
        help="Add a third table for comparisons. Implies --compile-head.",
    )
    args = parser.parse_args()
    if args.model == "prepare":
        prepare(args.refit)
    else:
        steps = args.steps if args.steps is not None else (540 if args.refit else 420)
        run(args.model, steps, args.refit, args.compile_head, args.expanded_head)
