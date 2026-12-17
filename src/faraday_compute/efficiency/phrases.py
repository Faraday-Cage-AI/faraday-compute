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
ROLE_FORMAT = "operation-roles-v1"
# Bound the two dense normal equations independently of input vocabulary.
MAX_TERMS = 1024
MAX_DICTIONARY = 24000
MAX_EXTRA_ROLES = 8192
_HEADING = re.compile("[a-z]+")
_BREAK = re.compile(r"[|;.\n\[\]]+")
_FIELD = re.compile("[a-z]+|0")


def groups(record, *, by_operation=False):
    text = record.template.removesuffix("\nEnd of record.").lower()
    title = _HEADING.findall(text.partition("\n")[0])
    body = []
    fields = []
    for clause in _BREAK.split(text):
        if "0" not in clause:
            body.extend(_HEADING.findall(clause))
            continue
        tokens = _FIELD.findall(clause)
        words = [w for w in tokens if w != "0"]
        body.extend(words)
        # With a single quantity in a short label the entire field can be
        # inside the two-word window. Reuse it only when both sides fit.
        if len(tokens) <= 3 and len(words) == len(tokens) - 1:
            fields.append((words, words, 1) if by_operation else (words, words))
            continue
        count = tokens.count("0") if by_operation else None
        for i, token in enumerate(tokens):
            if token == "0":
                near = [w for w in tokens[max(0, i - 2) : i + 3] if w != "0"]
                fields.append((words, near, count) if by_operation else (words, near))
    if len(fields) != len(record.numbers):
        raise ValueError("Expected one field per quantity")
    return (body, title), fields


def _normalize(x):
    import numpy as np

    return x / np.maximum(np.linalg.norm(x, axis=-1, keepdims=True), 1e-6)


def encode(engine, tok, words, backend):
    """Use the real marker state, including its absolute position and causal context."""
    forms = [form for w in words for form in (" " + w, w, " " + w.title())]
    tokens = tok(forms, add_special_tokens=False, return_attention_mask=False)["input_ids"]
    vectors, total, pad = _encode_tokens(engine, tok, tokens, backend)
    return vectors.reshape(len(words), 3, -1).mean(axis=1), total, pad


def _encode_tokens(engine, tok, tokens, backend):
    import numpy as np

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
    vectors = _normalize(np.vstack(states))
    if not np.isfinite(vectors).all():
        raise ValueError("Invalid phrase vectors")
    return vectors, total, width * len(tokens) - total


def _fit(groups, labels, index, vectors, scale, *, penalty=0.6):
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
    normal.flat[:: len(normal) + 1] += penalty
    coefficients = np.linalg.solve(normal, x.T @ labels).reshape(2, n, -1)
    coefficients[1] *= scale
    return np.hstack([vectors.T @ coeff for coeff in coefficients])


@dataclass
class Reader:
    center: object
    weights: object
    vocabulary: dict
    associations: dict | None = None


def _project(words, vectors, weights):
    import numpy as np

    scores = vectors @ weights
    if not np.isfinite(scores).all():
        raise ValueError("Invalid phrase scores")
    return dict(zip(words, scores.tolist(), strict=True))


def _roles(fields, tasks, counts, roles, targets, index, vectors, *, penalty=0.6):
    """Share evidence across tasks but preserve the meaning of each field.

    Average the two exchangeable operands in a product or sum. Project the
    blended heads just once so decoding only has to read one block per word.
    A multi-quantity phrase gets a learned, task-specific adjustment. No
    numeric values, reference answers or test vocabulary enter the fit.
    """
    import numpy as np

    tasks = np.asarray(tasks)
    counts = np.asarray(counts)
    symmetric = np.isin(tasks, [OPERATIONS.index("shipment"), OPERATIONS.index("parts")])
    targets[symmetric & np.isin(roles, [1, 2]), 1:] = 0.5
    shared = _fit(fields, targets, index, vectors, 0.65, penalty=penalty)
    heads = []
    associations = {}
    for k, operation in enumerate(OPERATIONS):
        selected = np.flatnonzero(tasks == k)
        if not len(selected):
            raise ValueError("Include examples of each operation")
        head = _fit(
            [fields[i] for i in selected], targets[selected], index, vectors, 0.65, penalty=penalty
        )
        heads.append((head + shared) * 0.5)
        associations[operation] = {
            str(n): targets[selected[counts[selected] == n]].mean(axis=0).tolist()
            for n in set(counts[selected])
            if n > 1
        }
    return np.hstack(heads), associations


