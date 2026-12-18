"""Serve a standalone span selector or a vocabulary compiled from a phrase reader."""

import hashlib
import json
import math
import random
import re
from collections import OrderedDict
from pathlib import Path
from threading import Lock
from time import perf_counter
from typing import Annotated, Literal
from uuid import UUID

from pydantic import Field, StrictInt

from ..compute_policy import require_local_compute
from ..learning_models import Digest
from ..models import StrictModel
from . import phrases, records
from .records import OPERATIONS, Record

_MAX_READER_BYTES = 2 * 1024 * 1024
_FIELD_FORMAT = "field-context-v1"
_WORDS = re.compile("[a-z]+")
_SEPARATORS = re.compile(r"[|;.\n\[\]]+")
_TOKEN = re.compile(r"[a-z]+|0|[@+]")
_SINGLE = tuple((j, str(j)) for j in range(-4, 5) if j)
_PAIR = tuple((j, f"{j}:") for j in range(-3, 3))


def features(r, *, field_context=False):
    """Use words for the operation and surrounding positions for operand roles."""
    text = r.template.lower()
    toks = _TOKEN.findall(text)
    words = ["^"] * 4 + toks + ["$"] * 4
    op = ["t" + w for w in toks if w != "0"]
    ctx = []
    for i, w in enumerate(words):
        if w != "0":
            continue
        parts = [prefix + words[i + j] for j, prefix in _SINGLE]
        parts += [prefix + words[i + j] + " " + words[i + j + 1] for j, prefix in _PAIR]
        parts.append("l:" + words[i - 1])
        parts.append("r:" + words[i + 1])
        ctx.append(parts)
    if field_context:
        # A value can precede or follow its label. Include words from its own
        # field and keep the record heading separate from neighboring fields.
        op += ["head:" + word for word in _WORDS.findall(text.partition("\n")[0])]
        # Record.parse replaces every quantity with one zero. Compute each
        # clause once even when several quantities share the same label.
        slot = 0
        for clause in _SEPARATORS.split(text):
            if "0" in clause:
                labels = ["field:" + word for word in _WORDS.findall(clause)]
                for _ in range(clause.count("0")):
                    ctx[slot].extend(labels)
                    slot += 1
    return [op, *ctx]


def scores(rows, w):
    a = b = c = d = 0
    for token in rows[0]:
        if v := w.get(token):
            a += v[0]
            b += v[1]
            c += v[2]
            d += v[3]
    total = (a, b, c, d)
    op = total.index(max(total))
    scores = []
    for row in rows[1:]:
        a = b = c = 0
        for token in row:
            if v := w.get(token):
                a += v[0]
                b += v[1]
                c += v[2]
        scores.append((a, b, c))
    return op, scores


def fit(training, epochs=12, *, field_context=True):
    """Averaged perceptron. Weight updates by remaining steps to sum all iterates."""
    require_local_compute()
    w = {}
    total = {}
    rng = random.Random(785169)
    rows = [
        (features(r, field_context=field_context), OPERATIONS.index(op), slots)
        for r, op, slots in training
    ]
    steps = epochs * len(rows)

    def adjust(f, j, y):
        for key in f:
            if key not in w:
                w[key] = [0] * 4
                total[key] = [0] * 4
            w[key][j] += y
            total[key][j] += steps * y

    for _ in range(epochs):
        rng.shuffle(rows)
        for terms, k, target in rows:
            op, rank = scores(terms, w)
            if k != op:
                adjust(terms[0], op, -1)
                adjust(terms[0], k, 1)
            for j, hit in enumerate(target):
                winner = max(range(len(rank)), key=lambda n: rank[n][j])
                if hit != winner:
                    adjust(terms[winner + 1], j, -1)
                    adjust(terms[hit + 1], j, 1)
            steps -= 1
    if field_context:
        total["format"] = _FIELD_FORMAT
    return total


def predict(prompt, w):
    r = Record.parse(prompt)
    if w.get("format") == phrases.ROLE_FORMAT:
        fields = phrases.groups(r, by_operation=True)
        return decode_phrases(r, phrases.scores(fields, w["vocabulary"], w["associations"]))
    if w.get("format") == phrases.FORMAT:
        return decode_phrases(r, phrases.scores(phrases.groups(r), w["vocabulary"]))
    # Saved span-only readers keep their original predictions and cost.
    context = w.get("format") == _FIELD_FORMAT
    return execute(r, *scores(features(r, field_context=context), w))


