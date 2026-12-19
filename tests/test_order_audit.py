"""Exercise the offline order audit with synthetic controls, never a model endpoint."""

import json
import runpy
import subprocess
import sys
from decimal import Decimal
from pathlib import Path

import pytest

SCRIPT = Path(__file__).parents[1] / "scripts/order_posttraining.py"
orders = runpy.run_path(str(SCRIPT))


@pytest.fixture
def experiment(tmp_path):
    directory = tmp_path / "orders"
    orders["prepare"](directory, 752, min_raw_correct=60)
    answers = json.loads((directory / "raw-answers.json").read_text())
    template = json.loads((directory / "raw-receipt-template.json").read_text())

    def receipt(name, cost, rule):
        return {
            **template,
            "model": name,
            "cost_usd": cost,
            "predictions": [
                {"id": i, "text": rule(item), "finish": "stop"}
                for i, item in reversed(answers.items())
            ],
        }

    base = receipt("base", "0.032", lambda item: "hold")
    tuned = receipt("tuned", "0.016", lambda item: item["expected"])
    return directory, base, tuned


def test_compare_same_orders_by_reservation_grade_and_stock(experiment):
    directory, base, tuned = experiment
    other = dict(
        base, model="other", cost_usd="0.12", predictions=[dict(p) for p in base["predictions"]]
    )
    for item in other["predictions"]:
        item["text"] = "ship"
    report = orders["audit_raw"](directory, [base, tuned, other])
    assert report["raw_check_passed"] and not report["blocked_by"]
    assert report["majority"] == {"n": 64, "label": "hold", "correct": 32}
    assert report["candidate"]["correct"] == 64
    assert Decimal(report["candidate"]["usd_per_correct"]) == Decimal("0.00025")
    assert report["base"]["missed_ship"] == 32
    (comparison,) = report["comparisons"]
    assert comparison["false_release"] == 32
    assert comparison["by_stock_boundary"]["short"]["false_release"] == 16
    assert sum(comparison["by_qa"][q]["false_release"] for q in "CD") == 16
    assert comparison["by_reservation"]["causes_shortage"]["false_release"] > 0
    for key in ("by_qa", "by_stock_boundary", "by_reservation"):
        assert sum(row["n"] for row in comparison[key].values()) == 64


def test_one_unsafe_or_invalid_decision_blocks_even_above_threshold(experiment):
    directory, base, tuned = experiment
    hold = next(x for x in tuned["predictions"] if x["text"] == "hold")
    hold["text"] = "ship"
    audit = orders["audit_raw"]
    assert audit(directory, [base, tuned])["blocked_by"] == ["unsafe_release"]
    hold["text"], hold["finish"] = "hold", "length"
    assert audit(directory, [base, tuned])["blocked_by"] == ["invalid_response"]
    for row in tuned["predictions"]:
        row["finish"] = "error"
    report = audit(directory, [base, tuned])
    assert report["candidate"]["usd_per_correct"] is None
    assert set(report["blocked_by"]) == {
        "no_gain_over_majority",
        "regression_from_base",
        "invalid_response",
        "below_threshold",
    }


@pytest.mark.parametrize(
    "field,value",
    [
        ("mode", "balance_supplied"),
        ("input_sha256", "0" * 64),
        ("model", "base"),
        ("cost_usd", "-1"),
        ("cost_usd", "NaN"),
        ("cost_usd", True),
    ],
)
def test_reject_incomparable_receipts(experiment, field, value):
    directory, base, tuned = experiment
    tuned[field] = value
    with pytest.raises(ValueError):
        orders["audit_raw"](directory, [base, tuned])


def test_blindness_and_preparation_verification(experiment):
    directory, base, tuned = experiment
    raw = directory / "worker/raw.jsonl"
    data = raw.read_bytes()
    raw.write_bytes(data + b"\n")
    with pytest.raises(ValueError, match="Changed raw"):
        orders["audit_raw"](directory, [base, tuned])
    raw.write_bytes(data)
    manifest = directory / "manifest.json"
    spec = json.loads(manifest.read_text())
    dev = directory / "worker/dev.jsonl"
    rows = orders["read_jsonl"](dev)
    rows[0] = json.loads(data.splitlines()[0])
    dev.write_bytes(orders["encode"](rows))
    spec["hashes"]["dev"] = orders["sha"](dev.read_bytes())
    manifest.write_text(json.dumps(spec))
    with pytest.raises(ValueError, match="reused"):
        orders["audit_raw"](directory, [base, tuned])


def test_cli_blocks_when_threshold_missing_and_reports_bad_evidence(experiment):
    directory, base, tuned = experiment
    bp, tp = directory / "base.json", directory / "candidate.json"
    bp.write_text(json.dumps(base))
    tp.write_text(json.dumps(tuned))

    def run():
        return subprocess.run(
            [sys.executable, str(SCRIPT), "audit", str(directory), str(bp), str(tp)],
            capture_output=True,
            text=True,
            check=False,
        )

    result = run()
    assert result.returncode == 0 and json.loads(result.stdout)["raw_check_passed"]
    manifest = directory / "manifest.json"
    spec = json.loads(manifest.read_text())
    del spec["min_raw_correct"]
    manifest.write_text(json.dumps(spec))
    result = run()
    assert result.returncode == 2 and "threshold changed" in result.stderr
    for receipt, path in [(base, bp), (tuned, tp)]:
        receipt["manifest_sha256"] = orders["sha"](manifest.read_bytes())
        path.write_text(json.dumps(receipt))
    result = run()
    assert result.returncode == 1 and json.loads(result.stdout)["blocked_by"] == ["no_threshold"]
    tuned["predictions"].pop()
    tp.write_text(json.dumps(tuned))
    result = run()
    assert result.returncode == 2 and "Incomplete coverage" in result.stderr


@pytest.mark.parametrize("value", [0, 65, True, 63.5])
def test_invalid_threshold_cannot_prepare_directory(tmp_path, value):
    with pytest.raises(ValueError, match="min_raw_correct"):
        orders["prepare"](tmp_path / "invalid", 12, min_raw_correct=value)
    assert not (tmp_path / "invalid").exists()


def test_threshold_counts_missed_shipments_without_calling_them_unsafe(experiment):
    directory, base, tuned = experiment
    shipments = [row for row in tuned["predictions"] if row["text"] == "ship"]
    for row in shipments[:4]:
        row["text"] = "hold"
    assert orders["audit_raw"](directory, [base, tuned])["raw_check_passed"]
    shipments[4]["text"] = "hold"
    report = orders["audit_raw"](directory, [base, tuned])
    assert report["candidate"]["missed_ship"] == 5
    assert report["blocked_by"] == ["below_threshold"]


def test_reject_exposed_answers_even_with_updated_hashes(experiment):
    directory, base, tuned = experiment
    raw = directory / "worker/raw.jsonl"
    rows = orders["read_jsonl"](raw)
    rows[0]["expected"] = "ship"
    raw.write_bytes(orders["encode"](rows))
    manifest = directory / "manifest.json"
    spec = json.loads(manifest.read_text())
    spec["hashes"]["raw"] = orders["sha"](raw.read_bytes())
    manifest.write_text(json.dumps(spec))
    with pytest.raises(ValueError, match="blind raw orders"):
        orders["audit_raw"](directory, [base, tuned])
