from dataclasses import replace

import pytest

from faraday_compute.quantity_outcomes import OutcomeCheck, RecordedOutcome, check_outcomes
from faraday_compute.quantity_references import QuantityRow
from faraday_compute.quantity_scoring import SuggestedLayout

layout = SuggestedLayout(("done", "ordered", "quoted"), ("quoted", "done"))
first = RecordedOutcome(QuantityRow((("ordered", 9), ("quoted", 9), ("done", 5))), 4, True)
second = RecordedOutcome(QuantityRow((("done", 7), ("ordered", 7), ("quoted", 10))), 0, False)


def balance(values):
    left = values[0] - values[1]
    return left, left > 0


def test_local_replay_needs_a_human_review_even_after_a_unique_match():
    assert check_outcomes(layout, [first], calculate=balance) == OutcomeCheck(2, 1, layout)
    result = check_outcomes(layout, [first, second], calculate=balance)
    expected = replace(layout, suggested=("ordered", "done"))
    assert result == OutcomeCheck(1, 1, expected)
    assert result.suggestion != layout
    assert "QuantityRow" not in repr(result) + repr(first)


def test_conflicting_outcome_and_equally_close_matches_have_no_suggestion():
    conflict = replace(first, decision=False)
    assert check_outcomes(layout, [first, conflict], calculate=balance) == OutcomeCheck(0, 0, None)
    wrong = replace(layout, suggested=("done", "quoted"))
    assert check_outcomes(wrong, [first], calculate=balance) == OutcomeCheck(2, 2, None)
    assert check_outcomes(wrong, [second, first], calculate=balance).suggestion == replace(
        layout, suggested=("ordered", "done")
    )


def test_three_targets_keep_order_even_when_arithmetic_is_symmetric():
    proposal = SuggestedLayout(("cases", "ordered", "size"), ("cases", "ordered", "size"))
    history = [RecordedOutcome(QuantityRow((("ordered", 30), ("size", 3), ("cases", 4))), 18, True)]

    def shipped(values):
        left = values[0] - values[1] * values[2]
        return left, left > 0

    result = check_outcomes(proposal, history, calculate=shipped)
    assert result == OutcomeCheck(2, 1, replace(proposal, suggested=("ordered", "cases", "size")))


def test_reject_drift_before_running_the_rule_and_bound_work():
    def never(values):
        pytest.fail("The rule received data before validation finished")

    other = replace(first, row=QuantityRow((("ordered", 5), ("extra", 2), ("done", 3))))
    for bad in ([], [first, None], [first, other], [first] * 1025):
        with pytest.raises(ValueError):
            check_outcomes(layout, bad, calculate=never)
    for names in (("done",), ("done", "done"), ("done", "missing"), ("done", "DONE")):
        with pytest.raises(ValueError):
            check_outcomes(replace(layout, suggested=names), [first], calculate=never)
    headers = tuple("abcdefghijklmnopqrstuv")
    wide = SuggestedLayout(headers, headers[:3])
    item = replace(first, row=QuantityRow(tuple((h, 2) for h in headers)))
    with pytest.raises(ValueError, match="comparisons"):
        check_outcomes(wide, [item] * 12, calculate=never)


@pytest.mark.parametrize("invalid", [None, (), [4, True], (4, 1), (True, True), (4.0, True)])
def test_rule_returns_an_integer_and_a_boolean(invalid):
    with pytest.raises(ValueError, match="integer and a boolean"):
        check_outcomes(layout, [first], calculate=lambda values: invalid)


def test_reject_invalid_recorded_types_and_abort_on_a_failing_rule():
    for args in ({"row": None}, {"quantity": False}, {"decision": 1}):
        with pytest.raises(ValueError):
            replace(first, **args)

    def broken(values):
        raise ArithmeticError

    with pytest.raises(ArithmeticError):
        check_outcomes(layout, [first], calculate=broken)
