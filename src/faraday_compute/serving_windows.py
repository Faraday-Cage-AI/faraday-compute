"""Plan the lowest billed time for a known queue on one GPU at a fixed rate."""

from collections.abc import Sequence
from dataclasses import dataclass


@dataclass(frozen=True, slots=True)
class BatchWindow:
    """Relative to the planning horizon. Duration excludes engine setup."""

    ready_ms: int
    duration_ms: int
    deadline_ms: int


@dataclass(frozen=True, slots=True)
class Lease:
    """Jobs [first, end) share one engine. Release at stop_ms even with a billing floor."""

    first: int
    end: int
    start_ms: int
    stop_ms: int
    billed_ms: int


@dataclass(frozen=True, slots=True)
class ServingPlan:
    leases: tuple[Lease, ...]
    starts_ms: tuple[int, ...]
    active_ms: int
    setup_ms: int
    idle_ms: int
    minimum_topup_ms: int

    @property
    def billed_ms(self) -> int:
        return self.active_ms + self.setup_ms + self.idle_ms + self.minimum_topup_ms


def _check_ms(name, value, minimum=0):
    if type(value) is not int or value < minimum:
        raise ValueError(f"{name} must be an integer of at least {minimum} ms")


def plan_serving_windows(
    jobs: Sequence[BatchWindow], *, setup_ms: int, minimum_ms: int = 0
) -> ServingPlan | None:
    """Minimize billed milliseconds, breaking ties in favor of fewer starts.

    Preserve job order and batch boundaries. Assume one compatible model, one
    device, fixed job times, and a known schedule. Prewarming is allowed from
    time zero. Each lease pays setup, work and gaps, with a billing minimum
    even if released early. Return None if any deadline is impossible.
    No cloud resources are allocated.
    """
    _check_ms("setup_ms", setup_ms)
    _check_ms("minimum_ms", minimum_ms)
    if not isinstance(jobs, Sequence) or not 1 <= len(jobs) <= 1024:
        raise ValueError("Provide 1 to 1024 scheduled batches")
    jobs = tuple(jobs)
    work = [0]
    lower = []
    upper = []
    for job in jobs:
        if not isinstance(job, BatchWindow):
            raise ValueError("Expected a BatchWindow for each job")
        _check_ms("ready_ms", job.ready_ms)
        _check_ms("duration_ms", job.duration_ms, 1)
        _check_ms("deadline_ms", job.deadline_ms)
        # Subtract cumulative work from each start. The remaining offsets
        # must be nondecreasing, and their differences are gaps between jobs.
        lower.append(max(lower[-1] if lower else setup_ms, job.ready_ms - work[-1]))
        work.append(work[-1] + job.duration_ms)
        upper.append(job.deadline_ms - work[-1])

    for i in range(len(jobs) - 2, -1, -1):
        upper[i] = min(upper[i], upper[i + 1])
    if any(a > b for a, b in zip(lower, upper, strict=True)):
        return None

    # For a lease [i, end), delaying its first job up to upper[i] can remove
    # all gaps except lower[end - 1] - upper[i] when that difference is positive.
    # best[end] records (bill, starts, last partition point) for the prefix.
    best = [(0, 0, 0)]
    for end in range(1, len(jobs) + 1):
        candidates = []
        for i, (paid, count, _) in enumerate(best):
            idle = max(0, lower[end - 1] - upper[i])
            span = setup_ms + work[end] - work[i] + idle
            candidates.append((paid + max(minimum_ms, span), count + 1, i))
        best.append(min(candidates))

    starts = [0] * len(jobs)
    leases = []
    end = len(jobs)
    while end:
        first = best[end][2]
        offset = min(upper[first], lower[end - 1])
        for i in range(first, end):
            starts[i] = work[i] + max(offset, lower[i])
        start = starts[first] - setup_ms
        stop = starts[end - 1] + jobs[end - 1].duration_ms
        # A gap shorter than setup cannot be optimal. Merging those
        # leases would cost no more and require one fewer engine start.
        if leases and stop > leases[-1].start_ms:
            raise RuntimeError("Overlapping GPU leases")
        leases.append(Lease(first, end, start, stop, max(minimum_ms, stop - start)))
        end = first

    reserved = sum(lease.stop_ms - lease.start_ms for lease in leases)
    setup = len(leases) * setup_ms
    return ServingPlan(
        tuple(reversed(leases)),
        tuple(starts),
        work[-1],
        setup,
        reserved - work[-1] - setup,
        best[-1][0] - reserved,
    )
