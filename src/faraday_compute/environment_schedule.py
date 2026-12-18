"""Deterministic endpoint batches; repeat trials do not add independent examples."""

import random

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
