"""Names can change across exports. A field ID cannot silently change meaning."""

from dataclasses import replace
from itertools import permutations

import pytest

from faraday_compute.quantity_batch import ReviewedSelection
from faraday_compute.quantity_constraints import ReviewedFields, SourceFields
from faraday_compute.quantity_layouts import ReviewedLayout
from faraday_compute.quantity_references import QuantityRow
from faraday_compute.quantity_scoring import (
    ColumnPages,
    ColumnTask,
    suggest_column_groups,
    suggest_columns,
)

pytestmark = pytest.mark.benchmark


def row(*names):
    return QuantityRow(tuple((h, 45678) for h in names))


task = ReviewedSelection(("arrivals", "departures"), row("in", "out"), (1, 2))
old = ReviewedLayout(task.targets, ("new", "left", "site"), ("new", "left"), canonical_order=True)
source = SourceFields(
    tenant="pilot-a",
    source="connector:alpha",
    workflow="traffic",
    version="v2",
    columns=(("new", "src-1"), ("left", "src-2"), ("site", "src-3")),
)
columns = (("location", "src-3"), ("exit", "src-2"), ("entry", "src-1"))
current = replace(source, columns=columns)
reviews = ReviewedFields(reviews=(old,), original=source, incoming=current)
file = [row("entry", "location", "exit")]


def unexpected(*args):
    pytest.fail("Invalid or fully resolved data reached a scorer")


def test_renamed_headers_and_multiple_aliases_do_not_need_scores():
    incoming = replace(current, columns=columns + (("started", "src-1"), ("finished", "src-2")))
    rows = file + [row("finished", "started", "location")]
    binding = replace(reviews, incoming=incoming)
    result = suggest_columns(task, rows, reviewed=binding, score_headers=unexpected)
    assert result.names_scored == 0 and result.score_gap is None
    assert [x.suggested for x in result.layouts] == [("entry", "exit"), ("started", "finished")]
    assert (result,) == suggest_column_groups(
        [ColumnTask(task, rows, binding)], score_batch=unexpected
    )
    assert (result,) == suggest_column_groups(
        [ColumnTask(task, ColumnPages([[r] for r in rows]), binding)], score_batch=unexpected
    )
    # This remains a suggestion. A binding for the original layout stays exact.
    with pytest.raises(ValueError, match="changed"):
        old.apply(rows)


def test_only_ambiguous_new_ids_reach_the_scorer():
    incoming = replace(
        current, columns=(columns[0], columns[2], ("candidate", "A7"), ("other", "A8"))
    )
    binding = replace(reviews, incoming=incoming)
    rows = [row("entry", "candidate", "location", "other")]
    calls = []

    def score(queries):
        (query,) = queries
        calls.append(query)
        assert query.names == ("candidate", "other")
        for inaccessible in (
            "src-",
            "A7",
            "A8",
            "pilot-a",
            "traffic",
            "location",
            "entry",
            "45678",
        ):
            assert inaccessible not in repr(query)
        return [{"candidate": [0, 4, 1], "other": [0, 0, 3]}]

    a, b = suggest_column_groups(
        [ColumnTask(task, file, reviews), ColumnTask(task, rows, binding)], score_batch=score
    )
    assert len(calls) == 1
    assert a.names_scored == 0 and b.names_scored == 2
    assert b.layouts[0].suggested == ("entry", "candidate")


@pytest.mark.parametrize("name", ["tenant", "source", "workflow", "version"])
def test_scope_mismatch_rejected_before_batch(name):
    changed = replace(current, **{name: "different"})
    invalid = ColumnTask(task, file, replace(reviews, incoming=changed))
    with pytest.raises(ValueError, match="cannot cross"):
        suggest_column_groups([(task, file), invalid], score_batch=unexpected)


