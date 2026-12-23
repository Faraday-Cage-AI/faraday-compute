"""Offline operator check for public orders. No deployment or customer authorization."""

import argparse
import hashlib
import json
import sys

from . import continuation, gpu, isolated_switch, outage, replica, traffic
from . import recovered_orders as orders
from .isolated_switch import require


def verify_sources(drill, saved):
    """Use a trusted, completed drill receipt separate from the evaluation response."""
    expected = set(orders.BRANCHES)
    require(
        drill["synthetic"] is True
        and drill["denied_all_down"] is True
        and drill["scope_denials"] == 5
        and drill["ownership_conflicts"] == 6
        and sorted(drill["released"]) == sorted(expected)
        and set(drill["checkpoint"]) == set(saved) == expected,
        "Incomplete isolation evidence",
    )
    training, truth = outage.identity()
    devices = set()
    for provider in orders.BRANCHES:
        child = provider != "aws"
        part = saved[provider]
        row = drill["checkpoint"][provider]
        devices.add(isolated_switch.device(part, provider))
        outage.verify_step(part, saved["aws"] if child else None, provider, int(child), training)
        held_out = part["held_out"]
        require(
            row["receipt"] == hashlib.sha256(outage.encoded(part)).hexdigest()
            and row["cursor"] == (1 + int(child)) * continuation.STEPS
            and row["sha256"] == part["checkpoint"]["sha256"]
            and row["restored"] == part["restored"]
            and len(held_out) == len(truth)
            and all(x in ("ship", "hold") for x in held_out)
            and traffic.score(truth, range(len(truth)), held_out) == (row["correct"], row["unsafe"])
            and row["correct"] >= 90
            and row["unsafe"] <= 3,
            "Unmatched recovery receipt",
        )
    require(len(devices) == len(expected), "Repeated training device")


def review(drill, saved, result):
    verify_sources(drill, saved)
    fixture = orders.fresh()
    comparisons = result["comparisons"]
    require(
        result["adapter"] == replica.ADAPTER
        and result["gpu"] == traffic.DEVICES["modal"]
        and result["fixture"] == gpu.digest(fixture)
        and result["order_count"] == orders.COUNT
        and result["batch_size"] == orders.WIDTH
        and set(comparisons) == {"original", *orders.BRANCHES},
        "Unexpected evaluation",
    )
    isolated_switch.process_device(result["isolation"])
    checked = {}
    for name in ("original", *orders.BRANCHES):
        row = comparisons[name]
        digest = saved["aws"]["before"] if name == "original" else saved[name]["after"]
        require(
            row["sha256"] == digest and set(row["views"]) == {"raw", "balance"},
            "Wrong projection or incomplete evaluation",
        )
        metrics = {}
        reasons = []
        for view in ("raw", "balance"):
            entry = row["views"][view]
            score = orders.score(fixture, entry["labels"], entry["batch_ms"])
            require(
                outage.encoded(score) == outage.encoded(entry["metrics"]), "Unconfirmed metrics"
            )
            metrics[view] = score
            if score["false_ship"]:
                reasons.append(f"{view}.false_ship")
            if score["correct"] * 96 < 90 * orders.COUNT:
                reasons.append(f"{view}.below_drill_accuracy")
            if (
                name != "original"
                and score["correct"] < checked["original"]["metrics"][view]["correct"]
            ):
                reasons.append(f"{view}.regression")
        checked[name] = dict(metrics=metrics, blockers=reasons)
    return checked


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--candidate", required=True, choices=orders.BRANCHES)
    args = parser.parse_args()
    try:
        payload = sys.stdin.buffer.read(4 * continuation.LIMIT + 1)
        require(len(payload) <= 4 * continuation.LIMIT, "Oversize evidence")
        checked = review(**json.loads(payload))
    except (KeyError, IndexError, TypeError, ValueError, OverflowError, RecursionError):
        sys.exit("Incomplete or inconsistent recovery evidence")
    print(json.dumps(checked, allow_nan=False))
    if checked[args.candidate]["blockers"]:
        sys.exit("Candidate failed the synthetic order check")


if __name__ == "__main__":
    main()
