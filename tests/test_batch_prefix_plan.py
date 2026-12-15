"""The grouping plan should save the most repeated tokens, regardless of row order."""

import random

from faraday_compute.batch_prefix import PrefixPlan, plan_prefixes


def test_allow_multiple_prefixes_and_restore_order_at_threshold():
    a, b = [17] * 112, [36] * 112
    assert plan_prefixes([a, b, b, a, b]) is None
    assert plan_prefixes([a, b, b, a, b, b]) == PrefixPlan(112, (0, 1), (0, 1, 1, 0, 1, 1))
    assert plan_prefixes([a[:63]] * 32) is None
    assert plan_prefixes([[2] * 500] * 3) is None


def test_choose_shallower_depth_on_ties_and_discard_prompts():
    a = [8] * 160
    batch = [a + [i] * 120 for i in (10, 7, 8, 8, 8, 7, 9, 9)]
    # At 160 tokens there are seven matches, at 280 there are four.
    plan = plan_prefixes(batch)
    assert plan == PrefixPlan(160, (0,), (0,) * 8)
    batch[0].clear()
    assert plan.sources == (0,) and plan.width == 160


def test_agrees_with_exhaustive_search_across_realistic_batch_shapes():
    rng = random.Random(3489)
    for _ in range(50):
        count = rng.randint(4, 32)
        width = rng.randint(70, min(300, 8192 // count - 1))
        root = rng.randrange(0, width - 1)
        fork = rng.randrange(root, width)
        rows = [
            [9] * root + [rng.randrange(4)] * (fork - root) + [i] * (width - fork)
            for i in range(count)
        ]
        rng.shuffle(rows)
        saved, negative = max(
            (size * (count - len({tuple(row[:size]) for row in rows})), -size)
            for size in range(64, width + 1)
        )
        plan = plan_prefixes(rows)
        if saved < 448:
            assert plan is None
            continue
        assert plan.width == -negative
        assert (count - len(plan.sources)) * plan.width == saved
        assert len(plan.owners) == count
        assert len(set(plan.sources)) == len(plan.sources)
        for row, i in zip(rows, plan.owners, strict=True):
            assert rows[plan.sources[i]][: plan.width] == row[: plan.width]
