"""Offline steady and burst traffic probe with a paired margin check. No provider calls."""

import argparse
import json
import math
import time
from bisect import bisect_right
from pathlib import Path


def positive(x):
    return type(x) in (int, float) and math.isfinite(x) and x > 0


def replay(
    inputs,
    predict,
    *,
    rate,
    width,
    wait_ms,
    queue_ms,
    peak_rate=None,
    clock=time.perf_counter,
    sleep=time.sleep,
):
    """Feed a synchronous batch predictor on a fixed schedule. Charge queueing to latency.

    Every input has a scheduled arrival, including arrivals during a model call.
    None denotes a missed request. A batch failure invalidates the run.
    Optional peak_rate concentrates each second's offers at its start.
    """
    if not inputs or type(width) is not int or width < 1 or not positive(rate):
        raise ValueError("Provide inputs, positive rate and positive integer width")
    if not positive(queue_ms) or not (wait_ms == 0 or positive(wait_ms)) or wait_ms >= queue_ms:
        raise ValueError("Wait must be nonnegative and shorter than the queue deadline")

    n = len(inputs)
    if peak_rate is not None:
        if not positive(peak_rate) or peak_rate < rate:
            raise ValueError("Peak rate must be finite and at least the mean rate")
        if type(rate) is not int or n % rate:
            raise ValueError("Burst tests need an integer mean rate and complete seconds")

    def arrival(index):
        if peak_rate is None or peak_rate == rate:
            return start + index / rate
        second, offset = divmod(index, rate)
        return start + second + offset / peak_rate

    results = [None] * n
    latency = []
    batches = 0
    start = clock()
    arrivals = range(n)
    i = 0
    while i < n:
        # The oldest arrival determines when the batch must leave.
        due = arrival(i)
        cutoff = due + wait_ms / 1000
        if i + width <= n:
            cutoff = min(cutoff, arrival(i + width - 1))
        now = clock()
        while now < cutoff:
            sleep(cutoff - now)
            now = clock()
        if now > due + queue_ms / 1000:
            i += 1
            continue
        # Compare scheduled times directly. Inverting the schedule can round
        # an exact arrival down to the previous request, delaying it a batch.
        end = bisect_right(arrivals, now, i, min(n, i + width), key=arrival)
        outputs = list(predict(inputs[i:end]))
        done = clock()
        if len(outputs) != end - i or any(x is None for x in outputs):
            raise ValueError("Predictor must return one output per input")
        results[i:end] = outputs
        latency.extend((done - arrival(j)) * 1000 for j in range(i, end))
        batches += 1
        i = end
    # Even an idle device costs money for the entire offered interval.
    seconds = max(n / rate, clock() - start)
    latency.sort()
    return {
        "offered": n,
        "completed": len(latency),
        "missed": n - len(latency),
        "batches": batches,
        "seconds": seconds,
        "offered_per_s": rate,
        "peak_per_s": rate if peak_rate is None else peak_rate,
        "queue_ms": queue_ms,
        "completed_per_s": len(latency) / seconds,
        "p50_ms": latency[math.ceil(len(latency) * 0.50) - 1] if latency else None,
        "p95_ms": latency[math.ceil(len(latency) * 0.95) - 1] if latency else None,
        "outputs": results,
    }


def compare(
    candidate,
    reference,
    *,
    discount=0.20,
    margin=0.50,
    extra_per_1k=0.0,
    max_p95_ms=1000,
):
    """Price only correct outcomes. Both input costs include every attempt and all idle time."""
    for fraction in (discount, margin):
        if not (fraction == 0 or positive(fraction)) or fraction >= 1:
            raise ValueError("Discount and margin must each be in [0, 1)")
    if not (extra_per_1k == 0 or positive(extra_per_1k)) or not positive(max_p95_ms):
        raise ValueError("Invalid overhead per thousand offers or latency limit")
    for window in (candidate, reference):
        cases = window["case_hashes"]
        if (
            not isinstance(cases, list)
            or not cases
            or not all(
                isinstance(x, str) and len(x) == 64 and set(x) <= set("0123456789abcdef")
                for x in cases
            )
        ):
            raise ValueError("Expected an ordered list of SHA256 digests")
        outcomes = window["outcomes"]
        if (
            not isinstance(outcomes, list)
            or len(outcomes) != len(cases)
            or not all(type(x) is bool or x is None for x in outcomes)
        ):
            raise ValueError("Include a boolean or null for every offered case")
        if not positive(window["cost_usd"]) or not positive(window["p95_ms"]):
            raise ValueError("Supply total window spend and p95 latency")
    if candidate["case_hashes"] != reference["case_hashes"]:
        raise ValueError("The ordered cases, references and scoring rules must match")
    n = len(candidate["outcomes"])
    wins = candidate["outcomes"].count(True)
    base = reference["outcomes"].count(True)
    if not wins or not base:
        raise ValueError("Cost per correct result is undefined with zero successes")
    unit_cost = (1000 * candidate["cost_usd"] + n * extra_per_1k) / wins
    baseline = 1000 * reference["cost_usd"] / base
    price = baseline * (1 - discount)
    checks = {
        "measured_costs": all(x["measured"] is True for x in (candidate, reference)),
        "held_out": all(x["held_out"] is True for x in (candidate, reference)),
        "unique_cases": len(set(candidate["case_hashes"])) == n and n >= 100,
        "all_served": all(None not in x["outcomes"] for x in (candidate, reference)),
        "accuracy_at_least_95pct": wins * 100 >= 95 * n,
        "higher_accuracy": wins > base,
        "fivefold_cost_advantage": unit_cost * 5 <= baseline,
        "target_margin": unit_cost <= price * (1 - margin),
        "meets_latency": candidate["p95_ms"] <= max_p95_ms,
    }
    return {
        "offered": n,
        "correct": wins,
        "reference_correct": base,
        "cost_per_1000_correct_usd": unit_cost,
        "reference_per_1000_correct_usd": baseline,
        "price_per_1000_correct_usd": price,
        "gross_margin": 1 - unit_cost / price,
        "minimum_price_per_1000_correct_usd": unit_cost / (1 - margin),
        "checks": checks,
        "passes_window": all(checks.values()),
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("candidate", type=Path)
    parser.add_argument("reference", type=Path)
    parser.add_argument("--discount", type=float, default=0.20)
    parser.add_argument("--margin", type=float, default=0.50)
    parser.add_argument("--extra-per-1k", type=float, default=0)
    parser.add_argument("--max-p95-ms", type=float, default=1000)
    args = vars(parser.parse_args())
    for key in ("candidate", "reference"):
        args[key] = json.loads(args[key].read_text())
    report = compare(**args)
    print(json.dumps(report, indent=2, allow_nan=False))
    return 0 if report["passes_window"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
