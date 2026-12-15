"""Suggest results when different explanations of prior work agree on a new row."""

from collections.abc import Callable
from dataclasses import dataclass, field
from itertools import permutations
from math import perm

from .quantity_outcomes import RecordedOutcome
from .quantity_references import QuantityRow

_Result = tuple[int, bool]


@dataclass(frozen=True, slots=True)
class OutcomeSuggestions:
    """Counts of ordered mappings and one unapproved result or None per input."""

    consistent: int
    considered: int
    results: tuple[_Result | None, ...] = field(repr=False)


def suggest_outcomes(
    history: list[RecordedOutcome],
    rows: list[QuantityRow],
    *,
    arity: int,
    calculate: Callable[[tuple[int, ...]], _Result],
    guard_omissions: bool = True,
) -> OutcomeSuggestions:
    """Use one authorized layout and rule version. Keep evaluation labels separate.

    Try every ordered selection of two or three different columns. The trusted
    local rule must be pure and defined for every selection. Require a complete
    match to history to exist. By default include alternatives that would fit
    after dropping any single historical row. Return a quantity and decision
    only where all considered mappings agree. This cannot identify an ordered
    selection, approve results or detect a change of meaning behind a label.
    """
    if (
        type(arity) is not int
        or arity not in (2, 3)
        or not callable(calculate)
        or type(guard_omissions) is not bool
        or type(history) is not list
        or not 2 <= len(history) <= 1024
        or type(rows) is not list
        or not 1 <= len(rows) <= 1024
        or any(type(h) is not RecordedOutcome for h in history)
        or any(type(r) is not QuantityRow for r in rows)
    ):
        raise ValueError("Expected 2 to 1024 past outcomes, 1 to 1024 rows and a local rule")

    headers = tuple(name for name, _ in history[0].row.fields)
    if len(headers) < arity or perm(len(headers), arity) * len(history) > 100_000:
        raise ValueError("Check the role count and limit history to 100000 comparisons")

    def ordered(row):
        values = dict(row.fields)
        if len(values) != len(headers) or any(name not in values for name in headers):
            raise ValueError("Expected the same source columns throughout")
        return tuple(values[name] for name in headers)

    past = [(ordered(h.row), (h.quantity, h.decision)) for h in history]
    inputs = [ordered(row) for row in rows]

    def apply(values, indices):
        result = calculate(tuple(values[i] for i in indices))
        if (
            type(result) is not tuple
            or len(result) != 2
            or type(result[0]) is not int
            or type(result[1]) is not bool
        ):
            raise ValueError("The rule must return an integer quantity and boolean decision")
        return result

    candidates = []
    consistent = 0
    for indices in permutations(range(len(headers)), arity):
        misses = 0
        for values, expected in past:
            if apply(values, indices) != expected:
                misses += 1
                if misses > int(guard_omissions):
                    break
        else:
            candidates.append(indices)
            if not misses:
                consistent += 1
    if not consistent:
        return OutcomeSuggestions(0, 0, (None,) * len(inputs))
    if len(candidates) * len(inputs) > 100_000:
        raise ValueError("Limit the input batch to 100000 comparisons")

    def agree(values):
        common = apply(values, candidates[0])
        for i in range(1, len(candidates)):
            if apply(values, candidates[i]) != common:
                return None
        return common

    return OutcomeSuggestions(consistent, len(candidates), tuple(agree(x) for x in inputs))
