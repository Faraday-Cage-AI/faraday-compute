"""Select exact token prefixes within a single explicit text batch."""

from dataclasses import dataclass
from itertools import pairwise


@dataclass(frozen=True, slots=True)
class PrefixPlan:
    width: int
    sources: tuple[int, ...]
    owners: tuple[int, ...]


def plan_prefixes(rows: list[list[int]]) -> PrefixPlan | None:
    """Maximize duplicate positions removed at one common cache depth.

    The worker has already bounded the padded batch and excluded each final
    token. No input tokens are retained in the result. Prefixes must be exact.
    """
    if len(rows) < 4:
        return None
    # Rows with equal prefixes are adjacent in token order. At any depth,
    # each adjacent match saves one row of prefill. The best depth must
    # therefore be one of the observed common-prefix lengths.
    ordered = sorted(rows)
    matches = []
    for a, b in pairwise(ordered):
        length = next(
            (i for i, (x, y) in enumerate(zip(a, b, strict=False)) if x != y),
            min(len(a), len(b)),
        )
        if length >= 64:
            matches.append(length)
    # Prefer the shallower cache on a tie, with fewer rows to prefill.
    saved = width = 0
    for n, size in enumerate(sorted(matches, reverse=True), 1):
        if n * size >= saved:
            saved, width = n * size, size
    if saved < 448:
        return None
    sources, owners = [], []
    seen = {}
    for i, row in enumerate(rows):
        prefix = tuple(row[:width])
        if prefix not in seen:
            seen[prefix] = len(sources)
            sources.append(i)
        owners.append(seen[prefix])
    return PrefixPlan(width, tuple(sources), tuple(owners))
