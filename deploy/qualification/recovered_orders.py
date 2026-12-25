"""Paired, disjoint order evaluation for the fixed synthetic Qwen recovery drill."""

import math
import random
import statistics
from contextlib import contextmanager
from pathlib import Path

if __package__:
    from . import continuation as ck
    from . import gpu, replica
else:
    import continuation as ck
    import gpu
    import replica

COUNT = 1024
WIDTH = 16
BRANCHES = ("aws", "modal", "shadeform")
SEED = 2612231701


def fresh(*, seed=SEED):
    """Same underlying order in both views. Exclude ALL historical fixture partitions."""
    prior = {r["id"] for protocol in gpu.SEEDS for part in gpu.split(protocol) for r in part}
    rng = random.Random(seed)
    orders = []
    while len(orders) < COUNT:
        k = len(orders) % 8
        qty = rng.randint(1200, 9000)
        reserved = rng.randint(50, 850)
        change = (
            0,
            1,
            rng.randint(2, 150),
            rng.randint(151, 950),
            -1,
            -rng.randint(2, 300),
            -rng.randint(301, 950),
            rng.randint(0, 950),
        )[k]
        qa = "C" if k == 7 else rng.choice("AB")
        stock = qty + reserved + change
        order_id = gpu.digest((qty, reserved, stock, qa))[:20]
        if order_id in prior:
            continue
        prior.add(order_id)
        fields = [f"Stock {stock}", f"Reserved {reserved}", f"QA {qa}", f"Order {qty}"]
        rng.shuffle(fields)
        raw = " | ".join(fields)
        orders.append(
            dict(
                id=order_id,
                stratum=k,
                answer="ship" if qa in ("A", "B") and stock >= reserved + qty else "hold",
                raw="Return ship only if QA is A or B and Stock minus Reserved covers the Order. "
                "Otherwise return hold. Label only.\n" + raw,
                balance="Return ship only if QA is A or B and Balance is zero or positive. "
                "Otherwise return hold. Label only.\n" + raw + f" | Balance {change:+d}",
            )
        )
    rng.shuffle(orders)
    return orders


def score(orders, decisions, timings):
    if (
        len(orders) != COUNT
        or len({x["id"] for x in orders}) != COUNT
        or type(decisions) is not list
        or len(decisions) != COUNT
        or any(x not in ("hold", "ship") for x in decisions)
        or len(timings) != COUNT // WIDTH
        or not all(type(t) in (int, float) and math.isfinite(t) and t > 0 for t in timings)
    ):
        raise ValueError("Incomplete order evaluation")
    missed = [r for r, answer in zip(orders, decisions, strict=True) if r["answer"] != answer]
    wrong = sum(r["answer"] == "hold" for r in missed)
    return dict(
        correct=COUNT - len(missed),
        false_ship=wrong,
        false_hold=len(missed) - wrong,
        wrong_by_stratum=[sum(r["stratum"] == k for r in missed) for k in range(8)],
        batch_p50_ms=round(statistics.median(timings), 3),
        batch_p95_ms=round(sorted(timings)[math.ceil(0.95 * len(timings)) - 1], 3),
        # Python 3.12 changed sum(float). Replays on older controllers must match.
        seconds=math.fsum(timings) / 1000,
    )


def verified_tensors(payloads, training):
    """Read the two projections only. Check the digest of the entire Adam state first."""
    if type(payloads) is not dict or set(payloads) != set(BRANCHES):
        raise ValueError("Missing branch")
    result = {}
    a, b = 8 * 2560 * 4, 8 * 1024 * 4
    for name in BRANCHES:
        part = payloads[name]
        cursor = ck.STEPS if name == "aws" else 2 * ck.STEPS
        if (
            part["provider"] != name
            or part["adapter"] != replica.ADAPTER
            or part["fixture"] != replica.FIXTURE
            or part["restored"]
            != (replica.ADAPTER if name == "aws" else payloads["aws"]["checkpoint"]["sha256"])
            or (name != "aws" and part["before"] != payloads["aws"]["after"])
        ):
            raise ValueError("Foreign checkpoint")
        data = ck.unpack(part["checkpoint"], adapter=replica.ADAPTER, fixture=training, step=cursor)
        tensors = (data[:a], data[3 * a : 3 * a + b])
        if len(data) != 3 * (a + b) or ck.digest(b"".join(tensors)) != part["after"]:
            raise ValueError("Mismatched checkpoint weights")
        result[name] = tensors
    return result


