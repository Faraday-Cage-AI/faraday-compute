"""Independent small schedules check time shifts as well as engine restarts."""

import itertools
import random

import pytest

from faraday_compute.serving_windows import BatchWindow, Lease, plan_serving_windows

pytestmark = pytest.mark.benchmark


def _brute_force(jobs, setup, floor):
    windows = [range(j.ready_ms, j.deadline_ms - j.duration_ms + 1) for j in jobs]
    best = None
    for starts in itertools.product(*windows):
        stops = [t + j.duration_ms for t, j in zip(starts, jobs, strict=True)]
        if starts[0] < setup or any(a < b for a, b in zip(starts[1:], stops, strict=False)):
            continue
        for flags in itertools.product([False, True], repeat=len(jobs) - 1):
            if any(flag and starts[i + 1] - stops[i] < setup for i, flag in enumerate(flags)):
                continue
            first = 0
            cost = 0
            for i, end in enumerate((*flags, True)):
                if end:
                    cost += max(floor, setup + stops[i] - starts[first])
                    first = i + 1
            result = cost, sum(flags) + 1
            if best is None or result < best:
                best = result
    return best


def test_plan_matches_exhaustive_schedules():
    rng = random.Random(48)
    feasible = 0
    for _ in range(800):
        setup = rng.randrange(4)
        floor = rng.randrange(11)
        jobs = []
        for i in range(rng.randint(1, 5)):
            ready = 3 * i + rng.randrange(5)
            duration = rng.randint(1, 4)
            jobs.append(BatchWindow(ready, duration, ready + duration + rng.randrange(4)))
        plan = plan_serving_windows(jobs, setup_ms=setup, minimum_ms=floor)
        expected = _brute_force(jobs, setup, floor)
        if plan is None:
            assert expected is None
            continue
        feasible += 1
        assert (plan.billed_ms, len(plan.leases)) == expected
        assert sum(x.billed_ms for x in plan.leases) == plan.billed_ms
        assert plan.setup_ms == setup * len(plan.leases)
        assert plan.active_ms == sum(j.duration_ms for j in jobs)
        assert plan.idle_ms >= 0 and plan.minimum_topup_ms >= 0
        assert len(plan.starts_ms) == len(jobs)
        cursor = index = 0
        for lease in plan.leases:
            assert cursor <= lease.start_ms
            assert index == lease.first < lease.end
            cursor = lease.start_ms + setup
            assert cursor == plan.starts_ms[index]
            for i in range(index, lease.end):
                assert max(cursor, jobs[i].ready_ms) <= plan.starts_ms[i]
                cursor = plan.starts_ms[i] + jobs[i].duration_ms
                assert cursor <= jobs[i].deadline_ms
            assert cursor == lease.stop_ms
            assert lease.billed_ms == max(floor, cursor - lease.start_ms)
            index = lease.end
        assert index == len(jobs)
    assert 100 < feasible < 800


def test_defer_ready_work_and_release_after_a_burst():
    plan = plan_serving_windows(
        [BatchWindow(0, 10, 60), BatchWindow(60, 10, 120), BatchWindow(200, 10, 210)],
        setup_ms=20,
        minimum_ms=35,
    )
    assert plan.starts_ms == (50, 60, 200)
    assert plan.leases == (Lease(0, 2, 30, 70, 40), Lease(2, 3, 180, 210, 35))
    assert (plan.active_ms, plan.setup_ms, plan.idle_ms, plan.minimum_topup_ms) == (30, 40, 0, 5)
    assert plan.billed_ms == 75


def test_fixed_windows_and_minimum_change_the_choice():
    jobs = [BatchWindow(10, 10, 20), BatchWindow(40, 10, 50)]
    assert plan_serving_windows(jobs, setup_ms=11) is None
    assert len(plan_serving_windows(jobs, setup_ms=10).leases) == 2
    plan = plan_serving_windows(jobs, setup_ms=10, minimum_ms=25)
    assert plan.leases == (Lease(0, 2, 0, 50, 50),)
    assert plan.idle_ms == 20
    assert plan.minimum_topup_ms == 0


def test_large_queue_and_tight_deadline():
    jobs = [BatchWindow(0, 1, 1024)] * 1024
    assert plan_serving_windows(jobs, setup_ms=0).starts_ms == tuple(range(1024))
    assert plan_serving_windows(jobs, setup_ms=1) is None
    with pytest.raises(ValueError):
        plan_serving_windows(jobs + jobs, setup_ms=0)


@pytest.mark.parametrize("bad", [-1, True, 0.5, "10", None])
def test_reject_invalid_time_even_after_an_impossible_job(bad):
    job = BatchWindow(0, 1, 0)
    for wrong in [BatchWindow(bad, 1, 1), BatchWindow(0, bad, 1), BatchWindow(0, 1, bad), None]:
        with pytest.raises(ValueError):
            plan_serving_windows([job, wrong], setup_ms=0)
    with pytest.raises(ValueError):
        plan_serving_windows([job], setup_ms=bad)
    with pytest.raises(ValueError):
        plan_serving_windows([job], setup_ms=0, minimum_ms=bad)


def test_reject_empty_queue_or_zero_work():
    with pytest.raises(ValueError):
        plan_serving_windows([], setup_ms=0)
    with pytest.raises(ValueError):
        plan_serving_windows([BatchWindow(0, 0, 1)], setup_ms=0)
