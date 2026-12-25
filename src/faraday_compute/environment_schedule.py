"""Deterministic endpoint batches; repeat trials do not add independent examples."""

import random
from fractions import Fraction

from .environment_checks import ComparisonBlocked, issue

BATCH_SIZE = 20


def selected_tasks(tasks, limit):
    selected = tasks if limit == "all" else tasks[:limit]
    if len(selected) > 256:
        raise ComparisonBlocked([issue("comparison_allowance")])
    return selected


def batches(tasks, spec):
    rng = random.Random(spec.seed)
    load = spec.repetitions > 1 or spec.concurrency > 1 or spec.warmup_cases > 0 or spec.seed != 0
    phases = [("warmup", 0)] if spec.warmup_cases else []
    phases.extend(("measured", repetition) for repetition in range(1, spec.repetitions + 1))
    result = []
    for phase, repetition in phases:
        selected, models = list(tasks), list(spec.models)
        if load:
            rng.shuffle(selected)
            rng.shuffle(models)
        if phase == "warmup":
            selected = selected[: spec.warmup_cases]
        # Both endpoints see the same block before moving on to the next.
        for start in range(0, len(selected), BATCH_SIZE):
            block = selected[start : start + BATCH_SIZE]
            for model in models:
                result.append(
                    {
                        "id": len(result),
                        "model": model,
                        "phase": phase,
                        "repetition": repetition,
                        "task_ids": [task["id"] for task in block],
                        "maximum_requests": sum(len(task["calls"]) + 1 for task in block),
                    }
                )
    return result


def pacing_expiry(schedule, spec):
    """Find the first batch that cannot finish even with instantaneous replies."""
    if not spec.requests_per_minute:
        return None
    # Both engines dispatch one batch at a time. Between batches, one
    # endpoint's cooldown can overlap work on another. Exact arithmetic
    # keeps a final dispatch precisely on the deadline out of the plan.
    elapsed = 0
    next_start = {}
    for batch in schedule:
        name = batch["model"]
        rate = spec.requests_per_minute.get(name)
        if not rate or not batch["maximum_requests"]:
            continue
        interval = Fraction(60, rate)
        first = max(elapsed, next_start.get(name, 0))
        elapsed = first + (batch["maximum_requests"] - 1) * interval
        if elapsed >= spec.deadline_seconds:
            return name
        next_start[name] = elapsed + interval
    return None
