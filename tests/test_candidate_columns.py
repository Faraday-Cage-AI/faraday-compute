from itertools import permutations
from random import Random

import pytest

from faraday_compute.column_probes import candidate_columns
from faraday_compute.quantity_references import QuantityRow

pytestmark = pytest.mark.benchmark


def row(a, b, c):
    return QuantityRow((("total", a), ("cleared", b), ("pending", c)))


def test_filter_only_by_approved_example_and_explicit_rule():
    sample = row(9, 5, 5)
    rows = [row(7, 3, 12), QuantityRow(tuple(reversed(row(9, 1, 20).fields)))]
    assert candidate_columns(rows, example=sample, expected=(9, 5)) == (
        ("total", "cleared"),
        ("total", "pending"),
    )
    assert candidate_columns(
        rows, example=sample, expected=(9, 5), valid=lambda v: v[0] >= v[1]
    ) == (("total", "cleared"),)
    assert candidate_columns(rows, example=sample, expected=(9, 9)) == ()
    assert candidate_columns(rows, example=sample, expected=(5, 5)) == (
        ("cleared", "pending"),
        ("pending", "cleared"),
    )


def test_one_possible_typo_must_not_break_a_tie():
    sample = row(9, 5, 5)
    for rows in ([row(7, 3, 12)], [row(7, 3, 12), row(7, 4, 12)]):
        assert not candidate_columns(
            rows, example=sample, expected=(9, 5), valid=lambda v: v[0] >= v[1]
        )


def test_candidate_menus_match_exhaustive_reviewed_assignments():
    rng = Random(204)
    for _ in range(100):
        arity = rng.randrange(2, 4)
        example = row(*(rng.randrange(3) for _ in range(3)))
        d = dict(example.fields)
        amounts = tuple(rng.randrange(3) for _ in range(arity))
        assert candidate_columns([row(1, 2, 3)], example=example, expected=amounts) == tuple(
            labels
            for labels in permutations(sorted(d), arity)
            if tuple(d[k] for k in labels) == amounts
        )


def test_cartons_check_every_row_and_keep_indistinguishable_products():
    sample = row(60, 5, 5)
    rows = [row(21, 3, 7), row(19, 4, 4)]

    def feasible(values):
        return values[0] >= values[1] * values[2]

    assert len(candidate_columns(rows, example=sample, expected=(60, 5, 5), valid=feasible)) == 2
    assert not candidate_columns(
        rows + [row(5, 2, 10), row(6, 3, 9)], example=sample, expected=(60, 5, 5), valid=feasible
    )


@pytest.mark.parametrize(
    "bad",
    [
        {"rows": []},
        {"rows": [None]},
        {"rows": [row(2, 3, 4)] * 1025},
        {"rows": [QuantityRow((("other", 1), ("field", 2)))]},
        {"example": None},
        {"expected": (1,)},
        {"expected": (3, False)},
        {"expected": (4, -1)},
        {"expected": [3, 2]},
        {"valid": False},
        {"valid": lambda v: True if v == (3, 2) else 1},
        {"valid": lambda v: False},
    ],
)
def test_refuse_invalid_source_and_invariant(bad):
    args = dict(rows=[row(5, 2, 4)], example=row(3, 2, 1), expected=(3, 2))
    with pytest.raises(ValueError):
        candidate_columns(**(args | bad))


def test_refuse_excess_work_before_evaluating_a_rule():
    wide = QuantityRow(tuple((chr(i), 1) for i in range(65, 91)))
    with pytest.raises(ValueError, match="100000"):
        candidate_columns(
            [wide] * 10,
            example=wide,
            expected=(1, 1, 1),
            valid=lambda _: pytest.fail("ran the rule"),
        )
