import json
import re
import runpy
from pathlib import Path

import pytest

pilot = runpy.run_path(str(Path(__file__).parents[1] / "scripts/lora_quality_pilot.py"))


def test_fresh_balanced_data_has_no_feature_overlap_or_answer_in_identifiers(tmp_path):
    folder = tmp_path / "quality"
    protocol = pilot["prepare"](folder)
    seen, identifiers = set(), set()
    for filename, expected_hash in protocol["files"].items():
        assert pilot["digest"](folder / filename) == expected_hash
        rows = [json.loads(line) for line in (folder / filename).read_text().splitlines()]
        for row in rows:
            prompt = row.get("prompt", row.get("input"))
            label = row.get("completion", row.get("expected"))
            identifier = re.search(r"Work order ([^;]+)", prompt).group(1)
            assert not any(value.lower() in identifier for value in pilot["LABELS"])
            assert identifier not in identifiers
            identifiers.add(identifier)
            state, required, stock = re.search(
                r"clearance=(\w+); parts required=(\d+); parts on hand=(\d+)", prompt
            ).groups()
            required, stock = int(required), int(stock)
            assert required > 21
            features = state, required, stock
            assert features not in seen
            seen.add(features)
            expected = (
                "SAFETY_HOLD"
                if state != "APPROVED"
                else "WAIT_FOR_PARTS"
                if stock < required
                else "READY"
            )
            assert label == expected
    assert protocol["counts"] == {
        split: dict.fromkeys(pilot["LABELS"], count)
        for split, count in (("train", 64), ("dev", 16), ("test", 32))
    }
    with pytest.raises(FileExistsError):
        pilot["prepare"](folder)
    other = tmp_path / "same-seed"
    assert pilot["prepare"](other) == protocol


def results(failed=()):
    return [
        {"id": label, "expected": label, "passed": label not in failed} for label in pilot["LABELS"]
    ]


def test_collapsed_candidate_fails_without_reading_fresh_test():
    def forbidden(_):
        pytest.fail("Fresh test must remain unused when development fails")

    outcome = pilot["qualify_test"](
        results(), results(("READY", "SAFETY_HOLD")), forbidden, 0.9, 0.95
    )
    assert outcome["status"] == "dev_rejected"
    assert not outcome["test_evaluated"]


def test_test_regression_is_not_promoted_after_passing_development():
    calls = []

    def evaluate(role):
        calls.append(role)
        return results() if role == "baseline" else results(("SAFETY_HOLD",))

    outcome = pilot["qualify_test"](results(), results(), evaluate, 0.9, 0.95)
    assert calls == ["baseline", "trained"]
    assert outcome["status"] == "test_rejected" and outcome["test_evaluated"]
    assert not outcome["test_gate"]["passed"]
    with pytest.raises(ValueError, match="identity"):
        pilot["gate"](results(), list(reversed(results())), 0.9)
