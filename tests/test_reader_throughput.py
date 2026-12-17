"""The optimized path must select the same positions, even on ties."""

import itertools
import random

import pytest

from faraday_compute.efficiency import phrases, record_cpu, records


class Positions:
    def execute(self, op, slots):
        return op, slots


def test_assignment_keeps_first_optimum_with_duplicate_scores():
    rng = random.Random(125)
    for n in range(2, 10):
        for op, name in enumerate(records.OPERATIONS):
            size = 2 if name == "repair" else 3
            for _ in range(40):
                rank = [[rng.choice([-1, 0, 0, 1, 2, 3]) for _ in range(3)] for _ in range(n)]
                # Exhaustive reference includes candidates beyond the short list.
                choices = [
                    sorted(range(n), key=lambda i: rank[i][j], reverse=True) for j in range(size)
                ]
                winner = max(
                    (s for s in itertools.product(*choices) if len(set(s)) == size),
                    key=lambda s: sum(rank[i][j] for j, i in enumerate(s)),
                    default=None,
                )
                expected = (name, winner) if winner else None
                assert record_cpu.execute(Positions(), op, rank) == expected


@pytest.mark.parametrize("roles", [False, True])
def test_clauses_keep_all_words_and_each_quantity_window(roles):
    r = records.Record.parse(
        "Kit PR-10290\n12 | shelf 13 ready | returns pending 3 | 4 per 6 | a b c 7 d e f"
    )
    (body, title), fields = phrases.groups(r, by_operation=roles)
    assert title == ["kit", "id"]
    assert body == "kit id shelf ready returns pending per a b c d e f".split()
    assert [f[1] for f in fields] == [
        [],
        ["shelf", "ready"],
        ["returns", "pending"],
        ["per"],
        ["per"],
        ["b", "c", "d", "e"],
    ]
    if roles:
        assert [f[2] for f in fields] == [1, 1, 1, 2, 2, 1]


@pytest.mark.parametrize("offset,size", [(0, 4), (8, 3), (26, 3)])
def test_accumulation_preserves_order_scaling_and_unknown_words(offset, size):
    import math

    rng = random.Random(321)
    weights = {key: [rng.uniform(-2, 2) for _ in range(32)] for key in ("a", "b", "c")}
    pair = (["b", "a", "c", "a", "b", "rare"], ["b", "c", "b"])
    expected = [0.0] * size
    for j, words in enumerate(pair):
        scale = 1.0 / math.sqrt(len(words))
        for word in words:
            if word in weights:
                for k in range(size):
                    expected[k] += weights[word][offset + j * size + k] * scale
    assert phrases._pool(pair, weights, offset, size) == expected
