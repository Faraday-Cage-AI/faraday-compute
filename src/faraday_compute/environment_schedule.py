"""Deterministic endpoint batches; repeat trials do not add independent examples."""

import random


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
        for model in models:
            result.append(
                {
                    "id": len(result),
                    "model": model,
                    "phase": phase,
                    "repetition": repetition,
                    "task_ids": [task["id"] for task in selected],
                    "maximum_requests": sum(len(task["calls"]) + 1 for task in selected),
                }
            )
    return result
