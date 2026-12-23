"""Evaluate the projected upload with Studio's actual, group-preserving splitter."""

from collections import Counter

from ..local_lora.orders import require_order
from ..record_practice import RecordPractice, practice_examples
from ..reviewed_uploads import partition_rows
from ..source_data import SourceStore, encode, normalize, sha

_PARTS = ("train", "dev", "test")
_ORDER_CASES = ("approved_enough", "approved_short", "blocked_enough", "blocked_short")


def preview_digest(preview):
    # Bind all pages, including row order, rejected answers and group identities. The
    # session UUID, local paths and requested page size are deliberately excluded.
    return sha(
        encode(
            {
                "evidence_kind": preview["evidence_kind"],
                "metric": preview["metric"],
                "rows": [row.model_dump(exclude_none=True) for row in preview["rows"]],
            }
        )
    )


def preview_split(preview):
    rows = preview["rows"]
    try:
        spec = partition_rows("preview", rows)
    except ValueError:
        return {"can_split": False, "warnings": ["need_more_independent_groups"]}

    by_group = {g: SourceStore._split(g, spec) for g in {r.group for r in rows}}
    parts = {key: [] for key in _PARTS}
    for row in rows:
        parts[by_group[row.group]].append(row)
    warnings = []
    result = {
        "can_split": True,
        "counts": {part: len(items) for part, items in parts.items()},
        "group_counts": dict(Counter(by_group.values())),
        "warnings": warnings,
    }
    if profile := preview.get("quality"):
        warnings.extend(profile["warnings"])
        if 2 <= profile["distinct_answers"] <= 12:
            for part, items in parts.items():
                if len({normalize(r.answer) for r in items}) < profile["distinct_answers"]:
                    warnings.append(f"{part}_missing_answer")
    # Never summarize or emit free-form customer targets here. Only the known
    # synthetic generators below have a bounded, explicit answer vocabulary.
    recipe = preview.get("recipe", {})
    task = recipe.get("task")
    if task not in {"compare", "order_release"}:
        return result
    labels = ("ship", "hold") if task == "order_release" else (recipe["yes"], recipe["no"])
    result["labels"] = {}
    for part, items in parts.items():
        counts = Counter(r.answer for r in items)
        result["labels"][part] = {label: counts[label] for label in labels}
        if any(not counts[label] for label in labels):
            warnings.append(f"{part}_missing_label")

    if task == "order_release":
        cases = {}
        prompts = {row.row: row.prompt for row in rows}
        if preview["version"] == "order-notes-v1":
            # Replay the typed worksheet for the same scenario instead of trying
            # to parse prose or assuming a fixed balance for every group.
            worksheet = practice_examples(RecordPractice(**{**recipe, "varied_wording": False}))
            for row, source in zip(rows, worksheet["rows"], strict=True):
                if (row.row, row.group, row.answer) != (
                    source["row"],
                    source["group"],
                    source["answer"],
                ):
                    raise ValueError("Order scenario changed")
                prompts[row.row] = source["prompt"]
        for part, items in parts.items():
            counts = Counter()
            for row in items:
                order = require_order(prompts[row.row])
                qa = "approved" if order.qa in ("A", "B") else "blocked"
                stock = "enough" if order.stock - order.reserved >= order.order else "short"
                counts[f"{qa}_{stock}"] += 1
            cases[part] = {key: counts[key] for key in _ORDER_CASES}
            if 0 in cases[part].values():
                warnings.append(f"{part}_missing_order_case")
        result["order_cases"] = cases
        if preview["version"] == "order-release-v1" and warnings:
            # Generate a separate candidate, never add relatives of evaluation rows
            # to the training partition or move an existing group.
            result["suggestion"] = {
                "tool": "preview_record_practice",
                "arguments": {
                    "task": "order_release",
                    "seed": recipe["seed"],
                    "count": min(1000, max(480, (len(rows) + 3) // 4 * 4)),
                    "pairs": recipe["pairs"],
                },
            }
    return result
