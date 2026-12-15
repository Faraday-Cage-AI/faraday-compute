import runpy
from dataclasses import FrozenInstanceError
from pathlib import Path

import pytest

module = runpy.run_path(str(Path(__file__).parents[1] / "examples/plan_batch.py"))
group, plan, resolve = (module[k] for k in ("group_plans", "SlotPlan", "resolve_slots"))


def test_group_only_complete_inputs_then_restore_every_rows_own_values():
    calls = []
    lookup = {"open,done": plan(0, (0, 1)), "done,open": plan(0, (1, 0)), "count": plan(1, (0,))}

    def predict(keys):
        calls.append(keys)
        return (lookup[key] for key in keys)

    rows = [
        ("open,done", (7, 5)),
        ("done,open", (4, 9)),
        ("open,done", (102, 1)),
        ("count", (9,)),
        ("done,open", (5, 5)),
    ]
    result = resolve(iter(rows), predict, arities={0: 2, 1: 1}, width=2)
    assert result == [(0, (7, 5)), (0, (9, 4)), (0, (102, 1)), (1, (9,)), (0, (5, 5))]
    assert calls == [("open,done", "done,open"), ("count",)]
    assert resolve([], predict, width=1, arities={1: 1}) == []
    assert len(calls) == 2


def test_no_reuse_across_calls_or_fuzzy_matching():
    def classify(batch):
        assert batch == ("A", "a", "A ")
        return [plan(i, (0,)) for i in range(3)]

    plans = group(["A", "a", "A ", "A"], classify, width=4)
    assert [v.operation for v in plans] == [0, 1, 2, 0]
    with pytest.raises(FrozenInstanceError):
        plans[0].operation = 4
    assert group(["A"], lambda batch: [plan(8, (0,))], width=2) == [plan(8, (0,))]


@pytest.mark.parametrize("positions", [(), [], (0, 0), (-1,), (True,), (1.0,)])
def test_malformed_slots(positions):
    with pytest.raises(ValueError):
        plan(1, positions)


@pytest.mark.parametrize("answer", [[], [None], [plan(0, (0,))] * 2, [(0, (0,))]])
def test_wrong_answer_count_or_type(answer):
    with pytest.raises(ValueError):
        group(["A", "A"], lambda batch: answer, width=1)


@pytest.mark.parametrize("width", [0, True, -1, 1.0])
def test_malformed_width(width):
    with pytest.raises(ValueError):
        group([], None, width=width)


@pytest.mark.parametrize(
    "records",
    [
        [("text", (1, 2)), ("text", (1,))],
        [("text", (1, False))],
        [("text", ())],
        [("", (1,))],
    ],
)
def test_invalid_input_rejected_before_inference(records):
    with pytest.raises(ValueError):
        resolve(records, pytest.fail, width=1, arities={0: 1})


@pytest.mark.parametrize("bad", [plan(9, (0,)), plan(0, (0, 1)), plan(0, (9,))])
def test_invalid_model_output_rejected(bad):
    with pytest.raises(ValueError):
        resolve([("x", (5, 3))], lambda x: [bad], width=1, arities={0: 1})
