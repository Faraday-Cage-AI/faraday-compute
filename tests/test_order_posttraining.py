"""Verify the blind synthetic inputs and case-level order grader without a GPU."""

import json
import runpy
from collections import Counter, defaultdict
from itertools import permutations
from pathlib import Path

import pytest

pilot = runpy.run_path(str(Path(__file__).parents[1] / "scripts/order_posttraining.py"))


@pytest.fixture(scope="module")
def prepared(tmp_path_factory):
    output = tmp_path_factory.mktemp("orders") / "experiment"
    pilot["prepare"](output, 98, [1200, 3411, 4211, 6932])
    return output


def test_split_integrity_and_hidden_answers(prepared):
    spec = json.loads((prepared / "manifest.json").read_text())
    unique = set()
    prior = {1200, 3411, 4211, 6932}
    for name, n in pilot["SPLIT_COUNTS"].items():
        data = (prepared / "worker" / f"{name}.jsonl").read_bytes()
        assert pilot["sha"](data) == spec["hashes"][name]
        rows = [json.loads(x) for x in data.splitlines()]
        assert len(rows) == n
        groups = Counter()
        for r in rows:
            assert r["id"] not in unique and r["id"] == pilot["sha"](r["input"].encode())[:24]
            unique.add(r["id"])
            qa, (stock, reserved, qty) = pilot["parse"](r["input"])
            assert qty not in prior
            groups[qty] += 1
            if name in ("train", "dev"):
                assert (r["expected"] == "ship") == (qa in {"A", "B"} and stock - reserved >= qty)
            else:
                assert set(r) == {"input", "id", "task"}
        prior.update(groups)
        assert set(groups.values()) == {2 if name == "raw" else 4}
    assert set(x.name for x in (prepared / "worker").iterdir()) == {
        "dev.jsonl",
        "train.jsonl",
        "raw.jsonl",
        "stress.jsonl",
    }
    with pytest.raises(FileExistsError):
        pilot["prepare"](prepared, 111)


def test_exact_scores_and_false_releases(prepared):
    answers = json.loads((prepared / "raw-answers.json").read_text())
    rows = [
        {
            "id": i,
            "text": "ship" if pilot["parse"](x["input"])[0] in {"A", "B"} else "hold",
            "finish": "stop",
        }
        for i, x in answers.items()
    ]
    report = pilot["grade"](answers, list(reversed(rows)))
    assert report["correct"] == 48
    assert report["groups_correct"] == 16
    assert report["false_release"] == 16
    assert report["slices"]["short"]["correct"] == 0
    assert report["slices"]["qa"]["correct"] == 16
    for row in rows:
        row["text"] = answers[row["id"]]["expected"].upper()
    assert pilot["grade"](answers, rows)["correct"] == 64
    rows[0]["finish"] = "length"
    rows[1]["text"] = "Return ship"
    assert pilot["grade"](answers, rows)["invalid"] == 2
    for incomplete in [rows[:-1], rows + [rows[0]], [*rows[:-1], dict(rows[0], id="unknown")]]:
        with pytest.raises(ValueError):
            pilot["grade"](answers, incomplete)


def test_reject_tampered_grading_and_unusable_exclusions(prepared):
    answers = json.loads((prepared / "raw-answers.json").read_text())
    first = next(iter(answers))
    rows = [{"id": first, "text": "hold", "finish": "stop"}]
    answers[first]["expected"] = "invalid"
    with pytest.raises(ValueError, match="ground truth"):
        pilot["grade"](answers, rows)
    answers[first]["input"] += " "
    with pytest.raises(ValueError, match="Input mismatch"):
        pilot["grade"](answers, rows)
    with pytest.raises(ValueError, match="Insufficient"):
        pilot["generate"](17, range(10000))
    with pytest.raises(ValueError, match="nonnegative"):
        pilot["generate"](17, [-1])


def test_byte_for_byte_replay(prepared, tmp_path):
    other = tmp_path / "replay"
    pilot["prepare"](other, 98, [1200, 3411, 4211, 6932])
    for file in prepared.rglob("*"):
        if file.is_file():
            assert file.read_bytes() == (other / file.relative_to(prepared)).read_bytes()


def test_pairs_have_opposite_labels_and_exactly_one_change():
    def one_change(left, right):
        x = left.splitlines()[1].split(" | ")
        y = right.splitlines()[1].split(" | ")
        if [v.split()[0] for v in x] != [v.split()[0] for v in y]:
            return False
        return sum(a != b for a, b in zip(x, y, strict=True)) == 1

    for split, rows in pilot["generate"](135).items():
        groups = defaultdict(lambda: {"ship": [], "hold": []})
        for r in rows:
            _, (_, _, quantity) = pilot["parse"](r["input"])
            groups[quantity][r["expected"]].append(r["input"])
        for labels in groups.values():
            ships = labels["ship"]
            holds = labels["hold"]
            assert len(ships) == len(holds) == (1 if split == "raw" else 2)
            # The worker file is shuffled. Require one disjoint matching to cover all rows.
            assert any(
                all(one_change(a, b) for a, b in zip(ships, pairing, strict=True))
                for pairing in permutations(holds)
            )