def fit(engine, tok, examples, backend, *, by_operation=False):
    import numpy as np

    documents, fields = [], []
    ops, roles = [], []
    tasks, sizes = [], []
    counts = Counter()
    for record, operation, slots in examples:
        doc, spans = groups(record, by_operation=by_operation)
        counts.update(doc[0])
        documents.append(doc)
        ops.append(OPERATIONS.index(operation))
        if by_operation:
            tasks.extend([ops[-1]] * len(spans))
            sizes.extend(n for _, _, n in spans)
            fields.extend((words, near) for words, near, _ in spans)
        else:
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
    associations = None
    training_weights = None
    if by_operation:
        args = fields, tasks, sizes, roles, targets, index, vectors
        slots, associations = _roles(*args)
        if getattr(engine.head, "kernel", None) == "expanded_roles":
            # Preserve detail on annotated words. Stronger shrinkage for
            # extrapolation limits how much an isolated word can move a score.
            # Fold both fits into a single table before serving.
            broad, _ = _roles(*args, penalty=25.0)
            training_weights = np.hstack([doc, (slots + broad) * 0.5])
            slots = broad
    else:
        slots = _fit(fields, targets, index, vectors, 0.65)
    weights = np.hstack([doc, slots])
    if training_weights is None:
        training_weights = weights
    return Reader(center, weights, _project(terms, vectors, training_weights), associations)


def _pool(pair, vocabulary, offset, size):
    # Three operand scores or four operation scores. Keep accumulation in
    # token order so ties still resolve exactly as for the trained reader.
    a = b = c = d = 0.0
    for j, words in enumerate(pair):
        if words:
            coeff = 1.0 / math.sqrt(len(words))
            start = offset + j * size
            for term in words:
                if (row := vocabulary.get(term)) is not None:
                    a += row[start] * coeff
                    b += row[start + 1] * coeff
                    c += row[start + 2] * coeff
                    if size == 4:
                        d += row[start + 3] * coeff
    return [a, b, c, d] if size == 4 else [a, b, c]


def scores(grouped, vocabulary, associations=None):
    document, fields = grouped
    ops = _pool(document, vocabulary, 0, 4)
    if associations is None:
        return ops, [_pool(pair, vocabulary, 8, 3) for pair in fields]
    task = ops.index(max(ops))
    adjustments = associations[OPERATIONS[task]]
    ranks = []
    for words, near, count in fields:
        row = _pool((words, near), vocabulary, 8 + 6 * task, 3)
        if count > 1 and (prior := adjustments.get(str(count))) and any(row):
            row = [x + y for x, y in zip(row, prior, strict=True)]
        ranks.append(row)
    return ops, ranks


@dataclass
class PassMemo:
    """Only for one call to measure(). The CPU export never sees it."""

    words: dict = field(default_factory=dict)
    encoded: int = 0
    reused: int = 0


def batch(engine, tok, records, reader, backend, *, memo: PassMemo):
    """Use the same trained projection for every word in the batch."""
    grouped = [groups(record, by_operation=reader.associations is not None) for record in records]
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
    return [scores(group, weights, reader.associations) for group in grouped], count, pad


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


def _extra_roles(tok, known):
    """Whole lowercase words in stable token order. No held-out text or answers."""
    vocab = tok.get_vocab()
    extra = {}
    for token in sorted(vocab, key=vocab.get):
        if not token.startswith(("Ġ", "▁")):
            continue
        word = token[1:]
        if word not in known and re.fullmatch("[a-z]{2,20}", word):
            extra.setdefault(word, vocab[token])
            if len(extra) == MAX_EXTRA_ROLES:
                break
    if not extra:
        raise ValueError("The tokenizer needs whole words for expanded field roles")
    return extra


def compile_dictionary(engine, tok, reader, backend, *, terms=None):
    """Pack contributions in little-endian half precision for CPU-only serving."""
    import numpy as np

    words = (
        _terms(tok, reader.vocabulary)
        if terms is None
        else sorted(set(terms) - reader.vocabulary.keys())
    )
    expanded = getattr(getattr(engine, "head", None), "kernel", None) == "expanded_roles"
    if not words and not expanded:
        raise ValueError("The glossary adds no new words")
    block = bytearray()

    def append(x):
        result = (_normalize(x - reader.center) @ reader.weights).astype("<f2")
        if not np.isfinite(result).all():
            raise ValueError("Expected finite word contributions")
        block.extend(result.tobytes())

    for i in range(0, len(words), 512):
        x, _, _ = encode(engine, tok, words[i : i + 512], backend)
        append(x)
    if expanded:
        if terms is None or reader.associations is None:
            raise ValueError("Expanded roles require a glossary and role weights")
        extra = _extra_roles(tok, reader.vocabulary.keys() | set(words))
        # These terms are already one token. Project that spelling once.
        ids = [[token] for token in extra.values()]
        for i in range(0, len(ids), 1024):
            x, _, _ = _encode_tokens(engine, tok, ids[i : i + 1024], backend)
            append(x)
        words.extend(extra)
    packed = {"terms": " ".join(words), "scores": base64.b64encode(block).decode("ascii")}
    if expanded:
        packed["extra_roles"] = len(extra)
    if terms is not None:
        packed["glossary"] = True
    return packed


def expand(bank, *, by_operation=False):
    """Decode the fixed table without NumPy or a tokenizer on the serving path."""
    words = bank["terms"].split(" ")
    if not 1 <= len(words) <= MAX_DICTIONARY or len(words) != len(set(words)):
        raise ValueError("Invalid dictionary size")
    raw = base64.b64decode(bank["scores"], validate=True)
    layout = struct.Struct("<32e" if by_operation else "<14e")
    if len(raw) != layout.size * len(words):
        raise ValueError("Invalid scores")
    scores = dict(zip(words, layout.iter_unpack(raw), strict=True))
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
