"""Fit operation and quantity selectors over phrases in synthetic records.

Encode each word before a fixed number marker with the merged first attention
layer. Pool across a record, its heading, each field and the words nearest the
quantity. The GPU can encode new words. The portable CPU reader stores only
the contributions of training words and never needs the source checkpoint.
"""

import base64
import math
import re
import struct
from collections import Counter
from dataclasses import dataclass, field

from . import field_kernel
from .records import OPERATIONS

FORMAT = "word-pooling-v1"
# Bound the two dense normal equations independently of input vocabulary.
MAX_TERMS = 1024
MAX_DICTIONARY = 24000


def groups(record):
    text = record.template.removesuffix("\nEnd of record.").lower()
    title = re.findall("[a-z]+", text.partition("\n")[0])
    body = []
    fields = []
    for clause in re.split(r"[|;.\n\[\]]+", text):
        tokens = re.findall("[a-z]+|0", clause)
        words = [w for w in tokens if w != "0"]
        body.extend(words)
        for i, token in enumerate(tokens):
            if token == "0":
                near = [w for w in tokens[max(0, i - 2) : i + 3] if w != "0"]
                fields.append((words, near))
    if len(fields) != len(record.numbers):
        raise ValueError("Expected one field per quantity")
    return (body, title), fields


def _normalize(x):
    import numpy as np

    return x / np.maximum(np.linalg.norm(x, axis=-1, keepdims=True), 1e-6)


def encode(engine, tok, words, backend):
    """Use the real marker state, including its absolute position and causal context."""
    import numpy as np

    forms = [form for w in words for form in (" " + w, w, " " + w.title())]
    tokens = tok(forms, add_special_tokens=False, return_attention_mask=False)["input_ids"]
    marker = tok(" 0", add_special_tokens=False)["input_ids"][-1]
    total = sum(len(row) + 1 for row in tokens)
    width = max(map(len, tokens)) + 1
    if width > 512:
        raise ValueError("Word exceeds context")
    # As for the original reader, materialize at most 8192 positions at a time.
    deep = getattr(getattr(engine, "head", None), "depth", 1) > 1
    batch = (2048 if deep else 8192) // width
    states = []
    for pos in range(0, len(tokens), batch):
        block = tokens[pos : pos + batch]
        cols = [len(x) for x in block]
        rows = list(range(len(cols)))
        padded = [x + [marker] + [0] * (width - 1 - len(x)) for x in block]
        if backend == "metal":
            import mlx.core as mx

            if deep:
                hidden = engine.model.model(mx.array(padded))
                y = hidden[mx.array(rows), mx.array(cols)]
            else:
                y = field_kernel.metal(engine.model, padded, rows, cols, attention_only=True)
            states.append(np.asarray(y.astype(mx.float32)))
        elif backend == "cuda":
            import torch

            with torch.inference_mode():
                if deep:
                    hidden = engine.model.model(
                        input_ids=torch.tensor(padded, device=engine.model.device), use_cache=False
                    ).last_hidden_state
                    y = hidden[rows, cols]
                else:
                    y = field_kernel.cuda(engine.model, padded, rows, cols, attention_only=True)
                states.append(y.float().cpu().numpy())
        else:
            raise ValueError("Unknown backend")
    vectors = _normalize(np.vstack(states)).reshape(len(words), 3, -1).mean(axis=1)
    if not np.isfinite(vectors).all():
        raise ValueError("Invalid phrase vectors")
    return vectors, total, width * len(tokens) - total


def _fit(groups, labels, index, vectors, scale):
    """Solve ridge regression in word space, then project to the two embedding blocks."""
    import numpy as np

    n = len(index)
    x = np.zeros((len(groups), 2, n), dtype=np.float32)
    for i, pair in enumerate(groups):
        for j, words in enumerate(pair):
            if words:
                coeff = (scale if j else 1) / math.sqrt(len(words))
                for word in words:
                    if word in index:
                        x[i, j, index[word]] += coeff
    x = x.reshape(len(groups), 2 * n)
    kernel = vectors @ vectors.T
    normal = ((x.T @ x).reshape(2 * n, 2, n) @ kernel).reshape(2 * n, 2 * n)
    normal.flat[:: len(normal) + 1] += 0.6
    coefficients = np.linalg.solve(normal, x.T @ labels).reshape(2, n, -1)
    coefficients[1] *= scale
    return np.hstack([vectors.T @ coeff for coeff in coefficients])


@dataclass
class Reader:
    center: object
    weights: object
    vocabulary: dict


def _project(words, vectors, weights):
    import numpy as np

    scores = vectors @ weights
    if not np.isfinite(scores).all():
        raise ValueError("Invalid phrase scores")
    return dict(zip(words, scores.tolist(), strict=True))