def decode_phrases(r, pair):
    ops, rank = pair
    if not any(ops) or not any(map(any, rank)):
        return None
    return execute(r, ops.index(max(ops)), rank)


def execute(r, op, rank):
    # Each role only needs its first three candidates, since at most two can be occupied.
    size = 2 if op == 0 else 3
    if len(rank) < size:
        return None
    top = [
        sorted(range(len(rank)), key=lambda n: rank[n][j], reverse=True)[:size] for j in range(size)
    ]
    best = None
    winner = None
    # Once the earlier roles are fixed, the first free candidate for the
    # last role wins. Stable sorting and strict comparison preserve ties.
    for a in top[0]:
        for b in top[1]:
            if a == b:
                continue
            if size == 2:
                v = rank[a][0] + rank[b][1]
                if best is None or v > best:
                    best, winner = v, (a, b)
                break
            for c in top[2]:
                if c != a and c != b:
                    v = sum((rank[a][0], rank[b][1], rank[c][2]))
                    if best is None or v > best:
                        best, winner = v, (a, b, c)
                    break
    return r.execute(OPERATIONS[op], winner) if winner else None


class Key(StrictModel):
    run_id: UUID
    sha256: Digest
    evidence_kind: Literal["synthetic"]


class Trial(Key):
    prompts: list[Annotated[str, Field(min_length=1, max_length=8192)]] = Field(
        min_length=1, max_length=32
    )


class Answer(StrictModel):
    id: str = Field(pattern=r"^[A-Z]{2,5}-[0-9]{5,6}$")
    units: Annotated[StrictInt, Field(ge=0, le=999999999)]
    yes_no: Literal["yes", "no"]


class Prediction(Key):
    execution: Literal["operator_cpu"]
    provider_requests: Literal[0]
    predictions: list[Answer | None] = Field(min_length=1, max_length=32)


def control(job, examples, prompts, *, vocabulary=None, dictionary=None, associations=None):
    start = perf_counter()
    weights = (
        fit(examples) if vocabulary is None else dict(format=phrases.FORMAT, vocabulary=vocabulary)
    )
    if associations is not None:
        weights.update(format=phrases.ROLE_FORMAT, associations=associations)
    if dictionary is not None:
        weights["dictionary"] = dictionary
    data = json.dumps(weights, sort_keys=True, separators=(",", ":")).encode()
    if len(data) > _MAX_READER_BYTES:
        raise ValueError("CPU model exceeds size limit")
    weights = _weights(data)
    (job / "reader.json").write_bytes(data)
    fit_s = perf_counter() - start
    start = perf_counter()
    predictions = [predict(p, weights) for p in prompts]
    return dict(
        sha256=hashlib.sha256(data).hexdigest(),
        fit_s=fit_s,
        seconds=perf_counter() - start,
        predictions=predictions,
    )


def _matches(weights, kernel):
    if kernel in records.ROLE_KERNELS or weights.get("format") == phrases.ROLE_FORMAT:
        bank = weights.get("dictionary", {})
        return (
            kernel in records.ROLE_KERNELS
            and weights.get("format") == phrases.ROLE_FORMAT
            and bank.get("glossary") is True
            and ("extra_roles" in bank) == (kernel == "expanded_roles")
        )
    compiled = weights.get("format") == phrases.FORMAT
    if compiled != (kernel in ("phrases", "dictionary", "glossary")):
        return False
    if "dictionary" not in weights:
        return kernel not in ("dictionary", "glossary")
    bank = weights["dictionary"]
    return (
        kernel in ("dictionary", "glossary")
        and isinstance(bank, dict)
        and bank.get("glossary", False) is (kernel == "glossary")
    )


