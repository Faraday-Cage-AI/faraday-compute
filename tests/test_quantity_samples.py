import pytest

from faraday_compute.quantity_references import QuantityRow
from faraday_compute.quantity_samples import SampledColumns, suggest_from_samples

pytestmark = pytest.mark.benchmark


def row(a, b, c):
    return QuantityRow((("reported", a), ("repaired", b), ("reference", c)))


records = [row(13, 13, 9), row(42, 42, 8), row(7, 3, 4)]
ambiguous = {0: (13, 13), 1: (42, 42)}


def nonnegative(v):
    return v[0] >= v[1]


def test_duplicate_numbers_never_resolve_a_tie_without_evidence():
    assert suggest_from_samples(records, ambiguous, arity=2) is None
    assert suggest_from_samples(records, ambiguous, arity=2, valid=lambda _: True) is None
    got = suggest_from_samples(records, ambiguous, arity=2, valid=nonnegative)
    assert got == SampledColumns(("reported", "repaired"), (2, 2), 2, 2)
    assert "reported" not in repr(got)
    assert (
        suggest_from_samples(records + [row(5, 6, 1)], ambiguous, arity=2, valid=nonnegative)
        is None
    )


def test_bad_winner_cannot_be_replaced_by_weaker_assignment():
    bad = {**ambiguous, 2: (3, 7)}
    assert suggest_from_samples(records, bad, arity=2).columns == ("repaired", "reported")
    assert suggest_from_samples(records, bad, arity=2, valid=nonnegative) is None


def test_majorities_include_failures_and_require_distinct_columns():
    assert suggest_from_samples(records, {0: None, 2: (7, 3)}, arity=2) is None
    assert suggest_from_samples(records, {2: (7, 7)}, arity=2) is None
    assert suggest_from_samples(records, {2: (7, 0)}, arity=2) is None
    assert suggest_from_samples(records, {0: None, 1: (42, 42), 2: (7, 3)}, arity=2).votes == (2, 2)


def test_three_roles_and_reordered_columns():
    rev = QuantityRow(tuple(reversed(records[2].fields)))
    result = suggest_from_samples([*records, rev], {2: (4, 7, 3), 3: (4, 7, 3)}, arity=3)
    assert result.columns == ("reference", "reported", "repaired")


@pytest.mark.parametrize(
    "bad",
    [
        {},
        {-1: None},
        {True: (13, 13)},
        {3: None},
        {0: (1,)},
        {0: (1, False)},
        {0: (1, -2)},
        {0: [1, 2]},
    ],
)
def test_invalid_samples(bad):
    with pytest.raises(ValueError):
        suggest_from_samples(records, bad, arity=2)


def test_bad_input_or_invariant_raises():
    with pytest.raises(ValueError, match="boolean"):
        suggest_from_samples(records, ambiguous, arity=2, valid=lambda _: 1)
    with pytest.raises(ValueError, match="layout"):
        suggest_from_samples([*records, QuantityRow((("other", 3),))], ambiguous, arity=2)
    wide = QuantityRow(tuple((s, 0) for s in "abcdefghijklmnopqrstuvwxyz"))
    with pytest.raises(ValueError, match="comparisons"):
        suggest_from_samples([wide] * 9, {0: None}, arity=3)
