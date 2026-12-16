"""Open-loop serving measurements. Durations include queueing, quiet gaps and drain."""

import asyncio
import math
import random
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass


def _positive(value, name, *, zero=False):
    if type(value) not in (int, float) or not math.isfinite(value) or value < 0:
        raise ValueError(name)
    if not zero and value == 0:
        raise ValueError(name)


def arrivals(
    count: int, seconds: float, *, seed: int, weights: Sequence[float] = (1, 3, 0, 1, 2, 1)
) -> list[float]:
    """Draw fixed-count arrivals from equal-length windows with relative intensities."""
    if type(count) is not int or not 1 <= count <= 100_000:
        raise ValueError("count")
    _positive(seconds, "seconds")
    for weight in weights:
        _positive(weight, "weight", zero=True)
    if not weights or not any(weights):
        raise ValueError("weights")
    rng = random.Random(seed)
    slots = rng.choices(range(len(weights)), weights=weights, k=count)
    return sorted((slot + rng.random()) / len(weights) * seconds for slot in slots)


@dataclass(frozen=True)
class Completion:
    """One delivered response. Return None for a timeout, error or length limit."""

    prompt: int
    output: int
    cached: int | None = None
    correct: bool | None = None

    def __post_init__(self):
        if type(self.prompt) is not int or type(self.output) is not int:
            raise ValueError("integer token counts required")
        if self.cached is not None and (
            type(self.cached) is not int or not 0 <= self.cached <= self.prompt
        ):
            raise ValueError("invalid cache usage")
        if self.prompt < 1 or self.output < 1:
            raise ValueError("invalid usage")
        if self.correct is not None and type(self.correct) is not bool:
            raise ValueError("invalid grade")


@dataclass(frozen=True)
class Observation:
    arrival: float
    finished: float
    result: Completion | None


async def replay(
    offsets: Sequence[float],
    send: Callable[[int], Awaitable[Completion | None]],
    *,
    concurrency: int = 256,
    timeout: float = 15,
) -> list[Observation]:
    """Dispatch from a fixed clock, retaining the original arrival even when overloaded.

    The timeout includes waiting for a client slot. Convert transport failures to
    None in the caller. Unexpected exceptions cancel the replay, including siblings.
    """
    if type(concurrency) is not int or concurrency < 1:
        raise ValueError("concurrency")
    _positive(timeout, "timeout")
    if not 1 <= len(offsets) <= 100_000:
        raise ValueError("schedule size")
    previous = 0
    for offset in offsets:
        _positive(offset, "offset", zero=True)
        if offset < previous:
            raise ValueError("schedule must be ordered")
        previous = offset
    clock = asyncio.get_running_loop().time
    slots = asyncio.Semaphore(concurrency)
    start = clock()

    async def request(i, arrival):
        deadline = start + arrival + timeout
        result = None
        try:
            async with asyncio.timeout_at(deadline), slots:
                if clock() < deadline:
                    result = await send(i)
        except TimeoutError:
            pass
        end = clock()
        return Observation(arrival, end - start, result if end <= deadline else None)

    tasks = []
    async with asyncio.TaskGroup() as group:
        for i, arrival in enumerate(offsets):
            delay = start + arrival - clock()
            if delay > 0:
                await asyncio.sleep(delay)
            tasks.append(group.create_task(request(i, arrival)))
    return [task.result() for task in tasks]


def summarize(rows: Sequence[Observation], seconds: float) -> dict:
    """Report all arrivals, with zero revenue for failed requests."""
    _positive(seconds, "seconds")
    if not rows:
        raise ValueError("empty replay")
    for row in rows:
        _positive(row.arrival, "arrival", zero=True)
        _positive(row.finished, "finished", zero=True)
        if row.arrival >= seconds or row.finished < row.arrival:
            raise ValueError("invalid request timing")
    elapsed = max(seconds, max(row.finished for row in rows))
    times = sorted((row.finished - row.arrival) * 1000 for row in rows)
    delivered = [row.result for row in rows if row.result is not None]
    graded = all(row.correct is not None for row in delivered)
    correct = sum(row.correct is True for row in delivered)
    return {
        "offered": len(rows),
        "completed": len(delivered),
        "failed": len(rows) - len(delivered),
        "seconds": elapsed,
        "drain_s": elapsed - seconds,
        "p50_ms": times[math.ceil(0.50 * len(times)) - 1],
        "p95_ms": times[math.ceil(0.95 * len(times)) - 1],
        "prompt": sum(row.prompt for row in delivered),
        "cached": sum(row.cached for row in delivered)
        if delivered and all(row.cached is not None for row in delivered)
        else None,
        "output": sum(row.output for row in delivered),
        "correct": correct if graded else None,
        "accuracy": correct / len(rows) if graded else None,
    }


def margin(
    run: dict,
    *,
    gpu_hour: float,
    other_hour: float,
    reference_input: float,
    reference_output: float,
    discount: float = 0.5,
    target: float = 0.7,
    startup_s: float = 0,
    session_s: float | None = None,
) -> dict:
    """Compare identical token counts at uncached prices in USD per million.

    session_s is the productive window over which to spread one cold start.
    With no session_s, charge the full cold start to this single observation.
    """
    for name, value in (
        ("gpu_hour", gpu_hour),
        ("seconds", run["seconds"]),
        ("reference_input", reference_input),
        ("reference_output", reference_output),
    ):
        _positive(value, name)
    for name, value in (
        ("other_hour", other_hour),
        ("startup_s", startup_s),
        ("target", target),
        ("discount", discount),
    ):
        _positive(value, name, zero=True)
    if target >= 1 or discount >= 1:
        raise ValueError("discount and target must be below 1")
    if session_s is not None:
        _positive(session_s, "session_s")
    prompt, output = run["prompt"], run["output"]
    if any(type(x) is not int or x < 0 for x in (prompt, output)) or bool(prompt) != bool(output):
        raise ValueError("invalid usage")
    seconds = run["seconds"]
    paid_hours = seconds * (1 + startup_s / (session_s or seconds)) / 3600
    cost = (gpu_hour + other_hour) * paid_hours
    reference = (prompt * reference_input + output * reference_output) / 1_000_000
    revenue = reference * (1 - discount)
    limit = revenue * (1 - target)
    # Solve warm_cost * (1 + startup_s / duration) <= limit at the measured mix.
    # Treat rounding at equality as zero surplus. It cannot fund a cold start.
    warm_cost = (gpu_hour + other_hour) * seconds / 3600
    minimum_session = None
    if not startup_s and warm_cost <= limit:
        minimum_session = 0.0
    elif limit > warm_cost and not math.isclose(limit, warm_cost, rel_tol=1e-14):
        minimum_session = startup_s * warm_cost / (limit - warm_cost)
    return {
        "cost_usd": cost,
        "reference_usd": reference,
        "revenue_usd": revenue,
        "cost_per_million": cost * 1_000_000 / (prompt + output) if revenue else None,
        "margin": 1 - cost / revenue if revenue else None,
        "headroom_usd_per_paid_hour": limit / paid_hours - gpu_hour - other_hour,
        "max_cost_per_million": limit * 1_000_000 / (prompt + output) if revenue else None,
        "required_throughput_ratio": cost / limit if limit else None,
        "minimum_session_s": minimum_session,
        "meets_cost_target": bool(revenue and cost <= limit),
    }
