import pytest

from faraday_compute.column_stream import suggest_column_stream
from faraday_compute.quantity_batch import ReviewedSelection
from faraday_compute.quantity_references import QuantityRow
from faraday_compute.quantity_scoring import suggest_column_groups

pytestmark = pytest.mark.benchmark


def row(*names):
    return QuantityRow(tuple((h, 120003 + i) for i, h in enumerate(names)))


task = ReviewedSelection(("arrivals", "departures"), row("entered", "left"), (1, 2))
first = row("in", "out", "total")
second = row("first", "second", "last")
link = row("first", "out")
scores = {
    "in": [9, 0, 0],
    "out": [0, 4, 0],
    "total": [0, 5, 0],
    "first": [12, 0, 0],
    "second": [0, 8, 0],
    "last": [0, 0, 0],
}


def predict(queries):
    return [{h: scores[h].copy() for h in q.names} for q in queries]


def unexpected(*args):
    pytest.fail("unexpected call")


def test_reassign_earlier_drafts_without_new_model_calls():
    seen, requests, responses = [], [], []

    def stream():
        yield [[first, second]]
        assert len(seen) == 1
        responses[0]["first"][0] = -999
        yield [[link]]
        yield [[row("out", "first")] * 1024]

    def score(qs):
        requests.append(qs)
        responses.extend(predict(qs))
        return responses

    expected = suggest_column_groups([(task, [first, second, link])], score_batch=predict)
    final = suggest_column_stream((task,), stream(), score_batch=score, on_preview=seen.append)
    assert len(requests) == 1 and "120003" not in repr(requests)
    assert [(p.page, p.names_sent, p.names_reused) for p in seen] == [
        (1, 6, 0),
        (2, 0, 6),
        (3, 0, 6),
    ]
    assert seen[0].proposals[0].layouts[0].suggested == ("in", "total")
    assert final[0].layouts[0].suggested == ("in", "out")
    assert seen[1].proposals == seen[2].proposals == final == expected


def test_changed_task_scored_in_full_and_workflows_keep_separate_evidence():
    calls = []

    def score(qs):
        calls.append(len(qs))
        out = predict(qs)
        if len(calls) == 1:
            assert qs[0] == qs[1]
            out[0]["out"][1] = 7
        elif len(calls) == 2:
            assert len(qs[0].names) == 6
        return out

    pages = [[[first], [first]], [[], [second]]]
    previews = []
    for _ in range(2):
        result = suggest_column_stream(
            (task, task), pages, score_batch=score, on_preview=previews.append
        )
        if len(calls) == 2:
            assert result[0].layouts[0].suggested == ("in", "out")
            assert result[1].layouts[0].suggested == ("in", "total")
    assert calls == [2, 1, 2, 1]
    assert previews[1].names_reused == 3 and previews[1].names_sent == 6
    assert result[0].layouts[0].suggested == ("in", "total")


def test_tie_is_pending_until_later_evidence_and_never_final():
    def tied(qs):
        (p,) = predict(qs)
        p["total"][1] = 4
        return [p]

    seen = []
    pages = [[[first, second]], [[link]]]
    result = suggest_column_stream((task,), pages, score_batch=tied, on_preview=seen.append)
    assert seen[0].proposals is None
    assert result == seen[1].proposals and seen[1].names_sent == 0
    with pytest.raises(ValueError, match="Ambiguous"):
        suggest_column_stream((task,), pages[:1], score_batch=tied, on_preview=seen.append)


@pytest.mark.parametrize(
    "bad",
    [
        None,
        [],
        [[]],
        [[[]]],
        [[[None]]],
        [[[row("in")]]],
        [[[first], [first]]],
        [[[first] * 1025]],
        [[first]],
        [(first,)],
    ],
)
def test_invalid_first_page_never_reaches_model(bad):
    with pytest.raises(ValueError):
        suggest_column_stream((task,), bad, score_batch=unexpected, on_preview=unexpected)


def test_failure_after_valid_preview_produces_no_final_result():
    seen = []
    with pytest.raises(ValueError):
        suggest_column_stream(
            (task,), [[[first]], [[None]]], score_batch=predict, on_preview=seen.append
        )
    assert len(seen) == 1 and seen[0].page == 1

    def fail(qs):
        raise ValueError("Ambiguous column assignment")

    with pytest.raises(ValueError, match="Ambiguous"):
        suggest_column_stream((task,), [[[first]]], score_batch=fail, on_preview=unexpected)


@pytest.mark.parametrize(
    "bad", [None, [], [{}], [{"in": [1, 0, 0], "out": [0, 1, 0], "total": [0, float("nan"), 0]}]]
)
def test_invalid_scores_are_not_saved(bad):
    with pytest.raises(ValueError):
        suggest_column_stream(
            (task,), [[[first]]], score_batch=lambda _: bad, on_preview=unexpected
        )


def test_limits_across_pages_and_empty_workflows():
    def label(n):
        return "col" + chr(97 + n // 26) + chr(97 + n % 26)

    names = [label(i) for i in range(129)]
    preview = []

    def score(qs):
        return [{h: [1.0, 2.0, 0.0] for h in q.names} for q in qs]

    with pytest.raises(ValueError, match="128"):
        suggest_column_stream(
            (task,),
            [[[row(*names[i : i + 3]) for i in range(0, 126, 3)]], [[row(*names[126:])]]],
            score_batch=score,
            on_preview=preview.append,
        )
    assert len(preview) == 1
    with pytest.raises(ValueError):
        suggest_column_stream((), [], score_batch=score, on_preview=unexpected)
