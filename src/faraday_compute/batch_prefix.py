"""Select exact token prefixes within a single explicit text batch."""

from dataclasses import dataclass
from itertools import pairwise


@dataclass(frozen=True, slots=True)
class PrefixPlan:
    width: int
    sources: tuple[int, ...]
    owners: tuple[int, ...]
    # Real tokens before padding for each request, or all width if empty.
    cuts: tuple[int, ...] = ()


def plan_prefixes(rows: list[list[int]], *, short: bool = False) -> PrefixPlan | None:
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
        if length >= (16 if short else 64):
            matches.append(length)
    # Prefer the shallower cache on a tie, with fewer rows to prefill.
    saved = width = 0
    for n, size in enumerate(sorted(matches, reverse=True), 1):
        if n * size >= saved:
            saved, width = n * size, size
    if saved < (128 if short else 448):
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


def plan_mixed_prefixes(rows: list[list[int]]) -> PrefixPlan | None:
    """Reuse several instruction lengths in the same padded prefill.

    Rows omit their last token. A request with p positions of padding can
    put up to p of them after its real prefix inside the cache. Every member
    of a group must use exactly the same real prefix and cache padding.
    """
    if len(rows) < 4:
        return None
    shortest, longest = min(map(len, rows)), max(map(len, rows))
    if shortest == longest:
        return plan_prefixes(rows)
    # Retain the previous plan unless we can remove more padded positions.
    best = plan_prefixes([r[:shortest] for r in rows])
    saved = (len(rows) - len(best.sources)) * best.width if best else 0
    order = sorted(range(len(rows)), key=lambda i: -len(rows[i]))
    common = [[] for _ in rows]
    widths = set()
    for k, i in enumerate(order):
        for j in order[k + 1 :]:
            n = next(
                (p for p, (a, b) in enumerate(zip(rows[i], rows[j], strict=False)) if a != b),
                len(rows[j]),
            )
            if n >= 64:
                # The longer row has the least space for padding. This pair
                # can share up to, and including, this cache width.
                limit = n + longest - len(rows[i])
                common[i].append((j, n, limit))
                widths.add(limit)

    for width in sorted(widths):
        if width * (len(rows) - 1) <= saved:
            continue
        # Start with the most constrained row. All shorter rows matching
        # its minimum required prefix can share that same padded prefix.
        cuts = [min(len(r), width) for r in rows]
        sources = []
        owners = [-1] * len(rows)
        repeated = 0
        for i in order:
            if owners[i] >= 0:
                continue
            group = [i]
            cut = cuts[i]
            for j, length, limit in common[i]:
                if owners[j] < 0 and width <= limit:
                    group.append(j)
                    cut = min(cut, length)
            for j in group:
                owners[j] = len(sources)
                cuts[j] = cut
            repeated += (len(group) - 1) * cut
            sources.append(i)
        gain = width * (len(rows) - len(sources))
        # Never activate the extra pass based on savings in padding alone.
        if repeated >= 448 and gain > saved:
            best = PrefixPlan(width, tuple(sources), tuple(owners), tuple(cuts))
            saved = gain
    return best
