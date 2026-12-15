"""Compare full-model throughput with identical fixed-length token IDs on one local GPU."""

import argparse
import hashlib
import json
import math
import statistics
import time
from pathlib import Path

from faraday_compute.model_snapshot import inspect_model


def rates(seconds, n, prompt, output, hourly):
    cost = seconds * hourly / 3600
    return {
        "elapsed_s": seconds,
        "estimated_gpu_usd": cost,
        "output_tokens_per_second": n * output / seconds,
        "usd_per_million_combined": cost * 1e6 / (n * (prompt + output)),
        "usd_per_million_generated": cost * 1e6 / (n * output),
    }


def compare_tokens(left, right):
    if left.ndim != 2 or left.shape != right.shape or left.numel() == 0:
        raise ValueError("Both runs must produce the same nonempty matrix shape")
    matches = left.eq(right)
    return {
        "identical_sequences": int(matches.all(1).sum()),
        "identical_first_tokens": int(matches[:, 0].sum()),
        "total_sequences": len(matches),
        "identical_tokens": int(matches.sum()),
        "total_tokens": matches.numel(),
        "exact_replay": bool(matches.all()),
    }


def dynamic(model, ids, output, first_token):
    """Same greedy policy as the fixed probe, with a growing Transformers cache."""
    import torch

    pieces = []
    state = None
    for j in range(output):
        result = model(input_ids=ids, cache=state, use_cache=True, logits_to_keep=1)
        state = result.cache
        ids = result.logits.argmax(-1)
        pieces.append(ids)
        if j == 0:
            first_token()
    return torch.cat(pieces, dim=1)


def timed(generate, inputs, width, hourly, output):
    import torch

    def call(ids):
        start = torch.cuda.Event(enable_timing=True)
        first = torch.cuda.Event(enable_timing=True)
        torch.cuda.synchronize()
        t = time.perf_counter()
        start.record()
        values = generate(ids, first.record)
        torch.cuda.synchronize()
        return values, time.perf_counter() - t, start.elapsed_time(first) / 1000

    _, warmup, _ = call(inputs[:width])
    batches = []
    results = []
    torch.cuda.synchronize()
    begin = time.perf_counter()
    for chunk in inputs.split(width):
        values, wall, first = call(chunk)
        results.append(values)
        batches.append({"elapsed_s": wall, "first_token_s": first})
    torch.cuda.synchronize()
    duration = time.perf_counter() - begin
    measured = rates(duration, len(inputs), inputs.shape[1], output, hourly)
    measured.update(
        batch=width, warmup_s=warmup, batches=batches, peak_bytes=torch.cuda.max_memory_allocated()
    )
    for key in ("elapsed_s", "first_token_s"):
        times = sorted(b[key] for b in batches)
        measured["p50_" + key] = statistics.median(times)
        measured["p95_" + key] = times[math.ceil(len(times) * 0.95) - 1]
    return torch.cat(results).cpu(), measured


def benchmark(args):
    import gc

    import torch
    import transformers

    from examples.fixed_batch_decode import FixedBatchDecode

    if not torch.cuda.is_available() or not torch.cuda.is_bf16_supported():
        raise ValueError("This probe requires a BF16 CUDA device")
    torch.cuda.set_device(0)
    info = inspect_model(args.snapshot, args.digest)
    tick = time.perf_counter()
    model = (
        transformers.AutoModelForCausalLM.from_pretrained(
            str(args.snapshot),
            dtype=torch.bfloat16,
            local_files_only=True,
            trust_remote_code=False,
            use_kernels=False,
            use_safetensors=True,
            attn_implementation="sdpa",
        )
        .to("cuda")
        .eval()
        .requires_grad_(False)
    )
    torch.cuda.synchronize()
    load_s = time.perf_counter() - tick
    # Keep the first eight rows aside to match the original benchmark's input stream.
    if model.config.vocab_size < 20000:
        raise ValueError("The fixed workload needs at least 20,000 vocabulary entries")
    ids = torch.randint(
        100,
        20000,
        (8 + args.requests, args.prompt),
        generator=torch.Generator().manual_seed(args.seed),
    )[8:]
    digest = hashlib.sha256(ids.numpy().tobytes()).hexdigest()
    inputs = ids.cuda()
    with torch.inference_mode():
        torch.cuda.reset_peak_memory_stats()
        plain, base = timed(
            lambda batch, event: dynamic(model, batch, args.output, event),
            inputs,
            args.control,
            args.hourly,
            args.output,
        )
        gc.collect()
        torch.cuda.empty_cache()
        torch.cuda.reset_peak_memory_stats()
        start = time.perf_counter()
        decoder = FixedBatchDecode(
            model,
            batch=args.width,
            prompt=args.prompt,
            output=args.output,
            prefill_rows=args.prefill,
        )
        decoder.capture()
        torch.cuda.synchronize()
        setup_s = time.perf_counter() - start
        optimized, probe = timed(
            lambda batch, event: decoder.generate(batch, after_prefill=event),
            inputs,
            args.width,
            args.hourly,
            args.output,
        )
    return {
        "device": torch.cuda.get_device_name(),
        "torch": str(torch.__version__),
        "transformers": transformers.__version__,
        "snapshot_sha256": info["sha256"],
        "parameters": sum(p.numel() for p in model.parameters()),
        "hourly_usd": args.hourly,
        "seed": args.seed,
        "inputs_sha256": digest,
        "input_tokens": args.prompt,
        "output_tokens": args.output,
        "load_s": load_s,
        "fixed_setup_s": setup_s,
        "dynamic": base,
        "fixed": probe,
        "speedup": base["elapsed_s"] / probe["elapsed_s"],
        "comparison": compare_tokens(plain, optimized),
    }


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("snapshot", type=Path)
    parser.add_argument("--digest", required=True, help="Expected Faraday model snapshot SHA-256")
    parser.add_argument("--hourly", type=float, required=True, help="On-demand dollars per hour")
    parser.add_argument("--requests", type=int, default=192)
    parser.add_argument("--prompt", type=int, default=1024)
    parser.add_argument("--output", type=int, default=256)
    parser.add_argument("--width", type=int, default=16)
    parser.add_argument("--control", type=int, default=8)
    parser.add_argument("--prefill", type=int, default=4)
    parser.add_argument("--seed", type=int, default=1729)
    args = parser.parse_args(argv)
    if not math.isfinite(args.hourly) or args.hourly <= 0:
        parser.error("Use a finite positive hourly rate")
    if (
        min(args.requests, args.prompt, args.width, args.control, args.prefill) < 1
        or args.output < 2
    ):
        parser.error("Use positive dimensions and at least two output tokens")
    if args.requests % args.width or args.requests % args.control:
        parser.error("Both batch sizes must divide the request count")
    result = benchmark(args)
    print(json.dumps(result, indent=2, allow_nan=False))
    return 0 if result["comparison"]["exact_replay"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
