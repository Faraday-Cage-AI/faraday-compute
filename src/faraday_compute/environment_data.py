"""Build portable, reviewed replay environments from explicitly imported workflow data."""

import re
from pathlib import Path

from pydantic import ValidationError

from . import environment_runtime
from .connectors import strict_json
from .environment_models import EnvironmentSpec, WorkflowTask
from .environment_runtime import ReplaySession, canonical
from .source_data import SourceStore, encode, jsonl, normalize, sha


def group_partition(spec: EnvironmentSpec, group: str) -> str:
    bucket = int(sha(encode([spec.split_seed, group]))[:16], 16) / 16**16
    if bucket < spec.train_fraction:
        return "train"
    return "dev" if bucket < spec.train_fraction + spec.dev_fraction else "test"


def chat_task(row: dict) -> dict:
    required = {"id", "group", "messages", "tools", "review_ref", "approved"}
    if not required <= set(row) or set(row) - required - {"metric", "reviewed_answer"}:
        raise ValueError("Chat traces need id, group, messages, tools and explicit review fields")
    messages = row["messages"]
    if not isinstance(messages, list) or not 2 <= len(messages) <= 26:
        raise ValueError("Use a bounded user, tool-call, tool-result, final-answer trace")
    if messages[0].get("role") != "user" or set(messages[0]) != {"role", "content"}:
        raise ValueError("Begin each trace with one user message")
    if not isinstance(row["tools"], list) or len(row["tools"]) > 12:
        raise ValueError("Provide at most twelve tool definitions")
    tools = {}
    for tool in row["tools"]:
        function = tool.get("function", {})
        if tool.get("type") != "function" or set(tool) != {"type", "function"}:
            raise ValueError("Use function tool definitions")
        if set(function) - {"name", "description", "parameters", "strict"}:
            raise ValueError("Unsupported tool definition fields")
        if function.get("name") in tools:
            raise ValueError("Tool names must be unique")
        tools[function["name"]] = function["description"]
    calls, used_ids, index = [], set(), 1
    while index < len(messages) - 1:
        assistant = messages[index]
        if assistant.get("role") != "assistant" or set(assistant) - {
            "role",
            "content",
            "tool_calls",
        }:
            raise ValueError("Expected one assistant tool call followed by its result")
        tool_calls = assistant.get("tool_calls")
        if not isinstance(tool_calls, list) or len(tool_calls) != 1:
            raise ValueError("Import one sequential tool call per assistant message")
        call = tool_calls[0]
        function = call["function"]
        if call.get("type") != "function" or call["id"] in used_ids:
            raise ValueError("Tool calls need unique IDs and function type")
        used_ids.add(call["id"])
        if set(call) != {"id", "type", "function"} or set(function) != {"name", "arguments"}:
            raise ValueError("Unsupported tool call fields")
        result = messages[index + 1]
        if (
            result.get("role") != "tool"
            or result.get("tool_call_id") != call["id"]
            or set(result) != {"role", "tool_call_id", "content"}
        ):
            raise ValueError("Each tool response must match the preceding call ID")
        arguments = function["arguments"]
        if isinstance(arguments, str):
            arguments = strict_json(arguments)
        content = result["content"]
        if not isinstance(content, str):
            raise ValueError("Tool message content must be text")
        try:
            content = strict_json(content)
        except ValueError:
            pass
        calls.append(
            {
                "name": function["name"],
                "description": tools[function["name"]],
                "arguments": arguments,
                "result": content,
            }
        )
        index += 2
    final = messages[-1]
    if (
        index != len(messages) - 1
        or final.get("role") != "assistant"
        or set(final) != {"role", "content"}
    ):
        raise ValueError("End each trace with a reviewed assistant answer")
    return {k: row[k] for k in ("id", "group", "review_ref", "approved")} | {
        "input": messages[0]["content"],
        "expected": row.get("reviewed_answer", final["content"]),
        "calls": calls,
        "metric": row.get("metric", "exact_match"),
    }


def validate_task(value: dict) -> dict:
    task = WorkflowTask.model_validate(value).model_dump(mode="json")
    if len(encode(task)) > 65536:
        raise ValueError("Each task must fit within 64 KiB")
    if task["metric"] == "json_match":
        task["expected"] = canonical(strict_json(task["expected"]))
    for call in task["calls"]:
        if len(encode(call["result"])) > 16000:
            raise ValueError("Each recorded tool response must fit within 16 KiB")
        if any(not key or len(key) > 100 for key in call["arguments"]):
            raise ValueError("Tool argument names must be nonempty and bounded")
    return task


def training_rows(rows: list[dict]) -> list[dict]:
    """Only explicit training partitions enter workflow SFT or GRPO."""
    if not 1 <= len(rows) <= 1000:
        raise ValueError("Use 1 to 1000 environment training tasks")
    seen, provenance = set(), None
    for row in rows:
        if (
            set(row) != {"split", "task", "evidence_kind", "environment_spec_sha256"}
            or row["split"] != "train"
        ):
            raise ValueError("Workflow training accepts only the train.grpo.jsonl partition")
        if row["evidence_kind"] not in ("customer", "synthetic"):
            raise ValueError("Environment evidence kind is required")
        if not re.fullmatch(r"[a-f0-9]{64}", row["environment_spec_sha256"]):
            raise ValueError("Environment provenance digest is required")
        boundary = (row["evidence_kind"], row["environment_spec_sha256"])
        if provenance is not None and provenance != boundary:
            raise ValueError("Do not mix environment training packages")
        provenance = boundary
        task = validate_task(row["task"])
        if task["id"] in seen:
            raise ValueError("Duplicate environment training task")
        seen.add(task["id"])
        row["task"] = task
    return rows


