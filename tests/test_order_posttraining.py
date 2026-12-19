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


def qa_only(rows):
    return [
        {
            "id": r["id"],
            "text": "SHIP " if pilot["parse"](r["input"])[0] in "AB" else "hold",
            "finish": "stop",
        }
        for r in rows
    ]


@pytest.mark.parametrize("split", ["raw", "stress"])
def test_inventory_check_fits_only_on_dev_and_catches_shortages(prepared, split):
    worker = prepared / "worker"
    dev = qa_only(pilot["read_jsonl"](worker / "dev.jsonl"))
    preds = qa_only(pilot["read_jsonl"](worker / f"{split}.jsonl"))
    rule, result = pilot["checked_predictions"](worker, dev[::-1], split, preds[::-1])
    assert rule["weights"] == [1, -1, -1]
    assert rule["cut"] == 0
    assert [r["id"] for r in result] == [p["id"] for p in preds[::-1]]
    answers = json.loads((prepared / f"{split}-answers.json").read_text())
    assert pilot["grade"](answers, preds)["false_release"] == len(preds) // 4
    assert pilot["grade"](answers, result)["correct"] == len(preds)


def test_inventory_check_preserves_holds_invalid_outputs_and_incomplete_responses(prepared):
    worker = prepared / "worker"
    dev = qa_only(pilot["read_jsonl"](worker / "dev.jsonl"))
    preds = qa_only(pilot["read_jsonl"](worker / "raw.jsonl"))
    answers = json.loads((prepared / "raw-answers.json").read_text())
    releases = [p for p in preds if p["text"] == "SHIP " and answers[p["id"]]["expected"] == "hold"]
    releases[0]["finish"] = "length"
    releases[1]["text"] = "ship anyway"
    for p in preds:
        if answers[p["id"]]["expected"] == "ship":
            p["text"] = "hold"
            break
    _, result = pilot["checked_predictions"](worker, dev, "raw", preds)
    metrics = pilot["grade"](answers, result)
    assert metrics["invalid"] == 2
    assert metrics["missed_ship"] == 1
    assert metrics["false_release"] == 0


def test_inventory_check_rejects_bad_inputs(prepared, tmp_path):
    worker = prepared / "worker"
    dev = qa_only(pilot["read_jsonl"](worker / "dev.jsonl"))
    raw = pilot["read_jsonl"](worker / "raw.jsonl")
    preds = qa_only(raw)
    check = pilot["checked_predictions"]
    with pytest.raises(ValueError, match="both correct and incorrect"):
        check(worker, [dict(p, text="hold") for p in dev], "raw", preds)
    with pytest.raises(ValueError, match="Incomplete"):
        check(worker, dev[:-1], "raw", preds)
    with pytest.raises(ValueError, match="entire split"):
        check(worker, dev, "raw", preds[:-1])
    with pytest.raises(ValueError, match="duplicate"):
        check(worker, dev, "raw", preds + [preds[0]])
    (tmp_path / "dev.jsonl").write_bytes((worker / "dev.jsonl").read_bytes())
    raw[0]["expected"] = "hold"
    (tmp_path / "raw.jsonl").write_bytes(pilot["encode"](raw))
    with pytest.raises(ValueError, match="blind inputs"):
        check(tmp_path, dev, "raw", preds)
    case = pilot["read_jsonl"](worker / "dev.jsonl")[0]
    del case["expected"]
    (tmp_path / "raw.jsonl").write_bytes(pilot["encode"]([case]))
    with pytest.raises(ValueError, match="Development quantity"):
        check(tmp_path, dev, "raw", qa_only([case]))


def test_inventory_check_prefers_holding_when_qa_is_the_only_difference():
    dev = {}
    for qa, expected in [("A", "ship"), ("D", "hold")]:
        prompt = pilot["INSTRUCTION"] + f"\nStock 3000 | Order 2000 | Reserved 40 | QA {qa}"
        key = pilot["sha"](prompt.encode())[:24]
        dev[key] = {"input": prompt, "expected": expected}
    predictions = [{"id": key, "text": "ship", "finish": "stop"} for key in dev]
    rule = pilot["fit_check"](dev, predictions)
    assert rule == {"weights": [0, 0, 0], "cut": 1, "n": 2, "unsafe": 0, "missed": 1}


def test_studio_sample_is_complete_grouped_and_training_only(prepared):
    export = prepared / "studio-orders.jsonl"
    rows = pilot["read_jsonl"](export)
    assert len(rows) == 512 and export.stat().st_size <= 1024 * 1024
    train = {
        x["input"]: x["expected"] for x in pilot["read_jsonl"](prepared / "worker/train.jsonl")
    }
    groups = defaultdict(set)
    labels = defaultdict(Counter)
    for row in rows:
        assert set(row) == {"input", "expected", "group"}
        assert train[row["input"]] == row["expected"]
        _, (_, _, quantity) = pilot["parse"](row["input"])
        groups[quantity].add(row["group"])
        labels[row["group"]].update([row["expected"]])
    assert len({row["input"] for row in rows}) == len(rows)
    assert len(groups) == len(labels) == 128
    assert all(len(aliases) == 1 for aliases in groups.values())
    assert all(counts == {"ship": 2, "hold": 2} for counts in labels.values())
