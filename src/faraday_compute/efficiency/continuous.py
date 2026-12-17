"""Run identical fixed-concurrency requests on two schedulers on a loaded worker.

Call run_window on an otherwise idle, dedicated benchmark worker. All calls
consume allowance. This module never provisions hardware or submits AWS jobs.
"""

import math
import statistics
import threading
import time
from concurrent.futures import ThreadPoolExecutor

from ..trained_serving import ServingRequest


def run_window(worker, cases, *, clients, sample_gpu=None):
    """Closed loop. Include worker queuing, tokenization, decoding and drain."""
    if not 1 <= clients <= worker.batcher.width or len(cases) < clients:
        raise ValueError("Invalid benchmark concurrency")
    if len(cases) + worker.used > worker.limits.max_requests:
        raise ValueError("Insufficient benchmark allowance")
    requests = [
        ServingRequest(
            model=worker.limits.model,
            messages=[{"role": "user", "content": str(case["input"])}],
            max_tokens=case["limit"],
            temperature=0,
        )
        for case in cases
    ]
    clock = time.perf_counter
    done = threading.Event()
    samples = []
    rows = [None] * len(requests)
    start = 0.0
    work = iter(enumerate(requests))
    lock = threading.Lock()

    def release():
        nonlocal start
        start = clock()

    gate = threading.Barrier(clients + 1, action=release, timeout=30)

    def monitor():
        while not done.wait(0.25):
            sample = sample_gpu()
            if sample is not None:
                samples.append((clock() - start, sample))

    def client():
        gate.wait()
        while True:
            with lock:
                pair = next(work, None)
            if pair is None:
                return
            index, request = pair
            t = clock()
            try:
                result = worker.complete(request)
                choice = result["choices"][0]
                record = {
                    "text": choice["message"]["content"],
                    "finish": choice["finish_reason"],
                    "input": result["usage"]["prompt_tokens"],
                    "output": result["usage"]["completion_tokens"],
                }
            except Exception as exc:
                # Preserve the failure in the denominator. Never replay or log prompts.
                record = {"error": getattr(exc, "status_code", 503)}
            rows[index] = {
                "index": index,
                "at_s": t - start,
                "latency_ms": (clock() - t) * 1000,
                **record,
            }

    with ThreadPoolExecutor(max_workers=clients + 1) as pool:
        jobs = [pool.submit(client) for _ in range(clients)]
        gate.wait()
        sampler = pool.submit(monitor) if sample_gpu else None
        try:
            for job in jobs:
                job.result()
            elapsed = clock() - start
        finally:
            done.set()
        if sampler is not None:
            sampler.result()
    return {"seconds": elapsed, "clients": clients, "gpu_samples": samples, "rows": rows}


def summarize(window, expected, hourly_usd):
    """Report elapsed GPU rental per success, including failed attempts."""
    rows = window["rows"]
    seconds = window["seconds"]
    if (
        len(rows) != len(expected)
        or not rows
        or not math.isfinite(seconds)
        or seconds <= 0
        or not math.isfinite(hourly_usd)
        or hourly_usd <= 0
        or any(row["index"] != i for i, row in enumerate(rows))
    ):
        raise ValueError("Invalid measured window")
    hits = sum(
        "error" not in row and row["finish"] == "stop" and row["text"].strip() == answer
        for row, answer in zip(rows, expected, strict=True)
    )
    good = [row for row in rows if "error" not in row]
    times = sorted(row["latency_ms"] for row in good)
    if any(not math.isfinite(t) or t < 0 for t in times):
        raise ValueError("Invalid request time")
    samples = [v for _, v in window["gpu_samples"]]
    if any(not 0 <= sample <= 100 for sample in samples):
        raise ValueError("Invalid utilization")
    cost = seconds * hourly_usd / 3600
    tokens = sum(r["input"] + r["output"] for r in good)
    return {
        "requests": len(rows),
        "errors": len(rows) - len(good),
        "correct": hits,
        "seconds": seconds,
        "p50_ms": statistics.median(times) if times else None,
        "p95_ms": times[math.ceil(0.95 * len(times)) - 1] if times else None,
        "gpu_mean_pct": statistics.mean(samples) if samples else None,
        "gpu_samples": len(samples),
        "successful_per_second": len(good) / seconds,
        "correct_per_second": hits / seconds,
        "output_tokens_per_second": sum(r["output"] for r in good) / seconds,
        "warm_usd": cost,
        "warm_usd_per_1k_correct": 1000 * cost / hits if hits else None,
        "warm_usd_per_million_tokens": 1e6 * cost / tokens if tokens else None,
    }
