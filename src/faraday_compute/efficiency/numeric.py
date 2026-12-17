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


def solve(hidden, gap, y, group):
    """Dual ridge regression, two intercepts. Base difference plus update targets +/-16."""
    import numpy as np

    vectors, offsets = [], []
    for side in (False, True):
        take = group == side
        h = hidden[take].astype(np.float64)
        center = h.mean(0)
        z = h - center
        target = (2.0 * y[take] - 1) * 16.0 - gap[take]
        gram = z @ z.T
        penalty = 0.005 * max(1e-6, np.trace(gram) / len(z))
        dual = np.linalg.solve(gram + np.eye(len(z)) * penalty, target - target.mean())
        vector = z.T @ dual
        vectors.append(vector)
        offsets.append(target.mean() - vector @ center)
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

    def bind(self, prompts):
        groups = [
            int(
                sum(a * b for a, b in zip(self.weights, features(p, self.fields), strict=True))
                >= self.threshold
            )
            for p in prompts
        ]

        def adjust(hidden, scores, indices):
            # Only the first generated position is modified. Use the complete
            # vocabulary as usual, including the model's own stop tokens.
            choose = [groups[i] for i in indices]
            if hasattr(hidden, "detach"):
                import torch

                def array(x):
                    return torch.as_tensor(x, device=hidden.device)

                h = hidden.float()
            else:
                import mlx.core as mx

                array = mx.array
                h = hidden.astype(mx.float32)
            delta = ((h * array(self.vectors[choose])).sum(-1) + array(self.offsets[choose])) / 2
            left, right = self.tokens
            scores[:, left] = scores[:, left] - delta
            scores[:, right] = scores[:, right] + delta
            return scores

        return adjust


def train(engine, tok, spec, rows):
    import numpy as np

    tokens = [tok.encode(s, add_special_tokens=False) for s in spec.labels]
    if any(len(x) != 1 for x in tokens) or tokens[0] == tokens[1]:
        raise ValueError("Need two distinct single-token labels")
    ids = tuple(t[0] for t in tokens)
    if any(i in tok.all_special_ids for i in ids):
        raise ValueError("Special labels are not permitted")
    prompts = [r["input"] for r in rows]
    x = np.array([features(p, spec.fields) for p in prompts], dtype=np.int64)
    y = np.array([spec.labels.index(r["expected"]) for r in rows])
    weights, threshold = partition(x, y)
    states = [None] * len(prompts)
    gaps = np.empty(len(prompts), dtype=np.float64)

    def observe(hidden, scores, indices):
        cols = _cpu(scores[:, list(ids)])
        for i, h, pair in zip(indices, _cpu(hidden), cols, strict=True):
            states[i] = h
            gaps[i] = pair[1] - pair[0]
        return scores

    measure(engine, tok, prompts, 32, "adaptive", 1, prefill=observe)
    vectors, offsets = solve(np.stack(states), gaps, y, x @ weights >= threshold)
    if not np.isfinite(vectors).all() or not np.isfinite(offsets).all():
        raise ValueError("Non-finite calibration")
    return Calibration(spec.fields, ids, weights, threshold, vectors, offsets)
