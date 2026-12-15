"""Recover a proposed column assignment from one batch of extracted values."""

from collections.abc import Callable
from dataclasses import dataclass, field
from itertools import permutations
from math import perm

from .quantity_references import QuantityRow


@dataclass(frozen=True, slots=True)
class SampledColumns:
    """An unapproved assignment, with vote counts in the order of the roles."""

    columns: tuple[str, ...] = field(repr=False)
    votes: tuple[int, ...]
    attempted: int
    tied_before_check: int


def suggest_from_samples(
    rows: list[QuantityRow],
    samples: dict[int, tuple[int, ...] | None],
    *,
    arity: int,
    valid: Callable[[tuple[int, ...]], bool] | None = None,
) -> SampledColumns | None:
    """Check one file from a single source, workflow and rule version.

    Map zero-based row indices to the ordered values the model returned.
    Include every attempt, using None for invalid or missing outputs. A
    repeated amount supports every matching column. Every role requires a
    strict majority, and distinct roles must use distinct columns.

    An optional trusted, pure invariant must hold on every row for the
    selected assignment. It can eliminate tied leaders but can never promote
    a lower score. A tie or failed check yields no proposal. Review the
    result separately before applying a mapping.
    """
    if (
        type(rows) is not list
        or not 1 <= len(rows) <= 1024
        or any(type(row) is not QuantityRow for row in rows)
        or type(arity) is not int
        or arity not in (2, 3)
        or type(samples) is not dict
        or not 1 <= len(samples) <= len(rows)
        or (valid is not None and not callable(valid))
    ):
        raise ValueError("Expected one file, samples and two or three roles")
    headers = tuple(sorted(name for name, _ in rows[0].fields))
    if len(headers) < arity or perm(len(headers), arity) > 100_000 // len(rows):
        raise ValueError("Check column count and limit the file to 100000 comparisons")
    values = [dict(row.fields) for row in rows]
    if any(tuple(sorted(x)) != headers for x in values):
        raise ValueError("Expected a single source layout")
    counts = [{h: 0 for h in headers} for _ in range(arity)]
    for index, amounts in samples.items():
        if type(index) is not int or not 0 <= index < len(rows):
            raise ValueError("Expected a zero-based row index")
        if amounts is None:
            continue
        if (
            type(amounts) is not tuple
            or len(amounts) != arity
            or any(type(v) is not int or not 0 <= v <= 10**9 for v in amounts)
        ):
            raise ValueError("Expected ordered whole numbers or None for a failed attempt")
        for votes, number in zip(counts, amounts, strict=True):
            for name, value in values[index].items():
                if value == number:
                    votes[name] += 1

    best = 0
    leaders = []
    for names in permutations(headers, arity):
        support = tuple(counts[i][name] for i, name in enumerate(names))
        if 2 * min(support) <= len(samples):
            continue
        total = sum(support)
        if total > best:
            best = total
            leaders.clear()
        if total == best:
            leaders.append((names, support))
    if not leaders or (valid is None and len(leaders) > 1):
        return None

    def passes(names):
        if valid is None:
            return True
        for row in values:
            ok = valid(tuple(row[name] for name in names))
            if type(ok) is not bool:
                raise ValueError("The invariant must return a boolean")
            if not ok:
                return False
        return True

    winner = None
    for names, support in leaders:
        if passes(names):
            if winner is not None:
                return None
            winner = SampledColumns(names, support, len(samples), len(leaders))
    return winner
