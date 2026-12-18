"""Check a dedicated two-field task without retaining any source values."""

import re
from typing import Literal

from pydantic import model_validator

from .connectors import strict_json
from .synthetic_examples import SEPARATORS, Recipe, instruction
from .trace_redaction import KEY


class NumericCheck(Recipe):
    input_format: Literal["json", "worksheet"]

    @model_validator(mode="after")
    def public_recipe(self):
        if self.input_format == "json" and self.task == "extract":
            raise ValueError("Use the extraction worksheet")
        if self.task == "compare":
            if not {"yes", "no"} <= self.model_fields_set:
                raise ValueError("Choose both replies explicitly")
        elif (self.yes, self.no) != ("ship", "hold"):
            raise ValueError("Only comparisons use custom labels")
        for name in (self.left, self.right, self.yes, self.no):
            if KEY.search(name) or not re.fullmatch(r"[A-Za-z][A-Za-z0-9 _-]{0,39}", name):
                raise ValueError("Choose short public field names and labels")
        return self


def _worksheet(rule: NumericCheck, prompt: str):
    header, sep, body = prompt.partition("\n")
    if not sep or header != instruction(rule):
        return None
    for delimiter, joiner in SEPARATORS:
        lines = body.split(joiner)
        if len(lines) != 2:
            continue
        fields = {}
        for line in lines:
            key, mark, value = line.rpartition(delimiter)
            if not mark or not re.fullmatch(r"-?(0|[1-9][0-9]{0,14})", value):
                return None
            fields[key] = int(value)
        return fields
    return None


def operands(rule: NumericCheck, prompt: str | None) -> tuple[int, int] | None:
    """Extra keys, multiple messages, contradictory instructions or a type mismatch abstain."""
    if not isinstance(prompt, str) or len(prompt) > 1024:
        return None
    try:
        obj = strict_json(prompt) if rule.input_format == "json" else _worksheet(rule, prompt)
    except (ValueError, RecursionError, OverflowError):
        return None
    if not isinstance(obj, dict) or set(obj) != {rule.left, rule.right}:
        return None
    if any(type(v) is not int or abs(v) >= 10**15 for v in obj.values()):
        return None
    return obj[rule.left], obj[rule.right]


def numeric_issue(rule: NumericCheck, values: tuple[int, int], answer: str) -> str | None:
    """Return a public reason only. Recompute independently of the synthetic label."""
    x, y = values
    if rule.task == "compare":
        if answer.strip() not in (rule.yes, rule.no):
            return "unexpected_label"
        expected = rule.no if x < y else rule.yes
        return None if answer.strip() == expected else "wrong_decision"
    if rule.task == "difference":
        return None if answer.strip() == str(x - y) else "wrong_difference"
    try:
        actual = strict_json(answer)
    except (ValueError, RecursionError, OverflowError):
        return "invalid_json"
    if not isinstance(actual, dict):
        return "not_object"
    if any(type(n) is not int for n in actual.values()) or actual != {rule.left: x, rule.right: y}:
        return "wrong_extraction"
    return None
