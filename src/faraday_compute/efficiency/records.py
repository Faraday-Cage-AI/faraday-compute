"""Synthetic single-record extraction. Only the scorer reads the answer file."""

import json
import re
from dataclasses import dataclass
from typing import Literal

_REFERENCE = re.compile(r"\b[A-Z]{2,5}-[0-9]{5,6}\b")
_QUANTITY = re.compile(r"[0-9]+")
FieldKernel = Literal[
    "compact", "attention", "phrases", "dictionary", "glossary", "roles", "expanded_roles"
]
ROLE_KERNELS = ("roles", "expanded_roles")
GLOSSARY_KERNELS = ("glossary", *ROLE_KERNELS)
OPERATIONS = ("repair", "shipment", "inspection", "parts")


@dataclass(frozen=True)
class Record:
    ref: str
    numbers: tuple[int, ...]
    template: str

    @classmethod
    def parse(cls, prompt):
        if type(prompt) is not str or len(prompt) > 8192:
            raise ValueError("Expected a short synthetic record")
        body = prompt.rsplit("\n---\n", 1)[-1].strip()
        ids = _REFERENCE.findall(body)
        if len(ids) != 1 or len(body) > 750 or not body.isascii():
            raise ValueError("Expected one ASCII record with a single reference")
        doc = _REFERENCE.sub("ID", body)
        if re.search(r"[-+]\d|\d[.,]\d", doc):
            raise ValueError("Use unsigned whole units without separators")
        values = _QUANTITY.findall(doc)
        if not 2 <= len(values) <= 9 or any(len(v) > 9 for v in values):
            raise ValueError("Expected two to nine small unsigned integers")
        return cls(ids[0], tuple(map(int, values)), _QUANTITY.sub("0", doc) + "\nEnd of record.")

    def execute(self, op, slots):
        """Run a closed set of pure arithmetic operations. Invalid plans get no credit."""
        if op not in OPERATIONS or len(slots) != (2 if op == "repair" else 3):
            return None
        if any(type(i) is not int or not 0 <= i < len(self.numbers) for i in slots):
            return None
        if len(set(slots)) != len(slots):
            return None
        a, b, *rest = [self.numbers[i] for i in slots]
        count = a - b
        if op == "shipment":
            count = a - b * rest[0]
        elif op == "parts":
            count = max(0, count - rest[0])
        if count < 0:
            return None
        threshold = rest[0] if op == "inspection" else 0
        return dict(id=self.ref, units=count, yes_no="yes" if count > threshold else "no")


def _unique(pairs):
    fields = dict(pairs)
    if len(fields) != len(pairs):
        raise ValueError("Repeated field")
    return fields


def parse_answer(text):
    """Exact typed fields, ignoring JSON layout and one optional Markdown fence."""
    if type(text) is not str or len(text) > 8192:
        return None
    raw = text.strip()
    if raw.startswith("```") and raw.endswith("```"):
        raw = raw[3:-3].removeprefix("json").strip()
    try:
        obj = json.loads(raw, object_pairs_hook=_unique)
    except (ValueError, RecursionError):
        return None
    if (
        type(obj) is not dict
        or set(obj) != {"id", "units", "yes_no"}
        or type(obj["id"]) is not str
        or not _REFERENCE.fullmatch(obj["id"])
        or type(obj["units"]) is not int
        or obj["units"] < 0
        or obj["yes_no"] not in ("yes", "no")
    ):
        return None
    return obj


def training(folder, study, held):
    from .study import read_rows

    rows = read_rows(folder / "operations.jsonl", study.operations_sha256)
    if not 16 <= len(rows) <= 512:
        raise ValueError("Provide 16 to 512 annotated records")
    ids, refs, cases = set(), set(), set()
    data = []
    for row in rows:
        if set(row) != {"id", "input", "operation", "slots"} or type(row["slots"]) is not list:
            raise ValueError("Expected an operation and its integer positions")
        rec = Record.parse(row["input"])
        if rec.execute(row["operation"], row["slots"]) is None:
            raise ValueError("Invalid training operation")
        data.append((rec, row["operation"], row["slots"]))
    if {op for _, op, _ in data} != set(OPERATIONS):
        raise ValueError("Include examples of all four operations")
    for row in [*rows, *held]:
        rec = Record.parse(row["input"])
        key = (" ".join(rec.template.casefold().split()), rec.numbers)
        if row["id"] in ids or rec.ref in refs or key in cases:
            raise ValueError("Duplicate or overlapping records")
        ids.add(row["id"])
        refs.add(rec.ref)
        cases.add(key)
    return data


@dataclass(frozen=True)
class Reference:
    task: str
    answer: dict
    new_words: bool


def words(record):
    # Ignore the question, identifiers, punctuation, quantities and letter case.
    return set(re.findall(r"[a-z]+", record.template.lower()))


def references(rows, prompts, fit):
    vocabulary = {word for record, _, _ in fit for word in words(record)}
    lookup = {}
    for r in rows:
        if set(r) != {"id", "task", "expected"} or r["task"] not in OPERATIONS:
            raise ValueError("Expected a known task and answer")
        obj = parse_answer(r["expected"])
        if obj is None:
            raise ValueError("Expected an ID, an integer count and a yes/no decision")
        lookup[r["id"]] = (r["task"], obj)
    if set(lookup) != {r["id"] for r in prompts}:
        raise ValueError("Prompt/answer mismatch")
    ordered = []
    for prompt in prompts:
        task, answer = lookup[prompt["id"]]
        record = Record.parse(prompt["input"])
        if record.ref != answer["id"]:
            raise ValueError("Expected the input record ID")
        ordered.append(Reference(task, answer, not words(record).issubset(vocabulary)))
    return ordered


def breakdown(decisions, expected):
    counts, wording = {}, {}
    for pred, ref in zip(decisions, expected, strict=True):
        group = "new" if ref.new_words else "known"
        for groups, key in ((counts, ref.task), (wording, group)):
            row = groups.setdefault(key, dict(count=0, correct=0))
            row["count"] += 1
            row["correct"] += pred == ref.answer
    return dict(
        documents=counts,
        wording=wording,
        worst_task_accuracy=min(x["correct"] / x["count"] for x in counts.values()),
    )


def glossary_terms(data: bytes) -> list[str]:
    """Only approved field names. Never source terms from questions or expected outputs."""
    if not 1 <= len(data) <= 32768 or not re.fullmatch(rb"[A-Za-z \r\n\t_-]+", data):
        raise ValueError("Use a short list of ASCII field names")
    terms = sorted(set(re.findall("[a-z]+", data.decode("ascii").lower())))
    if not 1 <= len(terms) <= 2048 or any(len(w) > 20 for w in terms):
        raise ValueError("Use at most 2048 distinct words of up to 20 letters")
    words = [w for w in terms if len(w) > 1]
    if not words:
        raise ValueError("Add a word with at least two letters")
    return words


def glossary(folder, study):
    import hashlib

    path = folder / "glossary.txt"
    if (
        not study.glossary_sha256
        or path.is_symlink()
        or not path.is_file()
        or path.stat().st_size > 32768
    ):
        raise ValueError("Missing or oversized glossary")
    data = path.read_bytes()
    if hashlib.sha256(data).hexdigest() != study.glossary_sha256:
        raise ValueError("Glossary changed")
    return glossary_terms(data)


def supported_depth(kernel, depth):
    if kernel in ROLE_KERNELS:
        return depth == 10
    if kernel == "glossary":
        return depth in (1, 10)
    return (not kernel and depth != 10) or depth == 1
