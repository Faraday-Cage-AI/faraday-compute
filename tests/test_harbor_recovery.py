"""A lost slot is only observable after an attempted booking."""

import json
import re
import runpy
from collections import defaultdict

from faraday_compute.environment_runtime import ReplaySession

recovery = runpy.run_path("scripts/harbor_recovery.py")


def test_recovery_groups_are_atomic_and_fresh():
    original = runpy.run_path("scripts/harbor_observatory.py")
    old = original["tasks"](original["DEFAULT_SEED"])
    groups = {row["group"] for row in old}
    ids = {row["id"] for row in old}
    package, files = recovery["build"]("demo", "review", 675)
    assert package["evidence_kind"] == "synthetic"
    assert package == recovery["build"]("demo", "review", 675)[0]
    assert package != recovery["build"]("demo", "review", 287)[0]
    for split, count in (("train", 80), ("dev", 8), ("test", 16)):
        cases = [json.loads(line) for line in files[f"{split}.tasks.jsonl"].splitlines()]
        assert len(cases) == 8 * count
        by_target = defaultdict(dict)
        for case in cases:
            assert case["group"] not in groups and case["id"] not in ids
            ids.add(case["id"])
            windows = case["calls"][0]["result"]
            margin = "spare_minutes" in windows[0]
            mode = recovery["classify"](case)
            by_target[case["group"]][mode, margin] = case
            need = int(re.search(r"for (\d+) continuous", case["input"])[1])
            assert windows[0]["minutes"] >= need
            assert (windows[1]["minutes"] < need) == (mode == "short")
            assert len(case["calls"]) == (3 if mode in ("retry", "both_taken") else 2)
            for w in windows:
                if margin:
                    assert w.pop("spare_minutes") == w["minutes"] - need
                assert set(w) == {"site", "start", "minutes"}
        assert len(by_target) == count
        groups.update(by_target)
        for variants in by_target.values():
            assert len(variants) == 8
            for mode in recovery["MODES"]:
                raw, hint = variants[mode, False], variants[mode, True]
                assert raw["calls"] == hint["calls"]
                assert raw["expected"] == hint["expected"]
            retry = variants["retry", False]["calls"]
            assert retry[:2] == variants["both_taken", False]["calls"][:2]
            assert retry[:1] == variants["direct", False]["calls"][:1]


def test_a_refusal_is_not_a_reason_to_stop_if_backup_fits():
    package, _ = recovery["build"]("demo", "review", 675)
    for line in package["content"].splitlines():
        task = json.loads(line)
        replay = ReplaySession(task)
        for i, call in enumerate(task["calls"]):
            if i == 2:
                early = ReplaySession(task)
                for turn in task["calls"][:2]:
                    early.step({"tool": turn["name"], "arguments": turn["arguments"]})
                assert early.step({"final": "defer"})["reward"] == 0
            assert (
                replay.step({"tool": call["name"], "arguments": call["arguments"]})["reward"] == 0
            )
        assert replay.step({"final": task["expected"]})["reward"] == 1
