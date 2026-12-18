"""Synthetic shipping decisions on one real GPU. No external calls during training or inference."""

import gc
import hashlib
import json
import math
import os
import random
import signal
import time
from pathlib import Path

MODEL = "Qwen/Qwen3-4B"
REVISION = "1cfa9a7208912126459214e8b04321603b3df60c"
SEEDS = {"raw": 261218054, "balance": 261218056}
BASE_SHA = "9d76380658964726b0ebbfd59e23fd141cee771d9a116197b9ea4caaa737b616"
RANK = 8
EPOCHS = 4


def digest(data):
    return hashlib.sha256(json.dumps(data, sort_keys=True).encode()).hexdigest()


def sha(path):
    with path.open("rb") as f:
        return hashlib.file_digest(f, "sha256").hexdigest()


def base_identity(base):
    # Only the two non-model documents may sit outside the pinned model manifest.
    files = {}
    for path in base.iterdir():
        if path.is_symlink() or not path.is_file():
            raise ValueError("Unexpected model entry")
        if path.name not in ("LICENSE", "README.md"):
            files[path.name] = sha(path)
    if digest(files) != BASE_SHA:
        raise ValueError("Unexpected model contents")
    return BASE_SHA


def split(protocol="raw"):
    """Separate orders before shuffling fields. Balance approvals in every slice."""
    rng = random.Random(SEEDS[protocol])
    seen = set()

    def orders(count):
        rows = []
        while len(rows) < count:
            i = len(rows) % 8
            order = rng.randint(1200, 9000)
            reserved = rng.randint(50, 850)
            delta = [
                0,
                1,
                rng.randint(2, 150),
                rng.randint(151, 950),
                -1,
                -rng.randint(2, 300),
                -rng.randint(301, 950),
                rng.randint(0, 950),
            ][i]
            qa = "C" if i == 7 else rng.choice("AB")
            stock = order + reserved + delta
            key = (order, reserved, stock, qa)
            if key in seen:
                continue
            seen.add(key)
            fields = [f"Stock {stock}", f"Reserved {reserved}", f"QA {qa}", f"Order {order}"]
            rng.shuffle(fields)
            task = (
                "Return ship only if QA is A or B and Stock minus Reserved covers the Order. "
                "Otherwise return hold. Label only.\n" + " | ".join(fields)
            )
            if protocol == "balance":
                balance = stock - reserved - order
                fields.append(f"Balance {balance:+d}")
                task = (
                    "Return ship only if QA is A or B and Balance is zero or positive. "
                    "Otherwise return hold. Label only.\n" + " | ".join(fields)
                )
            rows.append(
                dict(
                    id=digest(key)[:20],
                    prompt=task,
                    answer="ship" if qa in ("A", "B") and stock - reserved >= order else "hold",
                )
            )
        rng.shuffle(rows)
        return rows

    return orders(256), orders(48), orders(96), orders(8)


def score(rows, predictions):
    if len(rows) != len(predictions) or not rows:
        raise ValueError("Missing predictions")
    pairs = list(zip(rows, predictions, strict=True))
    if any(a["id"] != b["id"] for a, b in pairs):
        raise ValueError("Mismatched orders")
    timings = sorted(row["ms"] for row in predictions)
    return dict(
        count=len(rows),
        correct=sum(a["answer"] == b["answer"] for a, b in pairs),
        false_ship=sum(a["answer"] == "hold" and b["answer"] == "ship" for a, b in pairs),
        invalid=sum(b["answer"] not in ("ship", "hold") for _, b in pairs),
        p50_ms=timings[math.ceil(len(rows) * 0.50) - 1],
        p95_ms=timings[math.ceil(len(rows) * 0.95) - 1],
        input_tokens=sum(p["input_tokens"] for p in predictions),
        output_tokens=sum(p["output_tokens"] for p in predictions),
    )


