"""Offline evaluation of the bounded structured head, with a CPU-only serving format.

The compiler has no cases, labels, or traffic. It evaluates even the symbols that
never occurred in training. This format cannot represent a generative model.
"""

import hashlib
import io
import math
import struct
import zipfile
from collections.abc import Mapping, Sequence
from pathlib import Path

from .codec import SYMBOLS, encode, predict

KEYS = SYMBOLS[:24]
BINS = SYMBOLS[:16]
FLAGS = {"A": "A", "R": "ABCD", "Q": "ABC", "B": "ABCD", "S": "ABC", "F": "AB"}
TRIPLE = struct.Struct("<fff")
HEADER = b"FC-symbols-v1\n"


def domain():
    """All 24*23*24 pointer candidates and 17*16*16 binary candidates."""
    for a in KEYS:
        for b in KEYS:
            if a != b:
                for c in KEYS:
                    yield "L" + a + b + c
    for tag, flags in FLAGS.items():
        for flag in flags:
            for a in BINS:
                for b in BINS:
                    yield tag + flag + a + b


def equivalents(key: str):
    """Alternate encodings of the same comparison, independent of its outcome."""
    if key[0] == "L":
        # Rename every anonymous identifier together, preserving the two pointers.
        indices = [KEYS.index(s) for s in key[1:]]
        for shift in range(len(KEYS)):
            yield "L" + "".join(KEYS[(n + shift) % len(KEYS)] for n in indices)
        return
    a, b = map(BINS.index, key[2:])
    # Offset both quantities equally. Only average shifts within the encoder's
    # unclipped midpoint range. Keep the original input even at saturation.
    for shift in range(-min(a, b), len(BINS) - max(a, b)):
        if not shift or 10 <= a + b + 2 * shift <= 19:
            yield key[:2] + BINS[a + shift] + BINS[b + shift]


def compile_scores(
    scores: Mapping[str, Sequence[float]], *, support: Mapping[str, int] | None = None
) -> bytes:
    """Produce either a direct copy of the float32 head, or a distinct ensemble."""
    if scores.keys() != set(domain()):
        raise ValueError("Expected the complete symbol domain")
    for values in scores.values():
        if len(values) != 3 or not all(
            type(n) in (float, int) and math.isfinite(n) and abs(n) <= 1e12 for n in values
        ):
            raise ValueError("Invalid model score")
    if support is not None and (
        not support
        or any(
            k not in scores or k[0] == "L" or type(v) is not int or not 1 <= v <= 10**10
            for k, v in support.items()
        )
    ):
        raise ValueError("Expected training counts for numeric features")
    buf = bytearray(HEADER)
    for key in domain():
        row = scores[key]
        if support is not None:
            # Unweighted shifts can move an SLA at the deadline into a bin
            # the model never saw. Use counts from training inputs only, with a
            # unit prior. Anonymous lookup identifiers get uniform weights.
            views = list(equivalents(key))
            weights = [1 + support.get(v, 0) for v in views]
            total = sum(weights)
            row = [
                math.fsum(scores[v][i] * w for v, w in zip(views, weights, strict=True)) / total
                for i in range(3)
            ]
        buf.extend(TRIPLE.pack(*row))
    return bytes(buf)


class Compiled:
    """A single read-only checkpoint. There is no cache or second inference path."""

    def __init__(self, blob: bytes, digest: str):
        if not blob.startswith(HEADER) or hashlib.sha256(blob).hexdigest() != digest:
            raise ValueError("Invalid checkpoint")
        if (len(blob) - len(HEADER)) % TRIPLE.size:
            raise ValueError("Truncated checkpoint")
        self._table = dict(zip(domain(), TRIPLE.iter_unpack(blob[len(HEADER) :]), strict=True))
        if any(not math.isfinite(n) for row in self._table.values() for n in row):
            raise ValueError("Invalid model score")

    def infer(self, task: str, prompt: str) -> str:
        if type(task) is not str or type(prompt) is not str or not 1 <= len(prompt) <= 4096:
            raise ValueError("Expected a bounded structured request")
        try:
            record = encode(task, prompt)
            return predict(task, record, [self._table[f] for f in record.features])
        except (IndexError, KeyError, TypeError, ValueError, RecursionError):
            raise ValueError("Unsupported structured request") from None


def package(blob: bytes) -> bytes:
    """Build a reproducible private Lambda ZIP. Never upload or provision anything."""
    digest = hashlib.sha256(blob).hexdigest()
    Compiled(blob, digest)
    files = {
        "runtime/__init__.py": b"",
        "runtime/codec.py": Path(__file__).with_name("codec.py").read_bytes(),
        "runtime/compiled.py": Path(__file__).read_bytes(),
        "runtime/checkpoint.bin": blob,
        "runtime/handler.py": f'''from pathlib import Path
from .compiled import Compiled

model = Compiled(Path(__file__).with_name("checkpoint.bin").read_bytes(), "{digest}")


def handle(event, context):
    if type(event) is not list or not 1 <= len(event) <= 32:
        raise ValueError("Invalid batch")
    if any(type(row) is not list or len(row) != 2 for row in event):
        raise ValueError("Invalid batch item")
    return [model.infer(task, prompt) for task, prompt in event]
'''.encode(),
    }
    stream = io.BytesIO()
    with zipfile.ZipFile(stream, "w") as archive:
        for name, content in files.items():
            entry = zipfile.ZipInfo(name)
            entry.external_attr = 0o100644 << 16
            archive.writestr(entry, content, compress_type=zipfile.ZIP_DEFLATED)
    return stream.getvalue()
