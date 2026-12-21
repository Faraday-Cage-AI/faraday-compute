"""Fresh, reproducible practice. No source records enter the generator."""

import re
from collections import Counter
from random import Random
from typing import Literal

from pydantic import ConfigDict, Field, model_validator

from .efficiency.records import Record, parse_answer
from .learning_models import Contract
from .reviewed_uploads import Example
from .source_data import encode, sha

Skill = Literal["repair", "shipment", "inspection", "parts", "order_release"]
_CUES = {
    "repair": r"\b(?:repairs?|rework)\b",
    "shipment": r"\b(?:unshipped|shipment|ship)\b",
    "inspection": r"\b(?:inspection|defects?)\b",
    "parts": r"\b(?:shortage|replenishment|reorder)\b",
}


def suggest(prompt, expected):
    """Identify the task family of a reviewed failure, never infer a business rule from it."""
    answer = parse_answer(expected)
    question, sep, _ = prompt.partition("\n---\n")
    if not answer or not sep:
        return None
    try:
        if Record.parse(prompt).ref != answer["id"]:
            return None
    except ValueError:
        return None
    found = [skill for skill, pattern in _CUES.items() if re.search(pattern, question, re.I)]
    return found[0] if len(found) == 1 else None


class RecordPractice(Contract):
    model_config = ConfigDict(
        json_schema_extra={
            "if": {"properties": {"task": {"const": "order_release"}}},
            "then": {
                "properties": {"count": {"multipleOf": 4}, "offset": {"multipleOf": 4}},
                "if": {"properties": {"offset": {"const": 0}}},
                "then": {"properties": {"count": {"minimum": 12}}},
            },
            "else": {"properties": {"varied_wording": {"const": False}, "pairs": {"const": False}}},
        }
    )
    task: Skill
    seed: int = Field(ge=0, le=2147483647, strict=True)
    count: int = Field(default=60, ge=1, le=1000, strict=True)
    offset: int = Field(default=0, ge=0, le=999, strict=True)
    varied_wording: bool = Field(default=False, strict=True, exclude_if=lambda v: not v)

    pairs: bool = Field(
        default=False,
        strict=True,
        exclude_if=lambda value: not value,
        description="Include opposite decisions for synthetic order preferences.",
    )

    @model_validator(mode="after")
    def bounds(self):
        if self.pairs and self.task != "order_release":
            raise ValueError("Synthetic preferences require a binary order decision")
        if self.varied_wording and self.task != "order_release":
            raise ValueError("Separate wording is available for grouped order decisions only")
        if self.task == "order_release" and (
            self.offset % 4 or self.count % 4 or (not self.offset and self.count < 12)
        ):
            raise ValueError("Use whole groups of four orders. Start with at least 12 examples.")
        if (self.offset == 0 and self.count < 3) or self.offset + self.count > 1000:
            raise ValueError("Start with at least three examples and keep the total within 1000")
        return self


_QUESTIONS = {
    "repair": "Subtract completed repairs from assigned units. Is any work left?",
    "shipment": "Subtract shipped boxes times box size from units ordered. Ship again?",
    "inspection": "Subtract false alarms from reported defects. Does the result exceed the limit?",
    "parts": "Subtract stock and usable returns from demand. Any shortage? Floor at zero.",
}
_LABELS = {
    "repair": (("Assigned", "Awaiting repair at intake"), ("Completed", "Repaired and cleared")),
    "shipment": (
        ("Ordered", "Units on order"),
        ("Boxes shipped", "Dispatched boxes"),
        ("Units per box", "Box size"),
    ),
    "inspection": (
        ("Reported defects", "Defects at intake"),
        ("False alarms", "Cleared after inspection"),
        ("Limit", "Allowed defects"),
    ),
    "parts": (
        ("Demand", "Parts required"),
        ("Available stock", "Available now"),
        ("Usable returns", "Returns cleared for use"),
    ),
}


def practice_case(task, seed, i, anchor):
    """Use a distinct operand per case. Shuffle relevant values among unrelated counts."""
    rng = Random(f"practice-v1/{task}/{seed}/{i}")
    delta = rng.choice((0, 1)) if i % 2 == 0 else rng.randint(2, 90)
    other = rng.randint(2, 30)
    if task == "repair":
        args = [anchor + delta, anchor]
    elif task == "shipment":
        args = [anchor * other + delta, other, anchor]
    elif task == "inspection":
        defects = other + delta
        limit = defects + rng.choice((-1, 1)) * delta
        args = [anchor + defects, anchor, limit]
    else:
        args = [anchor + other + rng.choice((-delta, delta)), anchor, other]
    lines = [(j, rng.choice(names), args[j]) for j, names in enumerate(_LABELS[task])]
    lines.append(
        (
            -1,
            rng.choice(("Prior estimate", "Voided quantity", "Previous count")),
            rng.randint(1, 200),
        )
    )
    rng.shuffle(lines)
    slots = tuple(next(k for k, line in enumerate(lines) if line[0] == j) for j in range(len(args)))
    reference = task.upper()[:4] + "-" + str(100000 + (seed * 1009 + anchor * 7919) % 900000)
    body = "\n".join(f"{key}: {v}" if rng.randrange(2) else f"{v} {key}" for _, key, v in lines)
    prompt = (
        "Return JSON with id, units (integer) and yes_no (yes or no).\n"
        + _QUESTIONS[task]
        + "\n---\n"
        + reference
        + "\n"
        + body
    )
    return prompt, slots, args


def training_record(prompt, answer):
    """Recover annotations from reviewed practice training rows only, without a seed."""
    task = suggest(prompt, answer)
    if not task:
        return None
    record = Record.parse(prompt)
    # The generator shuffles both field order and the position of each number.
    # Require an unambiguous label for every operand and verify the approved answer.
    slots = []
    index = 0
    fields = {}
    for line in record.template.splitlines():
        if "0" not in line:
            continue
        if line.count("0") != 1:
            return None
        label = line.strip("0: ").casefold()
        if label in fields:
            return None
        fields[label] = index
        index += 1
    for names in _LABELS[task]:
        hits = [fields[n.casefold()] for n in names if n.casefold() in fields]
        if len(hits) != 1:
            return None
        slots.append(hits[0])
    if record.execute(task, slots) != parse_answer(answer):
        return None
    return record, task, tuple(slots)


def practice_examples(spec: RecordPractice):
    """Recompute every target using the typed record executor. Generate no customer identifiers."""
    if spec.task == "order_release":
        from .order_practice import order_practice

        return order_practice(spec)
    anchors = Random(spec.seed).sample(range(100, 10100), 1000)
    rows = []
    labels = Counter()
    stop = spec.offset + spec.count
    for i in range(spec.offset, stop):
        prompt, slots, args = practice_case(spec.task, spec.seed, i, anchors[i])
        answer = Record.parse(prompt).execute(spec.task, slots)
        if answer is None:
            raise ValueError("Invalid practice calculation")
        labels[answer["yes_no"]] += 1
        row = Example(
            row=i + 1,
            group=sha(encode([spec.task, *args])),
            prompt=prompt,
            answer=encode(answer).decode(),
        )
        rows.append(row.model_dump(exclude_none=True))
    return {
        "recipe": spec.model_dump(),
        "version": "record-practice-v1",
        "evidence_kind": "synthetic",
        "count": len(rows),
        "edge_cases": (stop + 1) // 2 - (spec.offset + 1) // 2,
        "labels": dict(labels),
        "metric": "json_match",
        "rows": rows,
        "model_requests": 0,
    }
