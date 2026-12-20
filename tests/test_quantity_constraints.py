import itertools
import random

import pytest

from faraday_compute.quantity_batch import ReviewedSelection
from faraday_compute.quantity_constraints import _constrain, _supported
from faraday_compute.quantity_layouts import ReviewedLayout
from faraday_compute.quantity_references import QuantityRow
from faraday_compute.quantity_scoring import ColumnTask, suggest_column_groups, suggest_columns

pytestmark = pytest.mark.benchmark


def row(*names):
    return QuantityRow(tuple((name, i) for i, name in enumerate(names)))


def review(headers, columns):
    return ReviewedLayout(task.targets, headers, columns, canonical_order=True)


task = ReviewedSelection(("arrivals", "departures"), row("in", "out"), (1, 2))
prior = review(("new", "left", "site"), ("new", "left"))


def unexpected(*args):
    pytest.fail("An invalid or fully determined file reached the model")


def test_reviews_constrain_aliases_without_approving_a_new_layout():
    changed = row("site", "new", "departed")
    other = row("site", "departed", "incoming")
    result = suggest_columns(task, [changed, other], reviewed=(prior,), score_headers=unexpected)
    assert result.names_scored == 0
    assert result.score_gap is None
    assert [x.suggested for x in result.layouts] == [("new", "departed"), ("incoming", "departed")]
    with pytest.raises(ValueError, match="changed"):
        prior.apply([changed])


def test_use_scores_only_for_names_still_ambiguous():
    def score(prompt, names, codes):
        assert names == ("away", "gone")
        assert codes == "ABC"
        return {"away": [1000, 3, 0], "gone": [0, 2, 0]}

    rows = [row("gone", "site", "new", "away"), row("new", "site", "left")]
    result = suggest_columns(task, rows, reviewed=(prior,), score_headers=score)
    assert result.names_scored == 2
    assert result.score_gap == 1
    assert [x.suggested for x in result.layouts] == [("new", "away"), ("new", "left")]
    with pytest.raises(ValueError, match="Ambiguous"):
        suggest_columns(
            task,
            rows,
            reviewed=(prior,),
            score_headers=lambda *args: dict.fromkeys(("away", "gone"), [1, 1, 1]),
        )
    with pytest.raises(ValueError, match="exactly"):
        suggest_columns(
            task,
            rows,
            reviewed=(prior,),
            score_headers=lambda *args: dict.fromkeys(("away", "gone", "new"), [1, 1, 1]),
        )


def test_batch_keeps_task_order_and_review_scope_when_omitting_calls():
    source = row("left", "new", "site")
    closed = ColumnTask(task, [source], (prior,))
    reverse = ColumnTask(task, [source], (review(prior.headers, ("left", "new")),))

    def score(qs):
        assert [q.names for q in qs] == [("left", "new", "site"), ("a", "b")]
        return (
            {"left": [0, 0, 3], "new": [0, 2, 0], "site": [4, 0, 0]},
            {"a": [0, 3, 0], "b": [3, 0, 0]},
        )

    results = suggest_column_groups(
        [closed, (task, [source]), reverse, ColumnTask(task, [row("a", "b")], (prior,))],
        score_batch=score,
    )
    assert [r.names_scored for r in results] == [0, 3, 0, 2]
    assert [r.layouts[0].suggested for r in results] == [
        ("new", "left"),
        ("site", "new"),
        ("left", "new"),
        ("b", "a"),
    ]
    assert suggest_column_groups([reverse, closed], score_batch=unexpected) == (
        results[2],
        results[0],
    )


@pytest.mark.parametrize(
    "bad",
    [
        (None,),
        [prior],
        (prior,) * 65,
        (ReviewedLayout(task.targets, prior.headers, prior.columns),),
        (ReviewedLayout(task.targets[::-1], prior.headers, prior.columns, canonical_order=True),),
        (prior, review(prior.headers, ("left", "new"))),
        (prior, review(("new", "site", "other"), ("new", "site"))),
        (prior, review(("new", "left", "extra"), ("extra", "left"))),
    ],
)
def test_invalid_reviews_block_the_whole_batch(bad):
    with pytest.raises(ValueError):
        suggest_column_groups(
            [(task, [row("a", "b")]), ColumnTask(task, [row("new", "left")], bad)],
            score_batch=unexpected,
        )


def test_impossible_constraints_fail_in_preflight():
    variants = (prior, review(("started", "gone"), ("started", "gone")))
    for rows in (
        [row("new", "started", "left")],
        [row("site", "x")],
        [row("new", "x"), row("x", "left")],
    ):
        with pytest.raises(ValueError):
            suggest_columns(task, rows, reviewed=variants, score_headers=unexpected)


def test_maximum_names_in_reviews():
    aliases = tuple(
        review(("a" + a + b, "b" + a + b), ("a" + a + b, "b" + a + b))
        for a, b in itertools.product("abcdefgh", repeat=2)
    )
    assert len(aliases) == 64
    wide = review(aliases[0].headers + ("unused",), aliases[0].columns)
    with pytest.raises(ValueError, match="128"):
        suggest_columns(
            task, [row("z", "y")], reviewed=(wide, *aliases[1:]), score_headers=unexpected
        )


def test_disjoint_support_removes_unusable_options_across_three_roles():
    a, b, c, d = map(frozenset, "abcd")
    assert _supported([[a, b, c, d], [a, b], [a, b]]) == [[c, d], [a, b], [a, b]]
    with pytest.raises(ValueError):
        _supported([[a, b], [a, b], [a, b]])


@pytest.mark.parametrize("count", [2, 3])
def test_review_solver_matches_exhaustive_role_assignments(count):
    rng = random.Random(729 + count)
    valid = invalid = 0
    for _ in range(100):
        headers = tuple("abcdef"[: rng.randint(count, 6)])
        layouts = [
            tuple(sorted(rng.sample(headers, rng.randint(count, len(headers)))))
            for _ in range(rng.randint(1, 4))
        ]
        names = sorted(set().union(*layouts))
        fixed = {k: rng.randrange(-1, count) for k in rng.sample(names, rng.randint(1, len(names)))}
        assignments = []
        for ids in itertools.product(range(-1, count), repeat=len(names)):
            roles = dict(zip(names, ids, strict=True))
            if any(roles[h] != j for h, j in fixed.items()):
                continue
            if all(
                sorted(roles[h] for h in layout if roles[h] >= 0) == list(range(count))
                for layout in layouts
            ):
                assignments.append(roles)
        if not assignments:
            invalid += 1
            with pytest.raises(ValueError):
                _constrain(layouts, fixed, count, 1024)
            continue
        valid += 1
        options, uncertain = _constrain(layouts, fixed, count, 1024)
        assert uncertain == {h for h in names if len({r[h] for r in assignments}) > 1}
        for j, possible in enumerate(options):
            assert set(possible) == {frozenset(n for n in names if r[n] == j) for r in assignments}
    assert min(valid, invalid) > 5
