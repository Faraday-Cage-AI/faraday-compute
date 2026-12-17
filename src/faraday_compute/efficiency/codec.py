"""The seven synthetic schemas shared by live and compiled structured workers."""

import hashlib
import json
import re
from dataclasses import dataclass

LABELS = {
    "release": ("hold", "ship"),
    "available": ("hold", "ship"),
    "quality": ("inspect", "accept"),
    "build": ("block", "promote"),
    "support": ("wait", "escalate"),
    "freight": ("split", "load"),
}
SYMBOLS = "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz"


@dataclass(frozen=True)
class Record:
    # A lookup has a candidate for each row. Decisions have one candidate.
    features: tuple[str, ...]
    rows: tuple[tuple[str, int], ...] = ()


def _rank_pair(a: int, b: int) -> tuple[str, str]:
    """Bound two quantities for a fixed schema. No direction or verdict is supplied."""
    # A common offset preserves equalities and order. Clipping can only affect
    # opposite ends of the scale because the offset straddles the midpoint.
    offset = (a + b) // 2 - 5 - (a + b) % 5
    return tuple(SYMBOLS[max(0, min(15, v - offset))] for v in (a, b))


def encode(kind: str, prompt: str) -> Record:
    """Encode a validated generated request. This is not a free-text parser."""
    body = prompt.splitlines()[-1]
    if kind == "lookup":
        lines = prompt.splitlines()
        left, right = re.findall(r"SKU-\d{5}-\d+", lines[0])
        rows = []
        for line in lines[1:]:
            sku, units = line.split(" | ")
            rows.append((sku, int(units.removesuffix(" units"))))
        if not 2 <= len(rows) <= 24 or len(set(k for k, v in rows)) != len(rows) or left == right:
            raise ValueError("expected distinct lookup rows")
        # A bijection, independent of row order and which keys are requested.
        # The model must match symbols. No selected row position enters a feature.
        keys = sorted((k for k, _ in rows), key=lambda s: hashlib.sha256(s.encode()).digest())
        token = dict(zip(keys, SYMBOLS, strict=False))
        return Record(
            tuple("L" + token[left] + token[right] + token[k] for k, _ in rows), tuple(rows)
        )
    if kind == "release":
        d = dict(field.split() for field in body.split(" | "))
        tag = "R" + d["QA"]
        a, b = int(d["Stock"]) - int(d["Reserved"]), int(d["Order"])
    elif kind == "available":
        a, b = map(int, re.findall(r"\d+", body))
        tag = "AA"
    else:
        data = json.loads(body)
        if kind == "quality":
            tag = "Q" + data["certificate"]
            a, b = data["tolerance_um"], abs(data["measured_um"] - data["nominal_um"])
        elif kind == "build":
            # The second symbol encodes both flags, independently of coverage.
            tag = (
                "B"
                + {"approved": ("A", "B"), "pending": ("C", "D")}[data["review"]][
                    bool(data["failures"])
                ]
            )
            a, b = data["coverage_bp"], data["minimum_bp"]
        elif kind == "support":
            tag = "S" + {"open": "A", "closed": "B", "paused": "C"}[data["state"]]
            a, b = data["now_min"] - data["created_min"], data["sla_min"]
        elif kind == "freight":
            tag = "F" + {"cleared": "A", "restricted": "B"}[data["lane"]]
            a, b = data["limit_kg"] - data["tare_kg"], data["count"] * data["kg_each"]
        else:
            raise ValueError("unknown task")
    return Record((tag + "".join(_rank_pair(a, b)),))


def render(kind: str, record: Record, classes: list[int]) -> str:
    """Only render a valid prediction. Abstentions and duplicate pointers fail."""
    if len(classes) != len(record.features):
        raise ValueError("invalid prediction count")
    if kind != "lookup":
        return LABELS[kind][classes[0]] if classes[0] in (0, 1) else ""
    if classes.count(1) != 1 or classes.count(2) != 1:
        return ""
    items = []
    for label in (1, 2):
        key, qty = record.rows[classes.index(label)]
        items.append(dict(sku=key, units=qty))
    return json.dumps(items, separators=(",", ":"))


def predict(kind, record, scores):
    if not record.rows:
        return render(kind, record, [int(scores[0][1] > scores[0][0])])
    # Highest likelihood distinct pair of pointers, using the head alone.
    first = [b - a for a, b, c in scores]
    second = [c - a for a, b, c in scores]
    a, b = max(
        ((i, j) for i in range(len(first)) for j in range(len(second)) if i != j),
        key=lambda p: first[p[0]] + second[p[1]],
    )
    labels = [0] * len(scores)
    labels[a], labels[b] = 1, 2
    return render(kind, record, labels)
