import json
import runpy
from pathlib import Path

import pytest

mod = runpy.run_path(str(Path(__file__).parents[1] / "examples/learn_export_mapping.py"))
infer = mod["infer_mapping"]
main = mod["main"]
reviewed = [
    {"id": str(i), "fields": {"done": y, "ordered": x, "line": 7}, "units": x - y, "yes": x > y}
    for i, (x, y) in enumerate([(8, 3), (4, 4), (21, 9)])
]


def serialize(data):
    return b"\n".join(json.dumps(r).encode() for r in data)


def test_reviewed_proposal_before_application(tmp_path, capsys):
    source, records = tmp_path / "review", tmp_path / "records"
    source.write_bytes(serialize(reviewed))
    args = ["repair", str(source)]
    main(args)
    preview = json.loads(capsys.readouterr().out)
    assert preview["columns"] == {"A": "ordered", "B": "done"}
    assert preview["ignored"] == ["line"]
    row = {"id": "job", "fields": {"ordered": 9, "line": 999, "done": 5}}
    records.write_bytes(serialize([row]))
    args += ["--apply", str(records)]
    with pytest.raises(SystemExit):
        main(args)
    args += ["--approved-digest", preview["digest"]]
    main(args)
    assert json.loads(capsys.readouterr().out) == {"id": "job", "units": 4, "yes_no": "yes"}
    records.write_bytes(serialize([row, {"id": "late", "fields": {"q": 1, "done": 0}}]))
    with pytest.raises(ValueError, match="Changed"):
        main(args)
    assert not capsys.readouterr().out
    records.write_bytes(serialize([{**row, "id": "0"}]))
    with pytest.raises(SystemExit):
        main(args)
    source.write_bytes(serialize(reviewed[::-1]))
    with pytest.raises(SystemExit):
        main(args)


@pytest.mark.parametrize(
    ("kind", "targets", "decisions", "answer"),
    [
        ("inspection", [15, 6, 0], [True, True, False], (4, False)),
        ("shipment", [9, 2, 0], [True, True, False], None),
        ("parts", [11, 3, 0], [True, True, False], (0, False)),
    ],
)
def test_three_column_rules(kind, targets, decisions, answer):
    samples = [
        (dict(a=17, b=2, c=4), targets[0], decisions[0]),
        (dict(a=8, b=2, c=3), targets[1], decisions[1]),
        (dict(a=12 if kind == "shipment" else 2, b=2, c=6), targets[2], decisions[2]),
    ]
    m = infer(kind, samples)
    if answer is None:
        with pytest.raises(ValueError, match="Negative"):
            m.predict(dict(a=7, b=3, c=4))
    else:
        assert m.predict(dict(a=7, b=3, c=4)) == answer


def test_refuse_ambiguous_duplicate_invalid_or_inconsistent_examples():
    with pytest.raises(ValueError, match="Ambiguous"):
        infer("repair", [(dict(a=i + 1, b=i, c=i), 1, True) for i in range(4)])
    with pytest.raises(ValueError, match="distinct"):
        infer("repair", [(dict(a=3, b=1), 2, True)] * 4)
    with pytest.raises(ValueError, match="No mapping"):
        infer("repair", [(dict(a=i, b=1), 9, True) for i in range(4)])
    with pytest.raises(ValueError, match="integer"):
        infer("repair", [(dict(a=True, b=i), 2, True) for i in range(4)])
    with pytest.raises(ValueError, match="Repeated JSON"):
        mod["read_rows"](b'{"id":"a","fields":{"x":1,"x":1}}', reviewed=False)
    with pytest.raises(ValueError, match="repeated record ID"):
        mod["read_rows"](serialize(reviewed * 2), reviewed=True)
