import json

import pytest

from faraday_compute.data import check_overlap, read_dataset
from faraday_compute.environment_runtime import NATIVE_PROMPT_PREFIX, act_tool
from faraday_compute.workflow_training import (
    WorkflowRewardSignal,
    supervised_turns,
    tokenize_supervision,
)


@pytest.fixture
def task():
    return {
        "id": "example",
        "input": "Look up item ONE.",
        "expected": "final-canary",
        "metric": "exact_match",
        "calls": [
            {
                "name": "lookup",
                "description": "Read a record.",
                "arguments": {"id": "ONE"},
                "result": {"text": "observation-canary"},
            }
        ],
    }


def test_supervision_has_causal_prompts_and_exact_next_calls(task):
    before = json.dumps(task)
    turns = list(supervised_turns([task]))
    assert json.dumps(task) == before
    assert len(turns) == 2
    assert turns[0]["prompt"][0]["content"].startswith(NATIVE_PROMPT_PREFIX)
    assert "observation-canary" not in json.dumps(turns[0])
    assert "final-canary" not in json.dumps(turns[0])
    assert "observation-canary" in json.dumps(turns[1]["prompt"])
    assert "final-canary" not in json.dumps(turns[1]["prompt"])
    for index, turn in enumerate(turns):
        assert turn["tools"] == [act_tool()]
        assert len(turn["completion"]) == 1
        call = turn["completion"][0]["tool_calls"][0]["function"]
        assert call["name"] == "act"
        action = json.loads(call["arguments"]["action_json"])
        assert action == (
            {"tool": "lookup", "arguments": {"id": "ONE"}}
            if index == 0
            else {"final": "final-canary"}
        )


class CharacterTokenizer:
    """Independent loss-mask oracle: each character is one token, roles explicitly framed."""

    def apply_chat_template(self, messages, *, tokenize, add_generation_prompt, **kwargs):
        text = "".join(
            f"<{m['role']}>" + json.dumps(m.get("tool_calls", m.get("content"))) + "</end>"
            for m in messages
        )
        if add_generation_prompt:
            text += "<assistant>"
        return list(map(ord, text)) if tokenize else text


def test_only_assistant_action_is_supervised_and_oversize_is_rejected(task):
    rows = tokenize_supervision([task], CharacterTokenizer(), 8000)
    for row in rows:
        supervised = "".join(
            chr(token)
            for token, label in zip(row["input_ids"], row["completion_mask"], strict=True)
            if label
        )
        assert "action_json" in supervised and "act" in supervised
        assert "observation-canary" not in supervised
        assert "Look up item ONE" not in supervised
        assert supervised.endswith("</end>")
    with pytest.raises(ValueError, match="no truncation"):
        tokenize_supervision([task], CharacterTokenizer(), 10)


def test_ignored_tool_calls_are_rejected(task):
    class IgnoringTokenizer(CharacterTokenizer):
        def apply_chat_template(self, messages, **kwargs):
            messages = [{k: v for k, v in m.items() if k != "tool_calls"} for m in messages]
            return super().apply_chat_template(messages, **kwargs)

    with pytest.raises(ValueError, match="does not render tool"):
        tokenize_supervision([task], IgnoringTokenizer(), 8000)


def test_different_tasks_do_not_create_false_reward_contrast():
    signal = WorkflowRewardSignal(2)
    signal.observe([0.0, 0.0, 1.0, 1.0], ["a", "a", "b", "b"])
    assert signal.report()["status"] == "no_reward_signal"
    assert signal.report()["passed_rollouts"] == 2
    signal.observe([0.0, 1.0], ["a", "a"])
    report = signal.report()
    assert report["status"] == "reward_signal_observed"
    assert report["groups"] == 3 and report["groups_with_reward_contrast"] == 1
    assert report["rollouts"] == 6
    assert not any(key in report for key in ("task_ids", "prompts", "completions"))


@pytest.mark.parametrize(
    "rewards,ids", [([0], ["a"]), ([0, 1], ["a", "b"]), ([float("nan"), 0], ["a", "a"])]
)
def test_bad_reward_groups_are_rejected(rewards, ids):
    with pytest.raises(ValueError):
        WorkflowRewardSignal(2).observe(rewards, ids)


def test_workflow_sft_plan_and_training_partition_contract(tmp_path, training, settings):
    from faraday_compute.environment_demo import example
    from faraday_compute.environment_service import EnvironmentService
    from faraday_compute.service import Service

    service = EnvironmentService(settings)
    manifest = service.create(*example(settings.tenant))
    folder = service.artifacts._folder("environments", manifest["id"])
    rows, digest = read_dataset(folder / "train.grpo.jsonl", "sft_env")
    assert len(rows) == manifest["counts"]["train"]
    assert check_overlap(folder / "train.grpo.jsonl", folder / "test.eval.jsonl", "sft_env")[
        "passed"
    ]
    invalid = tmp_path / "dev-package.jsonl"
    invalid.write_text(json.dumps(rows[0] | {"split": "dev"}) + "\n")
    with pytest.raises(ValueError, match="training package"):
        read_dataset(invalid, "sft_env")
    spec = type(training).model_validate(
        training.model_dump() | {"method": "sft_env", "dataset_sha256": digest}
    )
    plan = Service(settings).create(spec)
    assert plan["status"] == "draft"
    assert '"method": "sft_env"' in json.dumps(plan)


def test_worker_exits_unsuccessfully_for_missing_reward_signal(monkeypatch, capsys, tmp_path):
    from faraday_compute import training
    from faraday_compute.workflow_training import NoRewardSignalError

    config = tmp_path / "config.json"
    config.write_text("{}")
    monkeypatch.setattr("sys.argv", ["training", "--config", str(config)])

    def blocked(_):
        raise NoRewardSignalError("No reward signal; no model exported")

    monkeypatch.setattr(training, "train", blocked)
    with pytest.raises(SystemExit) as exc:
        training.main()
    assert exc.value.code == 2
    assert "no model exported" in capsys.readouterr().err
