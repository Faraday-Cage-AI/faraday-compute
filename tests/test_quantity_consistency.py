from dataclasses import replace
from itertools import permutations

import pytest

import faraday_compute.quantity_consistency as consistency
from faraday_compute.quantity_consistency import (
    ColumnChange,
    ConsistencyCheck,
    check_column_consistency,
)
from faraday_compute.quantity_layouts import ColumnProposal

pytestmark = pytest.mark.benchmark

A = ColumnProposal("one", ("needed", "sent"), ("total", "out", "hold"), ("total", "out"))
B = replace(A, request_id="two", headers=("out", "total", "damaged"))
C = replace(A, request_id="three", headers=("late", "total", "out"), suggested=("late", "out"))


@pytest.mark.parametrize("order", list(permutations((A, B, C))))
def test_conflict_retains_the_original_request_and_suggests_only_changes(order):
    check = check_column_consistency(list(order))
    assert check == ConsistencyCheck("suggestions", (ColumnChange(C, ("total", "out")),))
    assert C.suggested == ("late", "out")
    assert check.changes[0].original.request_id == "three"


def test_reconcile_aliases_and_preserve_target_order():
    def row(x, y, z, choice):
        return ColumnProposal(x + y + z, ("needed", "sent", "pending"), (x, y, z), choice)

    records = [
        row("a", "b", "c", ("a", "b", "c")),
        row("a", "d", "e", ("a", "d", "e")),
        row("f", "b", "e", ("f", "b", "e")),
        row("f", "d", "c", ("f", "c", "d")),
    ]
    assert check_column_consistency(records).changes == (
        ColumnChange(records[-1], ("f", "d", "c")),
    )


def test_no_automatic_decision_on_a_tie():
    swapped = replace(B, suggested=("out", "total"))
    assert check_column_consistency([A, swapped]) == ConsistencyCheck("ambiguous")


def test_no_assignment_that_covers_all_three_pairs():
    rows = [
        ColumnProposal(str(i), A.targets, names, names)
        for i, names in enumerate([("a", "b"), ("b", "c"), ("c", "a")])
    ]
    assert check_column_consistency(rows) == ConsistencyCheck("infeasible")


def test_consistent_including_one_layout_does_not_require_a_search(monkeypatch):
    monkeypatch.setattr(consistency, "_MAX_NODES", 0)
    assert check_column_consistency([A]) == ConsistencyCheck("consistent")
    assert check_column_consistency([A, B]) == ConsistencyCheck("consistent")
    assert check_column_consistency([A, C]) == ConsistencyCheck("limit")


def test_stop_on_excess_alternatives_instead_of_choosing_a_partial_winner():
    independent = [
        ColumnProposal(str(i), A.targets, (k, k + "x"), (k, k + "x"))
        for i, k in enumerate("abcdef")
    ]
    assert check_column_consistency([A, B, C, *independent]) == ConsistencyCheck("limit")


@pytest.mark.parametrize(
    "records",
    [
        None,
        [],
        [None],
        [A] * 65,
        [A, A],
        [A, replace(A, headers=tuple(reversed(A.headers)))],
        [A, replace(B, targets=("sent", "needed"))],
        [replace(A, targets=("needed",))],
        [replace(A, targets=("sent", "sent"))],
        [replace(A, suggested=("total",))],
        [replace(A, suggested=("total", "total"))],
        [replace(A, suggested=("unknown", "out"))],
        [replace(A, suggested=("out", 42))],
        [replace(A, headers=("out", "out", "total"))],
        [replace(A, headers=("qty_due", "qty due", "out", "total"))],
        [replace(A, headers=())],
        [replace(A, headers=list(A.headers))],
        [replace(A, headers=A.headers * 12)],
    ],
)
def test_reject_ambiguous_or_malformed_input(records):
    with pytest.raises(ValueError):
        check_column_consistency(records)