@pytest.mark.parametrize("name", ["tenant", "source", "version"])
def test_individually_valid_tasks_cannot_cross_file_scope(name):
    meta = {name: "different"}
    other = replace(reviews, original=replace(source, **meta), incoming=replace(current, **meta))
    with pytest.raises(ValueError, match="batch must share"):
        suggest_column_groups(
            [ColumnTask(task, file, r) for r in (reviews, other)], score_batch=unexpected
        )


@pytest.mark.parametrize("value", ["", 0, True, ["a"], "bad\nvalue", "long" * 33, " x"])
def test_invalid_metadata(value):
    with pytest.raises(ValueError):
        replace(source, version=value)
    with pytest.raises(ValueError):
        replace(source, columns=(("first", value),))


@pytest.mark.parametrize("pairs", [(), [], (("a",),), columns * 2, (("bad!", "f1"),), columns * 50])
def test_catalog_requires_unique_well_formed_names(pairs):
    with pytest.raises(ValueError):
        replace(current, columns=pairs)


@pytest.mark.parametrize(
    ("binding", "message"),
    [
        (replace(reviews, incoming=None), "original and incoming"),
        (replace(reviews, reviews=[]), "tuple"),
        (replace(reviews, reviews=(replace(old, canonical_order=False),)), "order-independent"),
        (replace(reviews, original=replace(source, columns=source.columns[:2])), "Missing"),
        (replace(reviews, incoming=replace(current, columns=columns[1:])), "Missing"),
        (
            replace(reviews, incoming=replace(current, columns=columns + (("bonus", "x"),))),
            "Unexpected",
        ),
        (
            replace(
                reviews, incoming=replace(current, columns=columns[:2] + (("entry", "src-2"),))
            ),
            "Repeated",
        ),
        (
            replace(
                reviews, original=replace(source, columns=source.columns[:2] + (("site", "src-2"),))
            ),
            "Repeated",
        ),
    ],
)
def test_catalog_errors_reject_the_entire_batch(binding, message):
    with pytest.raises(ValueError, match=message):
        suggest_column_groups(
            [(task, file), ColumnTask(task, file, binding)], score_batch=unexpected
        )


def test_wrong_id_for_previous_header_is_not_an_exact_match():
    renamed = replace(source, columns=(("new", "SRC-1"), *source.columns[1:]))
    with pytest.raises(ValueError, match="changed field ID"):
        suggest_columns(
            task,
            [row(*old.headers)],
            reviewed=replace(reviews, incoming=renamed),
            score_headers=unexpected,
        )


def test_reject_conflicting_reviewed_aliases_even_if_not_in_next_file():
    another = ReviewedLayout(task.targets, ("up", "down"), ("up", "down"), canonical_order=True)
    previous = replace(source, columns=source.columns + (("up", "src-2"), ("down", "src-1")))
    bad = replace(reviews, original=previous, reviews=(old, another))
    with pytest.raises(ValueError, match="Conflicting reviews"):
        suggest_columns(task, file, reviewed=bad, score_headers=unexpected)


def test_unreviewed_alias_cannot_take_two_independent_roles():
    extra = (("first", "X9"), ("second", "X9"))
    binding = replace(reviews, incoming=replace(current, columns=columns + extra))
    rows = file + [row("entry", "first"), row("second", "exit")]
    with pytest.raises(ValueError, match="aliases"):
        suggest_columns(task, rows, reviewed=binding, score_headers=unexpected)


def test_bound_to_field_identity_not_amount_order_or_spelling():
    names = ("alpha", "beta", "gamma")
    for permutation in permutations(("src-1", "src-2", "src-3")):
        fields = tuple(zip(names, permutation, strict=True))
        binding = replace(reviews, incoming=replace(current, columns=fields[::-1]))
        for order in permutations(names):
            answer = suggest_columns(
                task, [row(*order)], reviewed=binding, score_headers=unexpected
            )
            assert answer.layouts[0].suggested == tuple(
                names[permutation.index("src-" + i)] for i in "12"
            )
