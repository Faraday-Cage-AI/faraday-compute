from dataclasses import replace
from itertools import permutations

import pytest

from faraday_compute.quantity_consensus import OutcomeSuggestions, suggest_outcomes
from faraday_compute.quantity_outcomes import RecordedOutcome
from faraday_compute.quantity_references import QuantityRow

pytestmark = pytest.mark.benchmark


def difference(values):
    a, b = values
    return a - b, a > b


def shipment(values):
    ordered, boxes, size = values
    remaining = ordered - boxes * size
    return remaining, remaining > 0


def row(a, b, c):
    return QuantityRow((("ordered", a), ("packed", b), ("estimate", c)))


past = [RecordedOutcome(row(9, 5, 9), 4, True), RecordedOutcome(row(7, 7, 10), 0, False)]


def test_symmetric_positions_agree_without_picking_an_arbitrary_column():
    history = [RecordedOutcome(row(20, 2, 10), 0, False), RecordedOutcome(row(29, 3, 7), 8, True)]
    items = [row(18, 2, 6), QuantityRow(tuple(reversed(row(22, 2, 11).fields)))]
    got = suggest_outcomes(history, items, arity=3, calculate=shipment)
    assert got == OutcomeSuggestions(2, 2, ((6, True), (0, False)))
    assert "True" not in repr(got) and "ordered" not in repr(got)


def test_one_essential_history_row_blocks_only_the_ambiguous_results():
    items = [row(15, 5, 15), row(5, 2, 8)]
    full = suggest_outcomes(past, items, arity=2, calculate=difference, guard_omissions=False)
    assert full == OutcomeSuggestions(1, 1, ((10, True), (3, True)))
    # The second historical row also admits the reverse direction (7 - 7).
    guarded = suggest_outcomes(past, [row(5, 5, 5), *items], arity=2, calculate=difference)
    assert guarded == OutcomeSuggestions(1, 3, ((0, False), None, None))


def test_agreement_requires_both_the_amount_and_the_decision():
    def decision(v):
        return v[0], v[0] > v[1]

    history = [RecordedOutcome(row(8, 1, 2), 8, True), RecordedOutcome(row(3, 8, 9), 3, False)]
    result = suggest_outcomes(history, [row(4, 2, 7), row(4, 2, 3)], arity=2, calculate=decision)
    assert result == OutcomeSuggestions(2, 2, (None, (4, True)))


def test_full_contradiction_always_withholds():
    contradictory = [past[0], replace(past[0], decision=False)]
    for guard in (False, True):
        result = suggest_outcomes(
            contradictory, [row(2, 2, 2)], arity=2, calculate=difference, guard_omissions=guard
        )
        assert result == OutcomeSuggestions(0, 0, (None,))


def test_guard_matches_exhaustive_single_omissions():
    rows = [row(3, 3, 4), row(15, 3, 15), row(1, 0, 8)]
    rules = {
        pair: (lambda item, p=pair: difference(tuple(item.fields[i][1] for i in p)))
        for pair in permutations(range(3), 2)
    }
    for history in (past, [*past, RecordedOutcome(rows[0], 0, False)]):
        subsets = [history[:k] + history[k + 1 :] for k in range(len(history))]
        fits = {
            pair
            for subset in subsets
            for pair, rule in rules.items()
            if all(rule(x.row) == (x.quantity, x.decision) for x in subset)
        }
        actual = suggest_outcomes(history, rows, arity=2, calculate=difference)
        assert actual.considered == len(fits)
        for item, result in zip(rows, actual.results, strict=True):
            choices = {rules[pair](item) for pair in fits}
            assert result == (choices.pop() if len(choices) == 1 else None)


@pytest.mark.parametrize("bad", [(1, 1), [1, True], (False, False), None, (3, True, 1)])
def test_bad_rule_is_rejected_on_input_too(bad):
    def malformed(v):
        return bad if 91 in v else difference(v)

    with pytest.raises(ValueError, match="rule"):
        suggest_outcomes(past, [row(91, 2, 4)], arity=2, calculate=malformed)


@pytest.mark.parametrize(
    "override",
    [
        {"history": past[:1]},
        {"history": past * 513},
        {"history": [None, None]},
        {"arity": True},
        {"arity": 4},
        {"guard_omissions": 1},
        {"calculate": None},
        {"rows": []},
        {"rows": [row(1, 2, 3)] * 1025},
        {"rows": [None]},
    ],
)
def test_bound_inputs(override):
    kwargs = dict(history=past, rows=[row(1, 2, 3)], arity=2, calculate=difference)
    with pytest.raises(ValueError):
        suggest_outcomes(**(kwargs | override))


def test_every_layout_checked_before_rule_calls():
    wrong = QuantityRow((("ordered", 7), ("paid", 2), ("estimate", 1)))
    for h, rows in [
        (past, [row(3, 2, 0), wrong]),
        ([*past, RecordedOutcome(wrong, 5, True)], [past[0].row]),
    ]:
        with pytest.raises(ValueError, match="same source"):
            suggest_outcomes(h, rows, arity=2, calculate=lambda _: pytest.fail("too early"))


def test_history_and_input_work_have_separate_limits():
    wide = QuantityRow(tuple((c, 0) for c in "abcdefghijklmnopqrstuvwx"))
    item = RecordedOutcome(wide, 0, False)
    with pytest.raises(ValueError, match="history"):
        suggest_outcomes([item] * 9, [wide], arity=3, calculate=shipment)
    with pytest.raises(ValueError, match="batch"):
        suggest_outcomes([item] * 2, [wide] * 9, arity=3, calculate=shipment)