def fit(engine, tok, examples, backend):
    import numpy as np

    documents, fields = [], []
    ops, roles = [], []
    counts = Counter()
    for record, operation, slots in examples:
        doc, spans = groups(record)
        counts.update(doc[0])
        documents.append(doc)
        ops.append(OPERATIONS.index(operation))
        fields.extend(spans)
        roles.extend(slots.index(i) if i in slots else 3 for i in range(len(spans)))
    terms = sorted(word for word, _ in counts.most_common(MAX_TERMS))
    if not terms:
        raise ValueError("Include words in the training records")
    index = {word: i for i, word in enumerate(terms)}
    vectors, _, _ = encode(engine, tok, terms, backend)
    center = vectors.mean(axis=0)
    vectors = _normalize(vectors - center)
    labels = np.eye(4, dtype=np.float32)
    doc = _fit(documents, labels[ops], index, vectors, 0.4)
    # A quantity outside the annotated slots is evidence against each role.
    slot_targets = labels[roles]
    targets = slot_targets[:, :3] - 0.5 * slot_targets[:, 3:]
    slots = _fit(fields, targets, index, vectors, 0.65)
    weights = np.hstack([doc, slots])
    return Reader(center, weights, _project(terms, vectors, weights))


def _pool(pair, vocabulary, offset, size):
    result = [0.0] * size
    for j, words in enumerate(pair):
        if words:
            coeff = 1.0 / math.sqrt(len(words))
            start = offset + j * size
            for term in words:
                if (row := vocabulary.get(term)) is not None:
                    for k in range(size):
                        result[k] += row[start + k] * coeff
    return result


def scores(grouped, vocabulary):
    document, fields = grouped
    ops = _pool(document, vocabulary, 0, 4)
    return ops, [_pool(pair, vocabulary, 8, 3) for pair in fields]


@dataclass
class PassMemo:
    """Only for one call to measure(). The CPU export never sees it."""

    words: dict = field(default_factory=dict)
    encoded: int = 0
    reused: int = 0


def batch(engine, tok, records, reader, backend, *, memo: PassMemo):
    """Use the same trained projection for every word in the batch."""
    grouped = [groups(record) for record in records]
    missing = {word for doc, _ in grouped for word in doc[0]} - reader.vocabulary.keys()
    terms = sorted(missing - memo.words.keys())
    memo.encoded += len(terms)
    memo.reused += len(missing) - len(terms)
    weights = reader.vocabulary | memo.words
    count = pad = 0
    if terms:
        vectors, count, pad = encode(engine, tok, terms, backend)
        fresh = _project(terms, _normalize(vectors - reader.center), reader.weights)
        weights.update(fresh)
        # Only fixed contributions. Never cache a record, hidden state or prediction.
        for word in terms:
            if len(memo.words) >= MAX_TERMS:
                break
            memo.words[word] = fresh[word]
    return [scores(group, weights) for group in grouped], count, pad


def _terms(tok, training):
    """Select distinct English words in token-ID order without reading any test record."""
    identifiers = tok.get_vocab()
    bank = {}
    for text in sorted(identifiers, key=identifiers.get):
        word = text.removeprefix("Ġ").removeprefix("▁")
        if word.isascii() and word.isalpha() and 2 <= len(word) <= 20:
            word = word.lower()
            if word not in training:
                bank[word] = None
                if len(bank) == MAX_DICTIONARY:
                    break
    if not bank:
        raise ValueError("No English vocabulary")
    return list(bank)


def compile_dictionary(engine, tok, reader, backend, *, terms=None):
    """Pack contributions in little-endian half precision for CPU-only serving."""
    import numpy as np

    words = (
        _terms(tok, reader.vocabulary)
        if terms is None
        else sorted(set(terms) - reader.vocabulary.keys())
    )
    if not words:
        raise ValueError("The glossary adds no new words")
    block = bytearray()
    for i in range(0, len(words), 512):
        x, _, _ = encode(engine, tok, words[i : i + 512], backend)
        result = (_normalize(x - reader.center) @ reader.weights).astype("<f2")
        if not np.isfinite(result).all():
            raise ValueError("Expected finite word contributions")
        block.extend(result.tobytes())
    packed = {"terms": " ".join(words), "scores": base64.b64encode(block).decode("ascii")}
    if terms is not None:
        packed["glossary"] = True
    return packed


def expand(bank):
    """Decode the fixed table without NumPy or a tokenizer on the serving path."""
    words = bank["terms"].split(" ")
    if not 1 <= len(words) <= MAX_DICTIONARY or len(words) != len(set(words)):
        raise ValueError("Invalid dictionary size")
    raw = base64.b64decode(bank["scores"], validate=True)
    if len(raw) != 28 * len(words):
        raise ValueError("Invalid scores")
    scores = dict(zip(words, struct.iter_unpack("<14e", raw), strict=True))
    if not all(
        w.isascii()
        and w.isalpha()
        and w.islower()
        and 2 <= len(w) <= 20
        and all(map(math.isfinite, v))
        for w, v in scores.items()
    ):
        raise ValueError("Invalid dictionary entry")
    return scores