class EnvironmentStore(SourceStore):
    def build_environment(self, spec: EnvironmentSpec, content: str) -> dict:
        metadata, files = self.prepare_environment(spec, content)
        return self._write("environments", metadata, files)

    @staticmethod
    def prepare_environment(
        spec: EnvironmentSpec, content: str, *, require_partitions=True, dataset_splits=None
    ) -> tuple[dict, dict[str, bytes]]:
        """Validate and assemble a package in memory, without publishing any files."""
        if len(content.encode()) > 8 * 1024 * 1024:
            raise ValueError("Use a workflow export of at most 8 MiB")
        tasks, ids, prompts, lineage = [], set(), set(), []
        spec_body = spec.model_dump(mode="json")
        spec_digest = sha(encode(spec_body))
        for number, line in enumerate(content.splitlines(), 1):
            if not line.strip():
                continue
            try:
                value = strict_json(line)
                if spec.format == "chat_traces":
                    value = chat_task(value)
                task = validate_task(value)
            except (
                ValueError,
                TypeError,
                KeyError,
                IndexError,
                AttributeError,
                RecursionError,
                ValidationError,
            ):
                raise ValueError(
                    f"Review task on line {number}: use the documented fields, "
                    "bounded values and explicit approval"
                ) from None
            if task["id"] in ids or normalize(task["input"]) in prompts:
                raise ValueError("Resolve duplicate task IDs or normalized inputs before splitting")
            ids.add(task["id"])
            prompts.add(normalize(task["input"]))
            original_id = task["id"]
            task["id"] = sha(encode(task))
            split = group_partition(spec, task["group"])
            if dataset_splits is not None:
                # Loaded from the verified dataset's lineage, never a client-supplied split.
                split = dataset_splits[task["group"]]
            tasks.append((split, task))
            lineage.append(
                {
                    "task_id": task["id"],
                    "source_id": original_id,
                    "group": task["group"],
                    "split": split,
                    "review_ref": task["review_ref"],
                }
            )
            if len(tasks) > 1000:
                raise ValueError("Use at most 1000 reviewed tasks per environment")
        if len({task["metric"] for _, task in tasks}) > 1:
            raise ValueError("Use one answer metric per environment package")
        files, counts, groups = {}, {}, {}
        for split in ("train", "dev", "test"):
            selected = sorted(
                [task for partition, task in tasks if partition == split], key=lambda t: t["id"]
            )
            if not selected and require_partitions:
                raise ValueError(
                    f"Empty {split} partition; import more independent business groups"
                )
            counts[split], groups[split] = len(selected), len({t["group"] for t in selected})
            files[f"{split}.tasks.jsonl"] = jsonl(selected)
            examples = []
            for task in selected:
                context = (
                    task["input"]
                    + "\nApproved recorded tool results:\n"
                    + "\n".join(
                        canonical(
                            {"tool": c["name"], "arguments": c["arguments"], "result": c["result"]}
                        )
                        for c in task["calls"]
                    )
                )
                if dataset_splits is not None:
                    context = task["input"]
                examples.append({"id": task["id"], "input": context, "expected": task["expected"]})
            if split == "train":
                files["train.sft.jsonl"] = jsonl(
                    [{"prompt": e["input"], "completion": e["expected"]} for e in examples]
                )
                files["train.grpo.jsonl"] = jsonl(
                    [
                        {
                            "split": "train",
                            "task": t,
                            "evidence_kind": spec.evidence_kind,
                            "environment_spec_sha256": spec_digest,
                        }
                        for t in selected
                    ]
                )
            else:
                files[f"{split}.eval.jsonl"] = jsonl(examples)
        files["lineage.jsonl"] = jsonl(lineage)
        files["environment.py"] = Path(environment_runtime.__file__).read_bytes()
        return (
            {
                "spec": spec_body,
                "policy": spec.policy.model_dump(mode="json"),
                "evidence_kind": spec.evidence_kind,
                "source_sha256": sha(content.encode()),
                "counts": counts,
                "group_counts": groups,
                "task_count": len(tasks),
                "tool_names": sorted({c["name"] for _, task in tasks for c in task["calls"]}),
                "checks": {"group_holdout": True, "unique_inputs": True, "reviewed_tasks": True},
                "runtime": "recorded-path-v1",
                "reward": "all-recorded-tools-and-reviewed-answer",
                "metric": tasks[0][1]["metric"],
                "boundary": (
                    "Recorded-path coverage only. No live tools, model improvement "
                    "or deployment is established."
                ),
            },
            files,
        )

    def tasks(self, identifier: str, split: str) -> list[dict]:
        if split not in ("train", "dev", "test"):
            raise ValueError("Choose train, dev or test")
        self.load("environments", identifier)
        path = self._folder("environments", identifier) / f"{split}.tasks.jsonl"
        return [validate_task(strict_json(line)) for line in path.read_text().splitlines()]

    def verify_replay(self, identifier: str) -> dict:
        manifest = self.load("environments", identifier)
        checked = 0
        for split in ("train", "dev", "test"):
            for task in self.tasks(identifier, split):
                session = ReplaySession(task)
                for call in task["calls"]:
                    session.step({"tool": call["name"], "arguments": call["arguments"]})
                session.step({"final": task["expected"]})
                if session.reward != 1:
                    raise ValueError("Recorded path failed its grader")
                checked += 1
        return {
            "environment_id": identifier,
            "checked": checked,
            "passed": True,
            "evidence_kind": manifest["evidence_kind"],
            "model_requests": 0,
            "meaning": "Reference-path consistency check; not model performance",
        }
