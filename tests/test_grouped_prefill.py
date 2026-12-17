"""Exercise exact row mapping, billing counters and the staged sweep options."""

import random

import pytest

from faraday_compute.efficiency.plan import batches, extra_modes, padded


def test_shared_instruction_layout_keeps_row_content_and_true_cost():
    rows = [[4] * 28 + [j % 2] * 12 + [j] for j in range(8)]
    (block,) = batches(rows, 8, "grouped")
    assert block.prefix == 40 and len(block.initial(rows)) == 2
    assert block.reused_tokens == 6 * 40
    (single,) = batches(rows, 8, "adaptive")
    assert single.reused_tokens == 7 * 28
    assert block.reused_tokens > single.reused_tokens
    assert block.sources == (0,) * 4 + (1,) * 4


def test_does_not_split_a_better_common_prefix_or_cache_a_whole_prompt():
    rows = [[9] * 28 + [i % 2, i] for i in range(8)]
    (block,) = batches(rows, 8, "grouped")
    assert not block.sources and block.prefix == 28
    assert block.reused_tokens == 7 * 28
    copies = [row for i in range(2) for row in [[i] * 31] * 5]
    (block,) = batches(copies, 16, "grouped")
    assert len(block.initial(copies)) == 2 and block.prefix == 30
    assert all(len(tail) == 1 for tail in padded(copies, block, -1))


def test_fuzzed_grouping_reconstructs_each_unpadded_input():
    rng = random.Random(9217)
    for _ in range(80):
        rows = [
            [8] * rng.randrange(0, 3)
            + [rng.randrange(3)] * 21
            + [rng.randrange(32) for _ in range(rng.randrange(1, 60))]
            for _ in range(rng.randrange(1, 85))
        ]
        recovered = {}
        for block in batches(rows, rng.choice([1, 4, 8, 16, 32]), "grouped", limit=512, output=8):
            initial = block.initial(rows)
            mapping = block.sources or (0,) * len(block.indices)
            tails = padded(rows, block, -1)
            assert (block.prefix + len(tails[0]) + 8) * len(tails) <= 512
            assert block.reused_tokens == block.prefix * (len(block.indices) - len(initial))
            for i, src, tail in zip(block.indices, mapping, tails, strict=True):
                assert tail[-1] != -1 and i not in recovered
                recovered[i] = initial[src] + [v for v in tail if v != -1]
        assert [recovered[i] for i in range(len(rows))] == rows


def test_sagemaker_groups_only_requested_passes():
    assert extra_modes({}) == []
    assert extra_modes({"mixed_decode": True}) == ["compact", "adaptive"]
    assert extra_modes({"grouped_prefill": True}) == ["adaptive", "grouped"]
    assert extra_modes({"mixed_decode": True, "grouped_prefill": True}) == [
        "compact",
        "adaptive",
        "grouped",
    ]
    with pytest.raises(ValueError):
        extra_modes({"grouped_prefill": 1})
