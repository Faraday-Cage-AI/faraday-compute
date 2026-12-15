"""Check a suggested column mapping against recorded business results locally."""

from collections.abc import Callable
from dataclasses import dataclass, field
from itertools import permutations
from math import perm

from .quantity_references import QuantityRow
from .quantity_scoring import SuggestedLayout


@dataclass(frozen=True, slots=True)
class RecordedOutcome:
    """A source row and the quantity and decision actually recorded for it."""

    row: QuantityRow = field(repr=False)
    quantity: int = field(repr=False)
    decision: bool = field(repr=False)

    def __post_init__(self):
        if (
            type(self.row) is not QuantityRow
            or type(self.quantity) is not int
            or type(self.decision) is not bool
        ):
            raise ValueError("Expected a quantity row, integer result and boolean decision")


@dataclass(frozen=True, slots=True)
class OutcomeCheck:
    """Counts include every mapping consistent with all of the supplied history."""

    consistent: int
    closest: int
    suggestion: SuggestedLayout | None
    decision_sensitive: bool = False


def check_outcomes(
    proposal: SuggestedLayout,
    history: list[RecordedOutcome],
    *,
    calculate: Callable[[tuple[int, ...]], tuple[int, bool]],
    guard_decisions: bool = False,
) -> OutcomeCheck:
    """Replay one isolated layout from one authorized source and rule version.

    The caller supplies a trusted, pure local function of the ordered values.
    A mapping must reproduce both recorded outputs for every row. Rank those
    mappings by fewest changes to the model's proposal. Return no suggestion
    on a tie or a contradiction. With guard_decisions, also withhold a unique
    winner if changing one decision would admit an equally close or closer
    mapping with the same quantities. Never create a reviewed binding or
    score another model. Keep history separate from evaluation rows.
    """
    if type(guard_decisions) is not bool:
        raise ValueError("guard_decisions must be a boolean")
    if (
        type(proposal) is not SuggestedLayout
        or type(proposal.headers) is not tuple
        or type(proposal.suggested) is not tuple
        or len(proposal.suggested) not in (2, 3)
        or not 2 <= len(proposal.headers) <= 32
        or not callable(calculate)
    ):
        raise ValueError("Supply an isolated layout with two or three targets and a local rule")
    headers = proposal.headers
    proposed = proposal.suggested
    for names in (headers, proposed):
        QuantityRow(tuple((name, 0) for name in names))
    header_set = set(headers)
    if not header_set.issuperset(proposed):
        raise ValueError("Proposed columns must exist in the source layout")
    # Bound both the stored rows and the worst case number of function calls.
    if type(history) is not list or not 1 <= len(history) <= 1024:
        raise ValueError("Supply 1 to 1024 recorded outcomes")
    if len(history) * perm(len(headers), len(proposed)) > 100_000:
        raise ValueError("Outcome check exceeds 100000 comparisons")

    rows = []
    for entry in history:
        if type(entry) is not RecordedOutcome:
            raise ValueError("Expected recorded outcomes")
        values = dict(entry.row.fields)
        if values.keys() != header_set:
            raise ValueError("Recorded outcome has a different source layout")
        rows.append((values, (entry.quantity, entry.decision)))

    consistent = closest = 0
    best = best_alternative = len(proposed) + 1
    suggestion = None
    for columns in permutations(headers, len(proposed)):
        missed_decision = False
        for values, expected in rows:
            actual = calculate(tuple(values[name] for name in columns))
            if (
                type(actual) is not tuple
                or len(actual) != 2
                or type(actual[0]) is not int
                or type(actual[1]) is not bool
            ):
                raise ValueError("The local rule must return an integer and a boolean")
            if actual[0] != expected[0]:
                break
            if actual[1] != expected[1]:
                if not guard_decisions or missed_decision:
                    break
                missed_decision = True
        else:
            changes = sum(a != b for a, b in zip(proposed, columns, strict=True))
            # Track alternatives in the same pass, without relaxing the exact counts.
            if missed_decision:
                best_alternative = min(best_alternative, changes)
                continue
            consistent += 1
            if changes < best:
                best = changes
                closest = 1
                suggestion = SuggestedLayout(headers, columns)
            elif changes == best:
                closest += 1
                suggestion = None
    if suggestion is not None and best_alternative <= best:
        return OutcomeCheck(consistent, closest, None, decision_sensitive=True)
    return OutcomeCheck(consistent, closest, suggestion)
