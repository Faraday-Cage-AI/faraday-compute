"""Propose integer counterexamples for review, using only the training data."""

import re
from dataclasses import dataclass

from .connectors import strict_json
from .source_data import encode

INTEGER = re.compile(r"(?:0|[1-9][0-9]{0,8})")
IDENTIFIER = re.compile(r"(?:id|number|name|ref|code|sku|zip|phone|date|year)$", re.IGNORECASE)


def flat_record(prompt):
    if not prompt.startswith("{"):
        return None
    try:
        record = strict_json(prompt)
    except (ValueError, RecursionError):
        return None
    if (
        not isinstance(record, dict)
        or not record
        or not all(type(v) in (str, int) for v in record.values())
        # Keep numeric IDs and operands exact. A JSON -0 would become 0 on re-encoding.
        or re.search(r":\s*-0\s*[,}]", prompt)
    ):
        return None
    # A JSON string in a prompt can contain an escaped, unpaired surrogate
    # even when the upload itself is valid UTF-8.
    try:
        encode(record)
    except UnicodeEncodeError:
        return None
    return record


@dataclass(frozen=True)
class Boundary:
    left: str
    right: str
    inclusive: bool
    below: str
    above: str

    def cross(self, record, answer):
        # The nearest integer on the opposite side of this comparison.
        first_above = int(record[self.right]) + int(self.inclusive)
        new_value = first_above if answer == self.below else first_above - 1
        if new_value < 0 or new_value > 999_999_999:
            return None
        value = new_value if type(record[self.left]) is int else str(new_value)
        prompt = encode({**record, self.left: value}).decode()
        return prompt, self.above if answer == self.below else self.below


def find_boundary(records, labels, groups):
    """Require two repeated outcomes and one unambiguous, fully supported rule."""
    if not records or any(r is None for r in records) or len(set(labels)) != 2:
        return None
    if any(len(label) > 64 or not re.fullmatch(r"[\w .-]+", label) for label in labels):
        return None
    if any(len(r) > 50 or r.keys() != records[0].keys() for r in records):
        return None
    for label in set(labels):
        if len({g for g, y in zip(groups, labels, strict=True) if y == label}) < 3:
            return None
    fields = sorted(
        k
        for k in records[0]
        if re.fullmatch(r"[\w .-]{1,80}", k)
        and not IDENTIFIER.search(k)
        and len({type(r[k]) for r in records}) == 1
        and all(INTEGER.fullmatch(str(r[k])) for r in records)
        and len({r[k] for r in records}) >= 2
    )
    if not 2 <= len(fields) <= 8:
        return None
    match = None
    for i, left in enumerate(fields):
        for right in fields[i + 1 :]:
            outcomes = {-1: set(), 0: set(), 1: set()}
            for record, label in zip(records, labels, strict=True):
                a, b = int(record[left]), int(record[right])
                outcomes[(a > b) - (a < b)].add(label)
            # Without examples at equality we cannot identify the tie rule.
            if any(len(v) != 1 for v in outcomes.values()) or outcomes[-1] == outcomes[1]:
                continue
            if match is not None:
                return None
            match = Boundary(
                left,
                right,
                outcomes[0] == outcomes[-1],
                next(iter(outcomes[-1])),
                next(iter(outcomes[1])),
            )
    return match
