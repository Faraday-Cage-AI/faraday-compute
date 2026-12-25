"""Night Shift uses Studio's actual workflow importer and exact-path replay."""

import json
import re
import runpy
from collections import defaultdict

from faraday_compute.environment_models import EnvironmentImport
from faraday_compute.environment_runtime import ReplaySession

example = runpy.run_path("scripts/harbor_observatory.py")


def test_observatory_split_and_access(tmp_path):
    payload, files = example["build"]("demo", "review")
    assert payload == example["build"]("demo", "review")[0]
    assert payload != example["build"]("demo", "review", seed=10)[0]
    assert EnvironmentImport.model_validate(payload).evidence_kind == "synthetic"
    path = tmp_path / "environment.json"
    path.write_text(json.dumps(payload))
    _, summary = runpy.run_path("examples/managed_lora.py")["check_workflow"](path)
    assert summary["tasks"] == {"train": 99, "dev": 21, "test": 24}
    assert summary["test_request_limit_needed"] == 80
    page = example["preview"](files)
    groups = {}
    for split in ("train", "dev", "test"):
        for line in files[f"{split}.tasks.jsonl"].splitlines():
            task = json.loads(line)
            group = task["group"]
            assert groups.setdefault(group, split) == split
            assert (group in page) == (split == "dev")
            assert task["input"] not in page
    assert len(groups) == 48
    assert "__CASES__" not in page and "__LOGO__" not in page


def test_booking_rules():
    rows = example["tasks"](example["DEFAULT_SEED"])
    assert len({row["id"] for row in rows}) == len({row["input"] for row in rows}) == 144
    groups = defaultdict(list)
    for row in rows:
        groups[row["group"]].append(row)
        need = int(re.search(r"for (\d+) continuous", row["input"])[1])
        read, *tries = row["calls"]
        assert read["name"] == "windows" and not read["arguments"]
        early, late = read["result"]
        assert early["start"] < late["start"] and early["minutes"] >= need
        assert {early["site"], late["site"]} == {"East", "West"}
        assert tries[0]["arguments"] == {"site": early["site"]}
        if tries[0]["result"]["status"] == "confirmed":
            assert len(tries) == 1 and row["expected"] == early["site"]
        elif late["minutes"] >= need:
            assert len(tries) == 2 and tries[1]["arguments"] == {"site": late["site"]}
            assert tries[1]["result"] == {"status": "confirmed"}
            assert row["expected"] == late["site"]
        else:
            assert len(tries) == 1 and late["minutes"] == need - 1
            assert row["expected"] == "defer"
    for variants in groups.values():
        assert len(variants) == 3
        assert {r["expected"] for r in variants} == {"East", "West", "defer"}
        assert len({r["input"].split(": ", 1)[1] for r in variants}) == 1
        direct, retry = sorted(
            (r for r in variants if r["expected"] != "defer"), key=lambda r: len(r["calls"])
        )
        assert direct["calls"][0] == retry["calls"][0]
        assert retry["calls"][1]["result"] == {"status": "taken"}


def test_only_complete_recorded_paths_earn_credit():
    for row in example["tasks"](example["DEFAULT_SEED"]):
        actions = [{"tool": c["name"], "arguments": c["arguments"]} for c in row["calls"]]
        final = {"final": row["expected"]}
        session = ReplaySession(row)
        for action in actions:
            assert session.step(action)["reward"] == 0
        assert session.step(final)["reward"] == 1

        first, second = (w["site"] for w in row["calls"][0]["result"])
        wrong = {"final": second if row["expected"] == first else first}
        # Guess, skip the first window (or book a short one), or misreport a booking.
        prefix = actions if row["expected"] == "defer" else actions[:1]
        backup = {"tool": "reserve", "arguments": {"site": second}}
        for attempt in ([final], [*prefix, backup], [*actions, wrong]):
            session = ReplaySession(row)
            for action in attempt:
                result = session.step(action)
            assert result["terminated"] and result["reward"] == 0
        for turn in example["scenario"](row)["turns"]:
            assert sum(state in {"running", "passed"} for state in turn.values()) == 1


def test_check_actions_fails_on_incompatible_tokenizer():
    import pytest

    class Tokenizer:
        eos_token_id = 0
        length = 50

        def apply_chat_template(self, messages, **kwargs):
            assert kwargs["enable_thinking"] is False
            return [1] * self.length

        def encode(self, answer, **kwargs):
            return list(answer.encode())

        def decode(self, target, **kwargs):
            return bytes(target[:-1]).decode()

    _, files = example["build"]("demo", "review")
    tokenizer = Tokenizer()
    result = example["check_actions"](files, tokenizer)
    assert result["actions"] == {"train": 330, "dev": 70, "test": 80}
    tokenizer.length = 465
    with pytest.raises(ValueError, match="token budget"):
        example["check_actions"](files, tokenizer)
