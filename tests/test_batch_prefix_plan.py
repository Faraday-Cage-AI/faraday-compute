"""The grouping plan should save the most repeated tokens, regardless of row order."""

import random

from faraday_compute.batch_prefix import PrefixPlan, plan_mixed_prefixes, plan_prefixes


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


def test_different_instructions_share_a_cache_width_but_not_a_source():
    rows = [[2] * 160 + [9 + i] * 5 for i in range(3)]
    rows.extend([3] * 112 + [20 + i] * 5 for i in range(3))
    rows.extend([[], [7] * 49])
    plan = plan_mixed_prefixes(rows)
    assert plan.width == 160
    assert plan.cuts == (160, 160, 160, 112, 112, 112, 0, 49)
    assert plan.owners == (0, 0, 0, 1, 1, 1, 3, 2)
    assert plan.sources == (0, 3, 7, 6)


def test_padding_cannot_trigger_mixed_prefill_or_count_as_a_real_match():
    assert plan_mixed_prefixes([[2] * 63] * 10 + [[7] * 600]) is None
    assert plan_mixed_prefixes([[2] * 149] * 4 + [[7] * 500]) is None
    assert plan_mixed_prefixes([[2] * 112] * 5 + [[7] * 500]).width == 500
    assert plan_mixed_prefixes([[1] * 300, [1] * 300, [1] * 300]) is None
    assert plan_mixed_prefixes([[1] * 256] * 8) == plan_prefixes([[1] * 256] * 8)


def test_random_ragged_plans_preserve_tokens_owners_and_previous_savings():
    rng = random.Random(78037)
    varied = 0
    for _ in range(160):
        rows = []
        for i in range(rng.randint(4, 32)):
            prefix = rng.choice([0, 1, 61, 68, 130, 190])
            rows.append([prefix % 8] * prefix + [10 + i] * rng.randint(0, 30))
        rng.shuffle(rows)
        limit = min(map(len, rows))
        old = plan_prefixes([r[:limit] for r in rows])
        plan = plan_mixed_prefixes(rows)
        if plan is None:
            assert old is None
            continue
        if old:
            assert plan.width * (len(rows) - len(plan.sources)) >= old.width * (
                len(rows) - len(old.sources)
            )
        varied += bool(plan.cuts)
        cuts = plan.cuts or (plan.width,) * len(rows)
        remaining = max(map(len, rows)) - plan.width
        assert len(cuts) == len(plan.owners) == len(rows)
        assert set(plan.owners) == set(range(len(plan.sources)))
        saved = 0
        for i, (r, cut, owner) in enumerate(zip(rows, cuts, plan.owners, strict=True)):
            source = plan.sources[owner]
            assert plan.owners[source] == owner
            assert 0 <= cut <= min(plan.width, len(r))
            assert len(r) - cut <= remaining
            assert cut == cuts[source] and r[:cut] == rows[source][:cut]
            if i != source:
                assert cut >= 64
                saved += cut
        assert saved >= 448
    assert varied > 40
