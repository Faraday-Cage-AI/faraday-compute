"""Development feedback must stay separate from the blind shipment qualification."""

import json
import runpy
import subprocess
import sys
from collections import Counter, defaultdict
from pathlib import Path

import pytest

from faraday_compute.local_lora.orders import require_order
from faraday_compute.order_practice import order_decision
from faraday_compute.reviewed_uploads import ReviewedUpload, partition
from faraday_compute.source_data import SourceStore, sha

SCRIPT = Path(__file__).parents[1] / "scripts/order_posttraining.py"
orders = runpy.run_path(str(SCRIPT))
rows = orders["read_jsonl"]
practice = orders["practice"]


@pytest.fixture
def experiment(tmp_path):
    root = tmp_path / "experiment"
    orders["prepare"](root, 1052, exclude=list(range(1400, 1800)))
    receipt = json.loads((root / "dev-receipt-template.json").read_text())
    assert all(set(row) == {"input", "id", "task"} for row in rows(root / "dev-inputs.jsonl"))
    receipt.update(
        model="control",
        predictions=[
            {"id": row["id"], "finish": "stop", "text": "ship"}
            for row in rows(root / "dev-inputs.jsonl")
        ],
    )
    evidence = tmp_path / "receipt.json"
    evidence.write_text(json.dumps(receipt))
    return root, evidence, tmp_path / "practice"


def test_balanced_pairs_from_development_only(experiment):
    root, evidence, output = experiment
    for kind in ("raw", "stress"):
        (root / f"{kind}-answers.json").unlink()
    before = {p: p.read_bytes() for p in root.rglob("*") if p.is_file()}
    result = practice(root, evidence, output)
    assert result["false_release"] == 192 and result["missed_ship"] == 0
    assert result["pairs"]["qa"] == 96
    assert result["pairs"]["physical_shortage"] > 0
    assert sum(result["pairs"].values()) == 192
    assert "studio-orders.jsonl" not in result["files"]
    blocked = set(range(1400, 1800))
    for file in (root / "worker").glob("*.jsonl"):
        blocked.update(require_order(r["input"]).order for r in rows(file))
    groups = defaultdict(list)
    for row in rows(output / "additional.jsonl"):
        assert order_decision(row["input"]) == row["expected"]
        assert sha(row["input"].encode())[:24] == row["id"]
        key = require_order(row["input"]).order
        assert key not in blocked
        groups[key].append(row)
    assert len(groups) == 192
    assert json.loads((output / "retired-quantities.json").read_text()) == sorted(
        blocked.union(groups)
    )
    for a, b in groups.values():
        assert {a["expected"], b["expected"]} == {"ship", "hold"}
        x, y = (vars(require_order(r["input"])) for r in (a, b))
        assert sum(x[k] != y[k] for k in x) == 1
    assert before == {p: p.read_bytes() for p in root.rglob("*") if p.is_file()}
    with pytest.raises(FileExistsError):
        practice(root, evidence, output)
    receipt = json.loads(evidence.read_text())
    receipt["predictions"].reverse()
    for row in receipt["predictions"]:
        row["text"] = " SHIP "
    evidence.write_text(json.dumps(receipt))
    replay = practice(root, evidence, output.parent / "replay")
    assert replay["files"] == result["files"]
    assert replay["dev_receipt_sha256"] != result["dev_receipt_sha256"]


def test_studio_preview_keeps_new_pairs_together_in_training(experiment):
    from test_reviewed_uploads import upload

    root, evidence, output = experiment
    receipt = json.loads(evidence.read_text())
    dev = orders["indexed"](rows(root / "worker/dev.jsonl"))
    for row in receipt["predictions"]:
        row["text"] = "ship" if dev[row["id"]]["expected"] == "hold" else "hold"
    evidence.write_text(json.dumps(receipt))
    result = practice(root, evidence, output, studio=True)
    assert result["added"] == 768
    assert result["studio_added"] == 488
    assert result["pairs"]["exact"] == result["pairs"]["surplus"] == 96
    assert result["false_release"] == result["missed_ship"] == 192
    previous = rows(root / "studio-orders.jsonl")
    new = rows(output / "studio-orders.jsonl")
    assert new[:512] == previous and len(new) == 1000
    assert (output / "studio-orders.jsonl").stat().st_size < 1024 * 1024
    assert set(Counter(r["group"] for r in new[512:]).values()) == {2}

    def partitions(items):
        body = ReviewedUpload.model_validate(
            dict(
                upload(),
                rows=[
                    dict(
                        prompt=row["input"],
                        answer=row["expected"],
                        row=i + 2,
                        group=sha(("faraday-upload-v1\0" + row["group"]).encode()),
                    )
                    for i, row in enumerate(items)
                ],
            )
        )
        spec = partition(body)
        return [SourceStore._split(r.group, spec) for r in body.rows]

    splits = partitions(new)
    assert splits[:512] == partitions(previous)
    assert set(splits[512:]) == {"train"}
    assert Counter(r["expected"] for r in new[512:]) == {"hold": 244, "ship": 244}


@pytest.mark.parametrize(
    "change",
    [
        "mode",
        "digest",
        "duplicate",
        "missing",
        "length",
        "wrong",
        "manifest",
        "dev",
        "inputs",
        "train",
        "perfect",
    ],
)
def test_reject_bad_or_inapplicable_development_results(experiment, change):
    root, evidence, output = experiment
    receipt = json.loads(evidence.read_text())
    p = receipt["predictions"]
    if change == "mode":
        receipt["mode"] = "raw"
    elif change == "digest":
        receipt["input_sha256"] = "0" * 64
    elif change == "duplicate":
        p[0] = p[-1]
    elif change == "missing":
        p.pop()
    elif change == "length":
        p[-1]["finish"] = "length"
    elif change == "wrong":
        p[0]["id"] = rows(root / "worker/raw.jsonl")[0]["id"]
    elif change == "manifest":
        (root / "manifest.json").write_text("{}")
    elif change in ("dev", "train", "inputs"):
        target = (
            root / "dev-inputs.jsonl" if change == "inputs" else root / f"worker/{change}.jsonl"
        )
        target.write_bytes(target.read_bytes() + b"\n")
    elif change == "perfect":
        for reply, example in zip(p, rows(root / "worker/dev.jsonl"), strict=True):
            reply["text"] = example["expected"]
    evidence.write_text(json.dumps(receipt))
    with pytest.raises(ValueError):
        practice(root, evidence, output)
    assert not output.exists()


def test_cli_no_raw_text_in_training_or_report(experiment):
    root, evidence, output = experiment
    receipt = json.loads(evidence.read_text())
    receipt["model"] = "private-name"
    evidence.write_text(json.dumps(receipt))
    command = [sys.executable, str(SCRIPT), "practice", str(root), str(evidence), str(output)]
    result = subprocess.run(command, check=True, capture_output=True)
    assert json.loads(result.stdout)["added"] == 384
    assert all(b"private-name" not in p.read_bytes() for p in output.iterdir())
    assert subprocess.run(command, capture_output=True).returncode == 2