def report(job, raw, expected, *, kernel=None):
    data = (job / "reader.json").read_bytes()
    predictions = raw["predictions"]
    if (
        len(predictions) != len(expected)
        or any(not math.isfinite(raw[k]) or raw[k] <= 0 for k in ("fit_s", "seconds"))
        or hashlib.sha256(data).hexdigest() != raw["sha256"]
        or not _matches(_weights(data), kernel)
    ):
        raise ValueError("Incomplete CPU document pass")
    valid = [Answer.model_validate(x).model_dump() if x is not None else None for x in predictions]
    return dict(
        count=len(valid),
        correct=sum(x == y.answer for x, y in zip(valid, expected, strict=True)),
        sha256=raw["sha256"],
        seconds=raw["seconds"],
        fit_s=raw["fit_s"],
        **records.breakdown(valid, expected),
    )


def _validate_roles(weights):
    def vector(row, size):
        return (
            isinstance(row, list)
            and len(row) == size
            and all(type(x) in (int, float) and math.isfinite(x) for x in row)
        )

    groups = weights.get("associations")
    vocabulary = weights.get("vocabulary")
    if (
        not isinstance(vocabulary, dict)
        or not vocabulary
        or not all(vector(row, 32) for row in vocabulary.values())
        or not isinstance(groups, dict)
        or groups.keys() != set(OPERATIONS)
        or any(
            not isinstance(priors, dict)
            or any(
                key not in {"2", "3", "4", "5", "6", "7", "8", "9"} or not vector(row, 3)
                for key, row in priors.items()
            )
            for priors in groups.values()
        )
    ):
        raise ValueError("Invalid field role weights")


def _decode(data):
    weights = json.loads(data)
    by_operation = weights.get("format") == phrases.ROLE_FORMAT
    if by_operation:
        _validate_roles(weights)
    if "dictionary" in weights:
        bank = weights["dictionary"]
        other = phrases.expand(bank, by_operation=by_operation)
        if "extra_roles" in bank and (
            not by_operation
            or bank.get("glossary") is not True
            or type(bank["extra_roles"]) is not int
            or not 1 <= bank["extra_roles"] <= min(len(other), phrases.MAX_EXTRA_ROLES)
        ):
            raise ValueError("Invalid expanded role vocabulary")
        if other.keys() & weights["vocabulary"].keys():
            raise ValueError("Dictionary shadows a training word")
        weights["vocabulary"].update(other)
    return weights


class _ReaderCache:
    """Share only identical validated model bytes. Never cache requests or responses."""

    def __init__(self):
        self.entries: OrderedDict[bytes, dict] = OrderedDict()
        self.lock = Lock()

    def __call__(self, data: bytes) -> dict:
        if len(data) > _MAX_READER_BYTES:
            raise ValueError("CPU model exceeds size limit")
        with self.lock:
            if data in self.entries:
                self.entries.move_to_end(data)
                return self.entries[data]
        # Avoid blocking other readers while decoding a new dictionary.
        value = _decode(data)
        with self.lock:
            self.entries[data] = value
            self.entries.move_to_end(data)
            # Retain up to eight compact readers within the old serialized limit
            # of two full-size artifacts. Decoded Python objects also use memory.
            while len(self.entries) > 8 or sum(map(len, self.entries)) > 2 * _MAX_READER_BYTES:
                self.entries.popitem(last=False)
        return value


_weights = _ReaderCache()


def serve(folder: Path | None, tenant: str, trial: Trial):
    from .study import load_study

    if folder is None:
        raise ValueError("Missing study")
    study, pin = load_study(folder, tenant)
    job = folder / "runs" / str(trial.run_id)
    status = json.loads((job / "summary.json").read_bytes())
    if (
        not study.operations_sha256
        or status["study"] != pin
        or status["source"] != "local"
        or status["id"] != str(trial.run_id)
        or status["state"] != "completed"
        or status["reader"]["sha256"] != trial.sha256
    ):
        raise ValueError("Choose a completed document study")
    path = job / "reader.json"
    if path.is_symlink() or not path.is_file() or path.stat().st_size > _MAX_READER_BYTES:
        raise ValueError("Invalid CPU weights")
    data = path.read_bytes()
    if hashlib.sha256(data).hexdigest() != trial.sha256:
        raise ValueError("CPU weights changed")
    weights = _weights(data)
    if not _matches(weights, status.get("field_kernel")):
        raise ValueError("Unexpected CPU reader format")
    return Prediction(
        run_id=trial.run_id,
        sha256=trial.sha256,
        evidence_kind="synthetic",
        execution="operator_cpu",
        provider_requests=0,
        predictions=[predict(p, weights) for p in trial.prompts],
    )
