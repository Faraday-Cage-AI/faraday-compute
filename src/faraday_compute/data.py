"""Local dataset validation and explicit, human-reviewed feedback preparation."""

import hashlib
import json
from pathlib import Path


def read_dataset(
    path: Path, kind: str, expected_sha256: str | None = None
) -> tuple[list[dict], str]:
    if kind not in ("sft", "sft_env", "dpo", "reward", "grpo", "grpo_env", "evaluation"):
        raise ValueError(
            "Dataset kind must be sft, sft_env, dpo, reward, grpo, grpo_env, or evaluation"
        )
    with path.open("rb") as handle:
        data = handle.read(64 * 1024 * 1024 + 1)
    if len(data) > 64 * 1024 * 1024:
        raise ValueError("Dataset exceeds 64 MiB")
    digest = hashlib.sha256(data).hexdigest()
    if expected_sha256 is not None and digest != expected_sha256:
        raise ValueError("Dataset SHA-256 mismatch")
    if kind in ("sft_env", "grpo_env"):
        from .connectors import strict_json
        from .environment_data import training_rows

        try:
            rows = training_rows(
                [strict_json(line) for line in data.decode().splitlines() if line.strip()]
            )
        except (ValueError, TypeError, KeyError, RecursionError):
            raise ValueError(
                "Invalid environment training package; use the reviewed train.grpo.jsonl export"
            ) from None
        return rows, digest
    required = {
        "sft": {"prompt", "completion"},
        "dpo": {"prompt", "chosen", "rejected"},
        "reward": {"prompt", "chosen", "rejected"},
        "grpo": {"prompt"},
        "evaluation": {"id", "input", "expected"},
    }[kind]
    rows, seen = [], set()
    for number, line in enumerate(data.decode().splitlines(), 1):
        if not line.strip():
            continue
        try:
            row = json.loads(line)
        except ValueError as exc:
            raise ValueError(f"Invalid JSON on row {number}") from exc
        if not isinstance(row, dict) or set(row) != required:
            raise ValueError(f"Row {number} must have fields {sorted(required)}")
        if any(not isinstance(v, str) or not v.strip() for v in row.values()):
            raise ValueError(f"Row {number} must contain nonempty strings")
        identity = row["id"] if kind == "evaluation" else row["prompt"].strip()
        if identity in seen:
            raise ValueError(f"Duplicate case or prompt on row {number}")
        if kind in ("dpo", "reward") and row["chosen"].strip() == row["rejected"].strip():
            raise ValueError(f"Preference choices are identical on row {number}")
        seen.add(identity)
        rows.append(row)
    if not rows:
        raise ValueError("Dataset is empty")
    return rows, digest


def check_overlap(training: Path, evaluation: Path, method: str = "sft") -> dict:
    train, _ = read_dataset(training, method)
    test, _ = read_dataset(evaluation, "evaluation")

    def normalize(text):
        return " ".join(text.split()).casefold()

    if method in ("sft_env", "grpo_env"):
        from .environment_runtime import canonical

        prompts = {
            normalize(
                row["task"]["input"]
                + "\nApproved recorded tool results:\n"
                + "\n".join(
                    canonical(
                        {"tool": c["name"], "arguments": c["arguments"], "result": c["result"]}
                    )
                    for c in row["task"]["calls"]
                )
            )
            for row in train
        } | {normalize(row["task"]["input"]) for row in train}
    else:
        prompts = {normalize(row["prompt"]) for row in train}
    overlap = sum(normalize(row["input"]) in prompts for row in test)
    return {
        "training_rows": len(train),
        "evaluation_rows": len(test),
        "overlapping_prompts": overlap,
        "passed": overlap == 0,
    }


def prepare_feedback(source: Path, output: Path) -> dict:
    """Export only explicitly approved corrections; never overwrite an existing dataset."""
    rows, skipped = [], 0
    with source.open() as handle:
        for number, line in enumerate(handle, 1):
            if not line.strip():
                continue
            row = json.loads(line)
            if not isinstance(row, dict):
                raise ValueError(f"Feedback row {number} must be an object")
            if row.get("approved") is not True:
                skipped += 1
                continue
            if any(
                not isinstance(row.get(key), str) or not row[key].strip()
                for key in ("input", "corrected_output")
            ):
                raise ValueError(f"Approved feedback row {number} needs input and corrected_output")
            rows.append({"prompt": row["input"], "completion": row["corrected_output"]})
    if not rows:
        raise ValueError("No approved feedback to export")
    if len({row["prompt"].strip() for row in rows}) != len(rows):
        raise ValueError("Resolve duplicate feedback prompts before preparing training data")
    with output.open("x") as handle:
        for row in rows:
            handle.write(json.dumps(row) + "\n")
    return {
        "exported": len(rows),
        "skipped": skipped,
        "sha256": hashlib.sha256(output.read_bytes()).hexdigest(),
    }
