"""Offline scoring tests on a tiny invented schema. No external datasets or API requests."""

import hashlib
import json
import runpy
from pathlib import Path

import pytest

bench = runpy.run_path(str(Path(__file__).parents[1] / "examples/structured_extraction.py"))
schema = {
    "Shipping": {
        "slots": [
            {"name": "city", "is_categorical": False},
            {"name": "speed", "is_categorical": True, "possible_values": ["express", "ground"]},
            {"name": "fee", "is_categorical": False},
        ],
        "intents": [{"required_slots": ["city"], "optional_slots": {"speed": "ground"}}],
    }
}
services = list(schema)
cases = [{"id": str(j), "services": services, "prompt": f"Test {j}"} for j in range(2)]
refs = {c["id"]: {"Shipping": {"city": ["Portland", "Portland OR"]}} for c in cases}


def result(i, answer, cost="0.001", complete=True):
    return {
        "id": str(i),
        "prompt_sha256": hashlib.sha256(cases[i]["prompt"].encode()).hexdigest(),
        "result": json.dumps({"Shipping": answer}),
        "complete": complete,
        "cost_usd": cost,
    }


def score(*rows):
    return bench["score"](cases, refs, schema, rows)


def test_no_annotations_in_prompt_and_only_schema_inputs():
    turns = [{"speaker": "USER", "utterance": "Hi", "frames": [{"state": "secret"}]}]
    text = bench["prompt"](services, turns, schema)
    assert "Shipping: city, speed [express|ground]" in text
    assert "User: Hi" in text
    assert all(s not in text for s in ("secret", "fee", "Portland"))


def test_paired_filter_counts_every_dollar_and_does_not_guess_wrong_values():
    report = score(
        result(1, {"city": "Portland   or", "fee": "5", "speed": "overnight"}),
        result(0, {"city": "Portlandia"}, "0.002"),
    )
    assert report["fixed"] == 1 and report["broken"] == 0
    assert report["raw"]["usd_per_1000_correct"] is None
    assert report["schema_filtered"] == {"correct": 1, "accuracy": 0.5, "usd_per_1000_correct": 3.0}


def test_valid_extra_fields_are_errors_and_all_services_must_be_present():
    extra = result(0, {"city": "Portland", "speed": "ground"})
    missing = result(1, {})
    missing["result"] = "{}"
    assert score(extra, missing)["schema_filtered"]["correct"] == 0
    assert bench["grade"]('{"Shipping":{}}', True, services, schema, {"Shipping": {}}) == (
        True,
        True,
    )
    assert bench["grade"]("{}", True, services, schema, {"Shipping": {}}) == (False, False)


@pytest.mark.parametrize(
    "bad",
    [
        '{"Shipping":{"city":"wrong","city":"Portland"}}',
        '{"Shipping":{},"Shipping":{"city":"Portland"}}',
        '{"Shipping":{"city":"Portland","fee":NaN}}',
        '{"Shipping":{"city": ["Portland"]}}',
        '{"Shipping":true}',
        "[]",
        "no result",
    ],
)
def test_invalid_and_truncated_are_failures(bad):
    first = result(0, {})
    first["result"] = bad
    report = score(first, result(1, {"city": "Portland"}, complete=False))
    assert report["raw"]["correct"] == report["schema_filtered"]["correct"] == 0
    assert report["inference_usd"] == 0.002


def test_unknown_cost_blocks_financial_claims_including_failed_requests():
    report = score(result(0, {"city": "PORTLAND"}), result(1, {}, None, False))
    assert report["unknown_costs"] == 1 and report["inference_usd"] is None
    for arm in ["raw", "schema_filtered"]:
        assert report[arm]["accuracy"] == 0.5
        assert report[arm]["usd_per_1000_correct"] is None


@pytest.mark.parametrize("cost", ["-1", "Infinity", "0.00000000000001", True, 1, "1e7"])
def test_invalid_amount_rejected(cost):
    with pytest.raises(ValueError, match="USD"):
        score(result(0, {}, cost), result(1, {}))


def test_partial_or_unpaired_submissions_rejected():
    first, second = result(0, {}), result(1, {})
    with pytest.raises(ValueError, match="Every case"):
        score(first)
    with pytest.raises(ValueError, match="Duplicate"):
        score(first, first)
    with pytest.raises(ValueError, match="mismatched"):
        score(first, dict(second, prompt_sha256=first["prompt_sha256"]))
    with pytest.raises(ValueError, match="Duplicate"):
        bench["parse"]('{"cost_usd":"0.01","cost_usd":"0"}')