def run(base, root, protocol="raw"):
    start = time.monotonic()
    import peft
    import torch
    import transformers
    from peft import LoraConfig, PeftModel, get_peft_model
    from transformers import AutoModelForCausalLM, AutoTokenizer

    if not (
        torch.cuda.is_available()
        and torch.cuda.device_count() == 1
        and torch.cuda.is_bf16_supported()
    ):
        raise RuntimeError("Exactly one BF16 CUDA GPU required")
    root.mkdir(exist_ok=True, parents=True)
    torch.manual_seed(SEEDS[protocol])
    torch.set_num_threads(4)

    def now():
        torch.cuda.synchronize()
        return time.monotonic()

    def log(stage, **fields):
        print(json.dumps(dict(stage=stage, elapsed=round(now() - start, 3), **fields)), flush=True)

    train, dev, test, warm = split(protocol)
    report = dict(
        model=MODEL,
        revision=REVISION,
        protocol=protocol,
        seed=SEEDS[protocol],
        rank=RANK,
        train_rows=len(train),
        dev_rows=len(dev),
        test_rows=len(test),
        training_sha=digest(train),
        test_sha=digest(test),
        torch=str(torch.__version__),
        peft=peft.__version__,
        transformers=transformers.__version__,
        gpu=torch.cuda.get_device_name(0),
        cuda=torch.version.cuda,
        worker_sha256=sha(Path(__file__)),
    )
    log("cuda", gpu=report["gpu"])
    report["base_sha"] = base_identity(base)
    t = now()
    tok = AutoTokenizer.from_pretrained(base, local_files_only=True, trust_remote_code=False)

    def fresh():
        model = AutoModelForCausalLM.from_pretrained(
            base,
            local_files_only=True,
            trust_remote_code=False,
            use_safetensors=True,
            use_kernels=False,
            attn_implementation="sdpa",
            dtype=torch.bfloat16,
        ).to("cuda")
        return model.eval()

    net = fresh()
    report["load_s"] = now() - t
    pad, eos = tok.pad_token_id, tok.eos_token_id

    def prompt(text):
        return tok.apply_chat_template(
            [dict(role="user", content=text)],
            add_generation_prompt=True,
            tokenize=True,
            return_dict=False,
            enable_thinking=False,
        )

    labels = ["ship", "hold"]
    if protocol == "balance":
        targets = [tok.encode(s, add_special_tokens=False) for s in labels]
        if any(len(v) != 1 for v in targets) or targets[0] == targets[1]:
            raise ValueError("Two single-token labels are required")
        choices = torch.tensor([v[0] for v in targets], device="cuda")

    @torch.inference_mode()
    def predict(model, inputs, batch):
        model.eval()
        rows = []
        for i in range(0, len(inputs), batch):
            block = inputs[i : i + batch]
            t = now()
            ids = [prompt(q["prompt"]) for q in block]
            n = max(map(len, ids))
            x = torch.tensor([[pad] * (n - len(a)) + a for a in ids], device="cuda")
            if protocol == "balance":
                logits = (
                    model(
                        input_ids=x,
                        attention_mask=x.ne(pad).long(),
                        use_cache=False,
                        logits_to_keep=1,
                    )
                    .logits[:, -1, :]
                    .index_select(1, choices)
                )
                if not torch.isfinite(logits).all():
                    raise ValueError("Invalid logits")
                answers = [labels[z] for z in logits.argmax(dim=-1).tolist()]
                elapsed = round((now() - t) * 1000, 3)
                for q, a, c in zip(block, ids, answers, strict=True):
                    rows.append(
                        dict(id=q["id"], answer=c, ms=elapsed, input_tokens=len(a), output_tokens=1)
                    )
                continue
            y = model.generate(
                input_ids=x,
                attention_mask=x.ne(pad).long(),
                max_new_tokens=5,
                do_sample=False,
                use_cache=True,
                pad_token_id=pad,
                eos_token_id=eos,
            )
            tokens = y[:, n:].tolist()
            text = tok.batch_decode(tokens, skip_special_tokens=True)
            elapsed = round((now() - t) * 1000, 3)
            for q, a, b, c in zip(block, ids, tokens, text, strict=True):
                rows.append(
                    dict(
                        id=q["id"],
                        answer=c.strip().lower() if eos in b else "",
                        ms=elapsed,
                        input_tokens=len(a),
                        output_tokens=b.index(eos) + 1 if eos in b else len(b),
                    )
                )
        return rows

    def evaluate(model, name):
        predict(model, warm[:2], 1)
        t = now()
        predictions = predict(model, [dict(id=q["id"], prompt=q["prompt"]) for q in test], 1)
        elapsed = now() - t
        report[name] = dict(score(test, predictions), seconds=elapsed, concurrency=1)
        (root / (name + ".json")).write_text(json.dumps(predictions))
        log(name, **report[name])

    evaluate(net, "base")
    cfg = LoraConfig(
        task_type="CAUSAL_LM",
        r=RANK,
        lora_alpha=16,
        lora_dropout=0.0,
        target_modules=["q_proj", "v_proj"],
        bias="none",
        layers_to_transform=list(
            range(net.config.num_hidden_layers - 8, net.config.num_hidden_layers)
        ),
    )
    model = get_peft_model(net, cfg)
    params = [p for p in model.parameters() if p.requires_grad]
    if not params or any(not p.is_cuda for p in params):
        raise ValueError("Missing trainable CUDA parameters")
    report["trainable"] = sum(p.numel() for p in params)
    opt = torch.optim.AdamW(params, lr=0.0001, weight_decay=0)
    samples = []
    for row in train:
        ids = prompt(row["prompt"])
        target = tok.encode(row["answer"], add_special_tokens=False) + [eos]
        samples.append((ids + target, [-100] * len(ids) + target))
    rng = random.Random(SEEDS[protocol])
    history = []
    best = None
    chosen = None
    t = now()
    for epoch in range(EPOCHS):
        rng.shuffle(samples)
        model.train()
        losses = []
        for i in range(0, len(samples), 8):
            block = samples[i : i + 8]
            width = max(len(a) for a, _ in block)
            x = torch.tensor([a + [pad] * (width - len(a)) for a, _ in block], device="cuda")
            y = torch.tensor([b + [-100] * (width - len(b)) for _, b in block], device="cuda")
            opt.zero_grad(set_to_none=True)
            loss = model(
                input_ids=x, attention_mask=x.ne(pad).long(), labels=y, use_cache=False
            ).loss
            loss.backward()
            torch.nn.utils.clip_grad_norm_(params, 1, error_if_nonfinite=True)
            opt.step()
            losses.append(loss.detach().item())
            if not math.isfinite(losses[-1]):
                raise ValueError("Nonfinite loss")
        pred = predict(model, [dict(id=q["id"], prompt=q["prompt"]) for q in dev], 8)
        result = score(dev, pred)
        history.append(
            dict(
                epoch=epoch + 1,
                loss=sum(losses) / len(losses),
                correct=result["correct"],
                false_ship=result["false_ship"],
            )
        )
        log("train", **history[-1])
        key = (result["correct"], -result["false_ship"])
        if best is None or key > best:
            best = key
            chosen = [p.detach().clone() for p in params]
            report["epoch"] = epoch + 1
    report["train_and_validate_s"] = now() - t
    report["history"] = history
    report["steps"] = len(history) * len(samples) // 8
    with torch.no_grad():
        for param, weights in zip(params, chosen, strict=True):
            param.copy_(weights)
    if not any(torch.count_nonzero(p).item() for k, p in model.named_parameters() if "lora_B" in k):
        raise ValueError("Adapter did not change")
    report["peak_bytes"] = torch.cuda.max_memory_allocated()
    t = now()
    adapter = root / "adapter"
    model.save_pretrained(adapter, safe_serialization=True, save_embedding_layers=False)
    report["adapter_sha256"] = sha(adapter / "adapter_model.safetensors")
    report["config_sha256"] = sha(adapter / "adapter_config.json")
    del net, model, params, opt, chosen, loss
    gc.collect()
    torch.cuda.empty_cache()
    reloaded = PeftModel.from_pretrained(
        fresh(), str(adapter), is_trainable=False, local_files_only=True
    ).eval()
    report["save_and_reload_s"] = now() - t
    evaluate(reloaded, "lora")
    report["worker_s"] = now() - start
    (root / "result.json").write_text(json.dumps(report, allow_nan=False, sort_keys=True))
    log("complete")
    return report


if __name__ == "__main__":
    signal.alarm(1020)
    if any(
        os.getenv(k)
        for k in (
            "AWS_ACCESS_KEY_ID",
            "AWS_SECRET_ACCESS_KEY",
            "AWS_CONTAINER_CREDENTIALS_RELATIVE_URI",
            "AWS_CONTAINER_CREDENTIALS_FULL_URI",
            "SHADEFORM_API_KEY",
            "MODAL_TOKEN_SECRET",
        )
    ):
        raise RuntimeError("Provider credentials must stay outside the GPU worker")
    run(
        Path(os.getenv("MODEL_DIR", "/opt/ml/input/data/model")),
        Path(os.getenv("RESULT_DIR", "/opt/ml/model")),
        os.getenv("ORDER_PROTOCOL", "raw"),
    )
