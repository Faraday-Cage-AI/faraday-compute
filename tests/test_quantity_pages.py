"""A single paginated import should have the same evidence as the entire file."""

from string import ascii_lowercase

import pytest

from faraday_compute.quantity_batch import ReviewedSelection
from faraday_compute.quantity_references import QuantityRow
from faraday_compute.quantity_scoring import (
    ColumnPages,
    ColumnTask,
    suggest_column_groups,
    suggest_columns,
)

pytestmark = pytest.mark.benchmark


def row(*names):
    return QuantityRow(tuple((name, 82741 + i) for i, name in enumerate(names)))


task = ReviewedSelection(("arrivals", "departures"), row("entered", "left"), (1, 2))
first = row("in", "out", "total")
second = row("out", "new")
logits = {"in": [9, 0, 0], "out": [0, 4, 0], "total": [0, 5, 0], "new": [12, 0, 0]}


def unexpected(*args):
    pytest.fail("invalid input reached the model")


def test_stream_once_before_scoring_and_keep_only_distinct_layouts():
    seen = []

    def pages():
        yield [first] * 1024
        yield [row("total", "in", "out")] * 1024
        yield [second]
        seen.append("end")

    def score(queries):
        assert seen == ["end"]
        seen.append("scored")
        (query,) = queries
        assert query.names == ("in", "new", "out", "total")
        assert "8274" not in repr(query)
        return (logits,)

    stream = ColumnPages(pages())
    (result,) = suggest_column_groups([ColumnTask(task, stream)], score_batch=score)
    assert seen == ["end", "scored"]
    assert result.names_scored == 4
    assert [r.suggested for r in result.layouts] == [("in", "out"), ("new", "out")]
    assert result == suggest_columns(task, [first, second], score_headers=lambda *_: logits)
    with pytest.raises(ValueError, match="at least one page"):
        suggest_columns(task, stream, score_headers=unexpected)


def test_later_page_can_resolve_a_mistake_on_an_earlier_one():
    def scores(prompt, names, codes):
        return {h: logits[h] for h in names}

    before = suggest_columns(task, [first], score_headers=scores)
    assert before.layouts[0].suggested == ("in", "total")
    after = suggest_columns(task, ColumnPages([[first], [second]]), score_headers=scores)
    assert after.layouts[0].suggested == ("in", "out")


def test_separate_meanings_for_the_same_header_across_workflows():
    def scores(queries):
        assert len(queries) == 2
        return [{"new": [4, 0, 0], "out": [0, 4, 0]}, {"new": [0, 4, 0], "out": [4, 0, 0]}]

    other = ReviewedSelection(task.targets[::-1], task.example, (2, 1))
    results = suggest_column_groups(
        [(s, ColumnPages(iter([[second], [second]]))) for s in (task, other)],
        score_batch=scores,
    )
    assert [r.layouts[0].suggested for r in results] == [("new", "out"), ("out", "new")]


@pytest.mark.parametrize(
    "pages",
    [
        None,
        [],
        [[first], []],
        [[first], [second] * 1025],
        [[first], [None]],
        [[first], [row("short")]],
        [first],
    ],
)
def test_no_partial_results_for_invalid_pages(pages):
    with pytest.raises(ValueError):
        suggest_column_groups([(task, [first]), (task, ColumnPages(pages))], score_batch=unexpected)


def test_page_reader_failure_aborts_before_inference():
    def generate():
        yield [first]
        raise OSError("source closed")

    with pytest.raises(OSError, match="source closed"):
        suggest_columns(task, ColumnPages(generate()), score_headers=unexpected)


def test_limits_apply_to_the_union_and_plain_files_keep_the_row_limit():
    suffixes = [a + b for a in ascii_lowercase for b in ascii_lowercase]
    layouts = [[row("in", "out", s)] for s in suffixes[:65]]
    names = [[row(*suffixes[i : i + 30])] for i in range(0, 150, 30)]
    for pages in (layouts, names):
        with pytest.raises(ValueError, match="64 layouts"):
            suggest_columns(task, ColumnPages(pages), score_headers=unexpected)
    with pytest.raises(ValueError, match="1024"):
        suggest_columns(task, [first] * 1025, score_headers=unexpected)
    with pytest.raises(ValueError, match="1024"):
        suggest_column_groups(
            [(task, [second] * 1024), (task, ColumnPages([[first]]))], score_batch=unexpected
        )
