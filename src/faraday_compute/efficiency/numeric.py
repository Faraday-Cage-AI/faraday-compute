"""Optional numeric calibration of the first two label scores in a synthetic study.

Learn a small integer projection on the named quantities, then a conditional
rank-one update to the unembedding. There is no external decision rule,
vocabulary mask, alternate endpoint or change to the rendered input.
"""

import itertools
import json
import re
from dataclasses import dataclass

from .measure import measure


def _fields(prompt):
    if not prompt.strip():
        raise ValueError("Missing fields")
    line = prompt.strip().splitlines()[-1].strip()

    def distinct(items):
        fields = {}
        for k, v in items:
            if k in fields or not k or v == "":
                raise ValueError("Expected distinct fields")
            fields[k] = v
        return fields

    if line.startswith("{"):
        try:
            data = json.loads(line, object_pairs_hook=distinct)
        except RecursionError as exc:
            raise ValueError("Expected a flat object") from exc
        if not isinstance(data, dict) or any(type(v) not in (int, str) for v in data.values()):
            raise ValueError("Expected a flat object")
        return data
    return distinct(part.strip().split(maxsplit=1) for part in line.split("|"))


def features(prompt, columns):
    data = _fields(prompt)
    values = []
    for name in columns:
        v = data.get(name)
        if not re.fullmatch(r"-?(?:0|[1-9][0-9]{0,9})", str(v)):
            raise ValueError("Expected a named integer quantity")
        values.append(int(v))
    return values


def record_key(prompt):
    return tuple(sorted((k, "0" if v == "-0" else str(v)) for k, v in _fields(prompt).items()))


def category_value(prompt, name):
    value = _fields(prompt).get(name)
    if not isinstance(value, str) or not 1 <= len(value) <= 64 or value.strip() != value:
        raise ValueError("Expected a short category value")
    return value


def categories(training, other, name):
    """Build the vocabulary exclusively from fit rows. Reject unknowns before GPU work."""
    from collections import Counter

    counts = Counter(category_value(row["input"], name) for row in training)
    if not 2 <= len(counts) <= 12 or min(counts.values()) < 8:
        raise ValueError("Need 2–12 categories with at least eight training rows each")
    if any(category_value(row["input"], name) not in counts for row in other):
        raise ValueError("Unknown calibration category")
    return tuple(sorted(counts))


def partition(x, y):
    """Choose the split of lowest weighted Gini impurity on training data only."""
    import numpy as np

    best = None
    for weights in itertools.product((-1, 0, 1), repeat=x.shape[1]):
        if next((w for w in weights if w), 0) != 1:
            continue
        projection = x @ weights
        for threshold in range(-2, 3):
            right = projection >= threshold
            if right.sum() < 4 or (~right).sum() < 4:
                continue
            impurity = 0.0
            for branch in (right, ~right):
                ones = np.sum(y[branch])
                impurity += ones * (branch.sum() - ones) / branch.sum()
            score = (impurity, sum(map(abs, weights)), abs(threshold), weights, threshold)
            if best is None or score < best:
                best = score
    if best is None:
        raise ValueError("Need distinct numeric examples on both sides of a split")
    return best[-2], best[-1]


def _cutoff(values, labels):
    """Best integer boundary with four records on each side. Never split a tie."""
    pairs = sorted(zip(values.tolist(), labels.tolist(), strict=True))
    n = len(pairs)
    total = sum(labels.tolist())
    left = 0
    best = None
    for i, (value, label) in enumerate(pairs[:-1], start=1):
        left += label
        higher = pairs[i][0]
        if i < 4 or n - i < 4 or value == higher:
            continue
        right = total - left
        loss = left * (i - left) / i + right * (n - i - right) / (n - i)
        # Match the prior split at zero if supported. Otherwise choose the
        # midpoint of the unobserved interval with exact integer arithmetic.
        limit = 0 if value < 0 <= higher else (value + higher + 1) // 2
        candidate = (loss, abs(limit), limit)
        if best is None or candidate < best:
            best = candidate
    return best


def learned_partition(x, y, codes=None):
    """One shared signed projection with a training-only cutoff per category."""
    groups = [slice(None)] if codes is None else [codes == i for i in range(codes.max() + 1)]
    best = None
    for weights in itertools.product((-1, 0, 1), repeat=x.shape[1]):
        if next((w for w in weights if w), 0) != 1:
            continue
        projection = x @ weights
        cuts = [_cutoff(projection[g], y[g]) for g in groups]
        if None in cuts:
            continue
        score = (
            sum(c[0] for c in cuts),
            sum(c[1] for c in cuts),
            sum(map(abs, weights)),
            weights,
            tuple(c[2] for c in cuts),
        )
        if best is None or score < best:
            best = score
    if best is None:
        raise ValueError("Need four training rows on both sides of each cutoff")
    return best[-2], best[-1]


def solve(hidden, gap, y, group, codes=None):
    """Ridge regression with a separate intercept per observed category and branch."""
    import numpy as np

    vectors, offsets = [], []
    for side in (False, True):
        take = group == side
        h = hidden[take].astype(np.float64)
        target = (2.0 * y[take] - 1) * 16.0 - gap[take]
        if codes is None:
            centers = h.mean(0)
            means = target.mean()
            z, residual = h - centers, target - means
        else:
            # Remove the group means before fitting the shared slope. A sparse
            # intersection must never silently borrow another category's answer.
            tags = codes[take]
            centers = np.stack([h[tags == c].mean(0) for c in range(codes.max() + 1)])
            means = np.array([target[tags == c].mean() for c in range(codes.max() + 1)])
            z, residual = h - centers[tags], target - means[tags]
        gram = z @ z.T
        penalty = (0.005 if codes is None else 0.01) * max(1e-6, np.trace(gram) / len(z))
        dual = np.linalg.solve(gram + np.eye(len(z)) * penalty, residual)
        vector = z.T @ dual
        vectors.append(vector)
        offsets.append(means - centers @ vector)
    return np.array(vectors, dtype=np.float32), np.array(offsets, dtype=np.float32)


