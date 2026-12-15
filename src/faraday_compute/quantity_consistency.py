"""Check for conflicting field choices within one source file before operator review."""

from collections import Counter
from dataclasses import dataclass
from itertools import permutations
from typing import Literal

from .quantity_layouts import ColumnProposal
from .quantity_references import QuantityRow

_MAX_LAYOUTS = 64
_MAX_COVERS = 32
_MAX_NODES = 20_000


@dataclass(frozen=True, slots=True)
class ColumnChange:
    """An alternative for review. Keep the original model response and request ID."""

    original: ColumnProposal
    alternative: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class ConsistencyCheck:
    """An empty change list never constitutes approval."""

    status: Literal["consistent", "suggestions", "ambiguous", "infeasible", "limit"]
    changes: tuple[ColumnChange, ...] = ()


def _covers(layouts: list[tuple[str, ...]], *, limit: int) -> list[frozenset[str]] | None:
    """Find sets of aliases that occur exactly once in every layout, with bounded work."""
    # Bit i records that a name appears in layout i. A name must keep its meaning
    # across the whole file, including in layouts where the model omitted it.
    appearances: dict[str, int] = {}
    for index, headers in enumerate(layouts):
        for name in headers:
            appearances[name] = appearances.get(name, 0) | (1 << index)

    found: list[frozenset[str]] = []
    stack: list[tuple[int, frozenset[str]]] = [((1 << len(layouts)) - 1, frozenset())]
    visited = 0
    while stack:
        visited += 1
        if visited > _MAX_NODES:
            return None
        remaining, names = stack.pop()
        if not remaining:
            found.append(names)
            if len(found) > limit:
                return None
            continue
        # Always choose the first uncovered layout to avoid counting permutations.
        index = (remaining & -remaining).bit_length() - 1
        for name in layouts[index]:
            mask = appearances[name]
            if mask & remaining == mask:
                stack.append((remaining ^ mask, names | {name}))
    return found


def _validate(proposals: list[ColumnProposal]) -> tuple[str, ...]:
    if type(proposals) is not list or not 1 <= len(proposals) <= _MAX_LAYOUTS:
        raise ValueError("Supply one file with 1 to 64 layouts")
    seen: set[frozenset[str]] = set()
    for p in proposals:
        if type(p) is not ColumnProposal or not all(
            type(group) is tuple for group in (p.targets, p.headers, p.suggested)
        ):
            raise ValueError("Expected column proposals with tuple fields")
        if len(p.targets) not in (2, 3) or p.targets != proposals[0].targets:
            raise ValueError("Use one workflow with the same two or three ordered targets")
        if len(p.suggested) != len(p.targets):
            raise ValueError("Each target needs one suggested column")
        for group in (p.targets, p.headers, p.suggested):
            if not group or len(group) > 32:
                raise ValueError("Invalid number of columns")
            QuantityRow(tuple((key, 0) for key in group))
        names = frozenset(p.headers)
        if not names.issuperset(p.suggested):
            raise ValueError("Suggested column is missing from its layout")
        if names in seen:
            raise ValueError("Supply each distinct header set once")
        seen.add(names)
    return proposals[0].targets


def check_column_consistency(proposals: list[ColumnProposal]) -> ConsistencyCheck:
    """Suggest a consistent alternative when repeated headers have fixed meanings.

    Only use proposals for one file, source version and workflow where column order
    is irrelevant. Each distinct layout votes once per target. Never pool across
    tenants or sources. The caller must review each suggestion before reuse.
    """
    targets = _validate(proposals)
    # Include unused columns in the check. A header being selected in one
    # layout and ignored in another is itself a conflict.
    roles: dict[str, set[str | None]] = {}
    for p in proposals:
        assignment = dict(zip(p.suggested, targets, strict=True))
        for name in p.headers:
            roles.setdefault(name, set()).add(assignment.get(name))
    if all(len(possible) == 1 for possible in roles.values()):
        return ConsistencyCheck("consistent")
    covers = _covers([p.headers for p in proposals], limit=_MAX_COVERS)
    if covers is None:
        return ConsistencyCheck("limit")
    votes = [Counter(p.suggested[i] for p in proposals) for i in range(len(targets))]
    scores = [[sum(counts[name] for name in aliases) for aliases in covers] for counts in votes]
    best = -1
    winner = None
    for order in permutations(range(len(covers)), len(targets)):
        if any(
            not covers[left].isdisjoint(covers[right])
            for i, left in enumerate(order)
            for right in order[:i]
        ):
            continue
        score = sum(scores[i][alias] for i, alias in enumerate(order))
        if score > best:
            best, winner = score, order
        elif score == best:
            winner = None
    if best < 0:
        return ConsistencyCheck("infeasible")
    if winner is None:
        return ConsistencyCheck("ambiguous")

    changes = []
    for p in proposals:
        columns = tuple(next(k for k in p.headers if k in covers[j]) for j in winner)
        if columns != p.suggested:
            changes.append(ColumnChange(p, columns))
    return ConsistencyCheck("suggestions" if changes else "consistent", tuple(changes))
