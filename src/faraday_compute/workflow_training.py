"""Workflow supervision and bounded, content-free RL diagnostics."""

import json

from .environment_runtime import NativeReplaySession, act_tool, native_action


class NoRewardSignalError(ValueError):
    """A completed workflow RL run supplied no within-task reward contrast."""


def training_messages(messages):
    """HF templates consume parsed arguments, while the inference API uses JSON strings."""
    result = json.loads(json.dumps(messages))
    for message in result:
        for call in message.get("tool_calls", []):
            call["function"]["arguments"] = json.loads(call["function"]["arguments"])
        if message["role"] == "tool":
            message["name"] = "act"
    return result


def supervised_turns(tasks):
    """One next-action example per reviewed step; future observations never enter its prompt."""
    for task in tasks:
        session = NativeReplaySession(task)
        actions = [
            {"tool": call["name"], "arguments": call["arguments"]} for call in task["calls"]
        ] + [{"final": task["expected"]}]
        for index, action in enumerate(actions):
            message = native_action(action, f"call_{index}")
            yield {
                "prompt": training_messages(session.messages),
                "completion": training_messages([message]),
                "tools": [act_tool()],
            }
            session.step(message)
        if session.status != "passed":
            raise ValueError("Reviewed workflow does not pass its own reference path")


def tokenize_supervision(tasks, tokenizer, max_length):
    """Supervise only the next assistant call, never instructions or recorded observations."""
    rows = []
    for turn in supervised_turns(tasks):
        options = dict(tools=turn["tools"], tokenize=True, return_dict=False)
        prompt = tokenizer.apply_chat_template(
            turn["prompt"], add_generation_prompt=True, **options
        )
        complete = tokenizer.apply_chat_template(
            turn["prompt"] + turn["completion"], add_generation_prompt=False, **options
        )
        if complete[: len(prompt)] != prompt or len(complete) <= len(prompt):
            raise ValueError("Workflow SFT requires a prefix-preserving tool-calling template")
        # Some chat templates silently omit tool calls. Detect that before loading weights.
        changed = json.loads(json.dumps(turn["completion"]))
        changed[0]["tool_calls"][0]["function"]["arguments"]["action_json"] = "template_probe"
        render = dict(tools=turn["tools"], tokenize=False, add_generation_prompt=False)
        if tokenizer.apply_chat_template(turn["prompt"] + changed, **render) == (
            tokenizer.apply_chat_template(turn["prompt"] + turn["completion"], **render)
        ):
            raise ValueError("Workflow SFT template does not render tool arguments")
        if len(complete) > max_length:
            raise ValueError(
                "Workflow SFT example exceeds the sequence limit; no truncation allowed"
            )
        rows.append(
            {
                "input_ids": complete,
                "completion_mask": [0] * len(prompt) + [1] * (len(complete) - len(prompt)),
            }
        )
    return rows


class WorkflowRewardSignal:
    """Single-process GRPO group counts; no prompts, tool arguments or outputs retained."""

    def __init__(self, generations):
        self.generations = generations
        self.groups = self.groups_with_contrast = self.rollouts = self.passed = 0

    def observe(self, rewards, task_ids):
        if len(rewards) != len(task_ids) or len(rewards) % self.generations:
            raise ValueError("Workflow reward groups are incomplete")
        for start in range(0, len(rewards), self.generations):
            group = rewards[start : start + self.generations]
            if len(set(task_ids[start : start + self.generations])) != 1:
                raise ValueError("Workflow reward group mixes different tasks")
            if any(value not in (0.0, 1.0) for value in group):
                raise ValueError("Workflow rewards must be finite binary scores")
            self.groups += 1
            self.groups_with_contrast += len(set(group)) > 1
            self.rollouts += len(group)
            self.passed += sum(value == 1.0 for value in group)

    def report(self):
        return {
            "status": "reward_signal_observed" if self.groups_with_contrast else "no_reward_signal",
            "groups": self.groups,
            "groups_with_reward_contrast": self.groups_with_contrast,
            "rollouts": self.rollouts,
            "passed_rollouts": self.passed,
            "scope": "training rollouts only; not held-out quality or proof of improvement",
        }
