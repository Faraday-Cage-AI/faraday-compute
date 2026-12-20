from itertools import combinations, permutations, product
from random import Random

import pytest

from faraday_compute.column_probes import plan_column_probes
from faraday_compute.quantity_references import QuantityRow

pytestmark = pytest.mark.benchmark


def row(a, b, c):
    return QuantityRow((("available", a), ("required", b), ("on hold", c)))


def test_select_before_inference_without_reordering_the_original_input():
    rows = [row(0, 0, 0), row(2, 2, 3), row(2, 4, 8), row(5, 4, 2), row(3, 7, 1)]
    rows[3] = QuantityRow(tuple(reversed(rows[3].fields)))
    plan = plan_column_probes(rows)
    assert plan.indices == (2, 3, 4)
    assert plan.propose({2: (4, 2), 3: None, 4: (7, 3)}, arity=2) == ("required", "available")
    assert plan.propose({2: (4, 2), 3: (5, 5), 4: (7, 3)}, arity=2) == ("required", "available")
    assert "required" not in repr(plan)
    assert plan.propose({2: (4, 2), 3: (5, 4), 4: None}, arity=2) is None
    # The union of bad rows matters, even if each role alone has one bad reply.
    assert plan.propose({2: (4, 8), 3: (5, 5), 4: (7, 3)}, arity=2) is None
    assert plan.propose({2: (2, 2), 3: (5, 5), 4: (3, 3)}, arity=2) is None


def test_separation_can_require_several_rows_even_with_no_errors():
    rows = [row(1, 1, 2), row(2, 3, 2), row(4, 5, 5)]
    assert plan_column_probes(rows, max_errors=0, limit=1) is None
    plan = plan_column_probes(rows, max_errors=0)
    assert plan.indices == (0, 1)
    assert plan.propose({0: (1, 1), 1: (3, 2)}, arity=2) == ("required", "available")
    assert plan.propose({0: (1,), 1: None}, arity=1) is None
    assert plan_column_probes(rows) is None
    assert plan_column_probes([row(2, 2, 4)] * 40) is None


def test_resolve_against_exhaustive_column_assignments():
    rng = Random(754)
    successes = 0
    for _ in range(120):
        rows = [row(*(rng.randrange(3) for _ in range(3))) for _ in range(8)]
        plan = plan_column_probes(rows)
        if not plan:
            continue
        successes += 1
        columns = [name for name, _ in rows[0].fields]
        for x, y in combinations(columns, 2):
            assert (
                sum(dict(rows[i].fields)[x] != dict(rows[i].fields)[y] for i in plan.indices) >= 3
            )
        for expected in permutations(columns, 2):
            values = {i: tuple(dict(rows[i].fields)[k] for k in expected) for i in plan.indices}
            for i in plan.indices:
                for wrong in (None, (999, 999), tuple(reversed(values[i]))):
                    assert plan.propose({**values, i: wrong}, arity=2) == expected
        # Random invalid sets must agree with independent enumeration.
        for _ in range(8):
            samples = {i: rng.choice(list(product(range(3), repeat=2))) for i in plan.indices}
            fits = [
                names
                for names in permutations(columns, 2)
                if sum(
                    tuple(dict(rows[i].fields)[name] for name in names) != v
                    for i, v in samples.items()
                )
                <= 1
            ]
            assert len(fits) <= 1
            assert plan.propose(samples, arity=2) == (fits[0] if fits else None)
    assert successes >= 90


def test_distance_five_and_column_limit():
    keys = "ABCDEFGHIJKLMNOPQRSTUVWXYZ"
    source = QuantityRow(tuple(("slot " + k, i) for i, k in enumerate(keys)))
    plan = plan_column_probes([source] * 1024, max_errors=2)
    assert plan.indices == tuple(range(5))
    assert plan.propose({0: None, 1: None, 2: (25,), 3: (25,), 4: (25,)}, arity=1) == ("slot Z",)


def test_fail_on_invalid_requests():
    x = row(2, 3, 4)
    for rows in [
        [],
        [x] * 1025,
        [None],
        [QuantityRow((("price", 1),))],
        [x, QuantityRow((("a", 3), ("b", 4)))],
    ]:
        with pytest.raises(ValueError):
            plan_column_probes(rows)
    for bad in [dict(max_errors=-1), dict(limit=33), dict(limit=2), dict(max_errors=True)]:
        with pytest.raises(ValueError):
            plan_column_probes([x], **bad)
    probe = plan_column_probes([x], max_errors=0)
    for bad in [{}, {False: (4,)}, {0: (True,)}, {0: (3, 4)}, {0: [-1]}, {0: (10**10,)}]:
        with pytest.raises(ValueError):
            probe.propose(bad, arity=1)
    for n in [True, 0, 4]:
        with pytest.raises(ValueError):
            probe.propose({0: None}, arity=n)


def test_reviewed_order_never_changes_the_set_of_proposed_columns():
    first = row(8, 4, 3)
    probe = plan_column_probes([first], max_errors=0)
    pair = ("required", "available")
    # The reviewed example is independent. Match amounts by column name.
    demo = QuantityRow(tuple(reversed(row(12, 5, 0).fields)))
    assert probe.check_order(pair, example=demo, expected=(12, 5)) == tuple(reversed(pair))
    assert probe.check_order(pair, example=demo, expected=(5, 12)) == pair
    assert probe.check_order(pair, example=demo, expected=(12, 0)) is None
    assert probe.check_order(pair, example=demo, expected=(12, 12)) is None


def test_tied_review_cannot_repair_a_disagreement():
    probe = plan_column_probes([row(1, 2, 3)], max_errors=0)
    demo = row(8, 8, 5)
    columns = ("available", "required", "on hold")
    assert probe.check_order(columns, example=demo, expected=(8, 8, 5)) == columns
    assert probe.check_order(columns, example=demo, expected=(8, 5, 8)) is None


def test_invalid_reviewed_order():
    first = row(3, 2, 1)
    plan = plan_column_probes([first], max_errors=0)
    for names, values in [
        (("missing",), (2,)),
        (("required",), ()),
        (("required",), (True,)),
        (("required", "required"), (2, 2)),
        ([], ()),
    ]:
        with pytest.raises(ValueError):
            plan.check_order(names, example=first, expected=values)
    with pytest.raises(ValueError):
        plan.check_order(("required",), example=QuantityRow((("wrong", 2),)), expected=(2,))
