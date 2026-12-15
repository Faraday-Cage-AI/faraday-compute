import math
import runpy
from pathlib import Path

import pytest

mod = runpy.run_path(str(Path(__file__).parents[1] / "examples/batch_margin.py"))
replay = mod["replay"]
compare = mod["compare"]


class Clock:
    now = 0.0

    def advance(self, t):
        self.now += t

    def __call__(self):
        return self.now


def probe(fn, clock, **opts):
    return replay(range(8), fn, clock=clock, sleep=clock.advance, rate=8, **opts)


def test_dynamic_batches_charge_wait_and_idle():
    result = probe(list, Clock(), width=3, wait_ms=250, queue_ms=300)
    assert result["batches"] == 3
    assert result["outputs"] == list(range(8))
    assert result["p95_ms"] == 250
    assert result["seconds"] == 1
    idle = probe(list, Clock(), width=1, wait_ms=0, queue_ms=1)
    assert idle["seconds"] == 1
    assert idle["completed_per_s"] == 8


def test_decimal_boundary_includes_arrival_at_the_cutoff():
    clock = Clock()
    clock.now = 1.0
    result = replay(
        range(3),
        list,
        rate=10,
        width=3,
        wait_ms=200,
        queue_ms=300,
        clock=clock,
        sleep=clock.advance,
    )
    assert result["batches"] == 1
    assert result["outputs"] == [0, 1, 2]
    assert result["seconds"] == pytest.approx(0.3)


def test_slow_model_does_not_throttle_offers():
    clock = Clock()

    def slow(batch):
        clock.advance(0.5)
        return batch

    result = probe(slow, clock, width=1, wait_ms=0, queue_ms=100)
    assert result["outputs"] == [0, None, None, None, 4, None, None, None]
    assert result["completed"] == 2 and result["missed"] == 6
    assert result["p95_ms"] == 500
    assert result["completed_per_s"] == 2


def test_short_response_invalidates_run():
    with pytest.raises(ValueError, match="one output"):
        probe(lambda batch: [], Clock(), width=2, wait_ms=0, queue_ms=3)


def test_bursts_count_idle_gaps_and_recover_each_second():
    clock = Clock()

    def slow(batch):
        clock.advance(0.25)
        return batch

    def run(peak):
        return replay(
            range(8),
            slow,
            rate=4,
            peak_rate=peak,
            width=1,
            wait_ms=0,
            queue_ms=80,
            clock=clock,
            sleep=clock.advance,
        )

    steady = run(None)
    assert steady["missed"] == 0 and run(4) == steady
    burst = run(16)
    assert burst["outputs"] == [0, None, None, 3, 4, None, None, 7]
    assert burst["seconds"] == steady["seconds"] == 2
    assert burst["completed_per_s"] == 2
    assert burst["peak_per_s"] == 16
    assert burst["p95_ms"] == 312.5


def test_burst_batch_cap_and_wait_include_every_scheduled_arrival():
    clock = Clock()
    calls = []

    def batch(group):
        calls.append((clock.now, list(group)))
        return group

    result = probe(batch, clock, peak_rate=16, width=3, wait_ms=250, queue_ms=300)
    assert calls == [(0.125, [0, 1, 2]), (0.3125, [3, 4, 5]), (0.625, [6, 7])]
    assert result["p95_ms"] == 250
    assert result["seconds"] == 1
    assert result["outputs"] == list(range(8))


@pytest.mark.parametrize("peak", [0, 7, True, math.inf, math.nan])
def test_burst_rejects_invalid_rates(peak):
    with pytest.raises(ValueError, match="Peak rate"):
        probe(list, Clock(), peak_rate=peak, width=1, wait_ms=0, queue_ms=100)


@pytest.mark.parametrize("rate", [3, 2.5])
def test_burst_requires_whole_seconds(rate):
    with pytest.raises(ValueError, match="complete seconds"):
        replay(range(8), list, rate=rate, peak_rate=16, width=1, wait_ms=0, queue_ms=100)


def window(correct, cost):
    return {
        "case_hashes": [f"{i:064x}" for i in range(100)],
        "outcomes": [i < correct for i in range(100)],
        "cost_usd": cost,
        "measured": True,
        "held_out": True,
        "p95_ms": 20,
    }


def test_compare_charges_wrong_answers_and_overhead():
    candidate = window(95, 0.18)
    reference = window(90, 0.90)
    result = compare(candidate, reference, extra_per_1k=0.10)
    assert result["passes_window"]
    assert result["price_per_1000_correct_usd"] == 8
    assert result["cost_per_1000_correct_usd"] == 2
    assert result["minimum_price_per_1000_correct_usd"] == 4
    assert result["gross_margin"] == 0.75
    assert not compare(candidate, reference, extra_per_1k=0.11)["passes_window"]
    assert not compare(candidate, reference, margin=0.90)["passes_window"]


def test_incomparable_or_missing_data():
    a, b = window(100, 1), window(98, 10)
    with pytest.raises(ValueError, match="must match"):
        compare(a, {**b, "case_hashes": b["case_hashes"][::-1]})
    with pytest.raises(ValueError, match="every offered"):
        compare(a, {**b, "outcomes": [True]})
    with pytest.raises(ValueError, match="zero"):
        compare(window(0, 0.50), b)
    with pytest.raises(ValueError):
        compare(a, {**b, "cost_usd": float("inf")})


def test_late_skipped_replayed_ties_and_projected_costs_do_not_qualify():
    a, b = window(99, 1), window(98, 10)
    assert compare(a, b)["passes_window"]
    for change in (
        {"p95_ms": 1001},
        {"outcomes": [True] * 99 + [None]},
        {"held_out": False},
        {"measured": False},
        {"outcomes": b["outcomes"]},
    ):
        assert not compare({**a, **change}, b)["passes_window"]
    a["case_hashes"][1] = b["case_hashes"][1] = a["case_hashes"][0]
    assert not compare(a, b)["passes_window"]