def _cpu(tensor):
    import numpy as np

    if hasattr(tensor, "detach"):
        return tensor.detach().float().cpu().numpy()
    return np.asarray(tensor, dtype=np.float32)


@dataclass
class Calibration:
    fields: tuple
    tokens: tuple
    weights: tuple
    threshold: int
    vectors: object
    offsets: object
    category: str | None = None
    symbols: tuple = ()
    cutoffs: tuple = ()

    def branch(self, prompt):
        code = self.symbols.index(category_value(prompt, self.category)) if self.category else None
        threshold = self.cutoffs[code] if self.cutoffs else self.threshold
        values = features(prompt, self.fields)
        group = int(sum(a * b for a, b in zip(self.weights, values, strict=True)) >= threshold)
        return group, code

    def parameters(self, prompt):
        group, code = self.branch(prompt)
        offset = self.offsets[group] if code is None else self.offsets[group, code]
        return self.tokens, self.vectors[group], offset

    def bind(self, prompts):
        return _correction([self.parameters(p) for p in prompts])


@dataclass
class MixedCalibration:
    fits: dict[str, Calibration]
    tasks: tuple[str, ...]

    def bind(self, prompts):
        return _correction(
            [self.fits[t].parameters(p) for t, p in zip(self.tasks, prompts, strict=True)]
        )


def _correction(parameters):
    """Only touch two logits per row. Keep the original prompt indices through sorting."""
    import numpy as np

    def adjust(hidden, scores, indices):
        pairs, vectors, offsets = zip(*(parameters[i] for i in indices), strict=True)
        if hasattr(hidden, "detach"):
            import torch

            def array(x):
                return torch.as_tensor(x, device=hidden.device)

            h = hidden.float()
        else:
            import mlx.core as mx

            array = mx.array
            h = hidden.astype(mx.float32)

        delta = (
            (h * array(np.stack(vectors))).sum(-1) + array(np.array(offsets, dtype=np.float32))
        ) / 2
        rows = array(list(range(len(indices))))
        tokens = array(list(pairs))
        left, right = tokens[:, 0], tokens[:, 1]
        lower = scores[rows, left] - delta
        higher = scores[rows, right] + delta
        if hasattr(hidden, "detach"):
            lower, higher = lower.to(scores.dtype), higher.to(scores.dtype)
        scores[rows, left] = lower
        scores[rows, right] = higher
        return scores

    return adjust


def label_ids(tok, spec):
    tokens = [tok.encode(s, add_special_tokens=False) for s in spec.labels]
    if any(len(x) != 1 for x in tokens) or tokens[0] == tokens[1]:
        raise ValueError("Need two distinct single-token labels")
    if spec.single_token and tok.batch_decode(tokens, skip_special_tokens=True) != spec.labels:
        raise ValueError("Expected exact single-token labels")
    ids = tuple(t[0] for t in tokens)
    if any(i in tok.all_special_ids for i in ids):
        raise ValueError("Special labels are not permitted")
    return ids


def train(engine, tok, spec, rows):
    import numpy as np

    ids = label_ids(tok, spec)
    if head := getattr(engine, "head", None):
        ids = tuple(head.ids.index(i) for i in ids)
    prompts = [r["input"] for r in rows]
    x = np.array([features(p, spec.fields) for p in prompts], dtype=np.int64)
    y = np.array([spec.labels.index(r["expected"]) for r in rows])
    symbols, codes, cutoffs = (), None, ()
    if spec.category:
        symbols = categories(rows, [], spec.category)
        codes = np.array([symbols.index(category_value(p, spec.category)) for p in prompts])
    if spec.learn_cutoffs:
        weights, limits = learned_partition(x, y, codes)
        threshold = limits[0]
        cutoffs = limits if codes is not None else ()
    else:
        weights, threshold = partition(x, y)
    group = x @ weights >= (np.array(cutoffs)[codes] if cutoffs else threshold)
    if codes is not None:
        for side in (False, True):
            if np.bincount(codes[group == side], minlength=len(symbols)).min() < 4:
                raise ValueError("Each category needs four training rows on both sides")
    states = [None] * len(prompts)
    gaps = np.empty(len(prompts), dtype=np.float64)

    def observe(hidden, scores, indices):
        cols = _cpu(scores[:, list(ids)])
        for i, h, pair in zip(indices, _cpu(hidden), cols, strict=True):
            states[i] = h
            gaps[i] = pair[1] - pair[0]
        return scores

    measure(engine, tok, prompts, 32, "adaptive", 1, prefill=observe)
    vectors, offsets = solve(np.stack(states), gaps, y, group, codes)
    if not np.isfinite(vectors).all() or not np.isfinite(offsets).all():
        raise ValueError("Non-finite calibration")
    return Calibration(
        spec.fields, ids, weights, threshold, vectors, offsets, spec.category, symbols, cutoffs
    )
