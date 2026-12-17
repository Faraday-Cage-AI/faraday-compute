"""Experimental second view of the six order-based heads, compiled offline."""

import math
from collections.abc import Mapping, Sequence

from .compiled import BINS, compile_scores, domain, equivalents


def spread(key: str) -> str:
    """Expand separation symmetrically without changing flags, ties or ordering."""
    if key.startswith("L"):
        return key
    a, b = map(BINS.index, key[2:])
    # Truncate toward zero on both sides. Floor division would move -1 but not 1.
    delta = math.trunc((a - b) / 4)
    left = min(len(BINS) - 1, max(0, a + delta))
    right = min(len(BINS) - 1, max(0, b - delta))
    return key[:2] + BINS[left] + BINS[right]


def compile_expanded(scores: Mapping[str, Sequence[float]], support: Mapping[str, int]) -> bytes:
    """Pool training-weighted views. This is only valid for the fixed comparison tasks."""
    if not support:
        raise ValueError("Missing training counts")
    # Validate the entire domain and all training counts with the standard compiler.
    compile_scores(scores, support=support)
    pooled = {}
    for key in domain():
        views = set(equivalents(key))
        second = spread(key)
        if second != key:
            views.update(equivalents(second))
        # Duplicate views must not receive extra votes, especially at saturation.
        weighted = [(scores[v], 1 + support.get(v, 0)) for v in sorted(views)]
        total = sum(weight for _, weight in weighted)
        pooled[key] = [
            math.fsum(row[i] * weight for row, weight in weighted) / total for i in range(3)
        ]
    return compile_scores(pooled)