@contextmanager
def projection(net, tensors, original):
    """Always start a comparison from the original adapter, even after an exception."""
    import torch

    last = net.config.num_hidden_layers - 1
    params = []
    for key in "AB":
        suffix = f".layers.{last}.self_attn.v_proj.lora_{key}.default.weight"
        (p,) = (v for k, v in net.named_parameters() if k.endswith(suffix))
        if p.requires_grad or p.dtype != torch.float32 or not p.is_cuda:
            raise ValueError("Expected frozen CUDA projection")
        params.append(p)

    def raw(p):
        return p.detach().contiguous().cpu().numpy().tobytes()

    if ck.digest(b"".join(map(raw, params))) != original:
        raise ValueError("Initial projection changed")
    saved = [p.detach().clone() for p in params]
    try:
        if tensors is not None:
            for p, part in zip(params, tensors, strict=True):
                v = torch.frombuffer(bytearray(part), dtype=torch.float32).view_as(p)
                if not torch.isfinite(v).all():
                    raise ValueError("Nonfinite weights")
                p.copy_(v)
                if raw(p) != part:
                    raise ValueError("Readback failed")
        yield
    finally:
        for p, old in zip(params, saved, strict=True):
            p.copy_(old)
        if ck.digest(b"".join(map(raw, params))) != original:
            raise RuntimeError("Failed to restore serving weights")


def run(base, payloads):
    import worker_proof

    proof = worker_proof.start()
    import torch
    from peft import PeftModel
    from transformers import AutoModelForCausalLM, AutoTokenizer

    torch.set_num_threads(4)
    if torch.cuda.device_count() != 1 or not torch.cuda.is_bf16_supported():
        raise ValueError("Expected one BF16 GPU")
    gpu.base_identity(base)
    train, dev, test, _ = gpu.split("balance")
    adapter = Path(__file__).resolve().parent / "adapter"
    if (
        gpu.digest(test) != replica.FIXTURE
        or gpu.sha(adapter / "adapter_model.safetensors") != replica.ADAPTER
    ):
        raise ValueError("Unknown adapter or historical evaluation set")
    tensors = verified_tensors(payloads, gpu.digest(train))
    orders = fresh()
    token = AutoTokenizer.from_pretrained(base, local_files_only=True, trust_remote_code=False)
    net = AutoModelForCausalLM.from_pretrained(
        base,
        local_files_only=True,
        trust_remote_code=False,
        use_safetensors=True,
        use_kernels=False,
        attn_implementation="sdpa",
        dtype=torch.bfloat16,
    ).to("cuda")
    net = PeftModel.from_pretrained(
        net, str(adapter), is_trainable=False, local_files_only=True
    ).eval()
    predict, _ = replica.inference_kernels(net, token, [])
    result = dict(
        gpu=torch.cuda.get_device_name(0),
        isolation=worker_proof.device(proof),
        fixture=gpu.digest(orders),
        order_count=COUNT,
        batch_size=WIDTH,
        adapter=replica.ADAPTER,
        comparisons={},
    )
    # No training, test-time tuning, answer substitution or routing between models.
    for variant in ("original", *BRANCHES):
        with projection(net, tensors.get(variant), payloads["aws"]["before"]):
            predict([r["prompt"] for r in dev[:WIDTH]])
            views = {}
            for view in ("raw", "balance"):
                labels = []
                ms = []
                for i in range(0, COUNT, WIDTH):
                    decisions, elapsed = predict([x[view] for x in orders[i : i + WIDTH]])
                    labels.extend(decisions)
                    ms.append(elapsed)
                views[view] = dict(metrics=score(orders, labels, ms), labels=labels, batch_ms=ms)
            result["comparisons"][variant] = dict(
                sha256=payloads[variant]["after"]
                if variant != "original"
                else payloads["aws"]["before"],
                views=views,
            )
    return result


if __name__ == "__main__":
    import json
    import sys

    print(
        json.dumps(run(Path("/opt/qual/model"), json.load(sys.stdin)), allow_nan=False), flush=True
    )
