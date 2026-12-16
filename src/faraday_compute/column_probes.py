"""Choose informative rows before asking a model to extract ordered quantities."""

from collections.abc import Callable
from dataclasses import dataclass, field
from itertools import combinations, product
from math import prod

from .quantity_references import QuantityRow


@dataclass(frozen=True, slots=True)
class ColumnProbes:
    """A temporary selection for a single file. Use plan_column_probes to construct it."""

    indices: tuple[int, ...]
    max_errors: int
    _rows: tuple[QuantityRow, ...] = field(repr=False)

    def propose(
        self, replies: dict[int, tuple[int, ...] | None], *, arity: int
    ) -> tuple[str, ...] | None:
        """Return a unique ordered suggestion or None. Always review before applying.

        Replies are keyed by original zero-based row index. Pass None for a
        missing or malformed answer. A row with even one wrong value counts
        against the shared error budget for the entire mapping.
        """
        labels = tuple(k for k, _ in self._rows[0].fields)
        if type(arity) is not int or not 1 <= arity <= len(labels):
            raise ValueError("Expected one role per requested column")
        if (
            type(replies) is not dict
            or any(type(i) is not int for i in replies)
            or replies.keys() != set(self.indices)
        ):
            raise ValueError("Supply exactly one reply or None for each selected index")
        observed = [replies[i] for i in self.indices]
        for result in observed:
            if result is not None and (
                type(result) is not tuple
                or len(result) != arity
                or any(type(x) is not int or not 0 <= x <= 10**9 for x in result)
            ):
                raise ValueError("Expected ordered whole numbers or None")
        values = [dict(row.fields) for row in self._rows]
        selected = []
        failures: set[int] = set()
        for role in range(arity):
            possible = []
            for label in labels:
                wrong = {
                    j
                    for j, result in enumerate(observed)
                    if result is None or values[j][label] != result[role]
                }
                if len(wrong) <= self.max_errors:
                    possible.append((label, wrong))
            if len(possible) != 1:
                return None
            label, wrong = possible[0]
            failures.update(wrong)
            if label in selected or len(failures) > self.max_errors:
                return None
            selected.append(label)
        return tuple(selected)

    def check_order(
        self,
        columns: tuple[str, ...],
        *,
        example: QuantityRow,
        expected: tuple[int, ...],
    ) -> tuple[str, ...] | None:
        """Check a proposal against an independent reviewed input and extracted values.

        Keep the proposed order when it agrees, including ties. Agreement
        on equal values cannot establish which tied field goes first.
        If it disagrees, suggest an adjustment only when exactly one
        permutation of the same columns matches. Never add a column.
        The result still needs review.
        """
        labels = {k for k, _ in self._rows[0].fields}
        if type(example) is not QuantityRow or dict(example.fields).keys() != labels:
            raise ValueError("Reviewed example must have the same columns")
        if (
            type(columns) is not tuple
            or not columns
            or any(type(k) is not str or k not in labels for k in columns)
            or len(set(columns)) != len(columns)
            or type(expected) is not tuple
            or len(columns) != len(expected)
            or any(type(x) is not int or not 0 <= x <= 10**9 for x in expected)
        ):
            raise ValueError("Supply distinct source names and one reviewed amount per role")
        values = dict(example.fields)
        actual = tuple(values[k] for k in columns)
        if actual == expected:
            return columns
        # With duplicate amounts there are zero or multiple permutations.
        # A dictionary is sufficient for the remaining one-to-one case.
        if len(set(expected)) != len(expected) or set(actual) != set(expected):
            return None
        reverse = dict(zip(actual, columns, strict=True))
        return tuple(reverse[value] for value in expected)


def plan_column_probes(
    rows: list[QuantityRow], *, max_errors: int = 1, limit: int = 12
) -> ColumnProbes | None:
    """Select rows whose numbers distinguish every pair of source columns.

    Use a single authorized file, stable schema and value-independent rule.
    Distinguish two columns on at least 2 * max_errors + 1 probes. Then at
    most one column can match a returned series within the error budget.
    This does not detect systematic mistakes or changes in meaning.

    Greedily cover the most remaining pairs, breaking ties in input order.
    Return None if separation cannot be established within the limit. There
    can still be another subset that fits. No model calls or fallbacks.
    """
    if (
        type(rows) is not list
        or not 1 <= len(rows) <= 1024
        or any(type(r) is not QuantityRow for r in rows)
    ):
        raise ValueError("Expected 1 to 1024 parsed rows")
    if (
        type(max_errors) is not int
        or type(limit) is not int
        or not 0 <= 2 * max_errors < limit <= 32
    ):
        raise ValueError("Use a limit of 1 to 32 rows covering twice the error budget plus one")

    labels = tuple(k for k, _ in rows[0].fields)
    if len(labels) < 2 or any(dict(row.fields).keys() != set(labels) for row in rows):
        raise ValueError("Expected at least two identical column names across all rows")
    # Each bit represents one pair. A probe can distinguish many pairs,
    # but it can only count once toward each pair's required distance.
    pairs = list(combinations(labels, 2))
    masks = []
    for row in rows:
        values = dict(row.fields)
        masks.append(sum(1 << i for i, (a, b) in enumerate(pairs) if values[a] != values[b]))

    # need[k] marks the pairs that have been distinguished exactly k times
    # and still need at least one more distinguishing row.
    need = [(1 << len(pairs)) - 1] + [0] * (2 * max_errors)
    selected = []
    for _ in range(min(limit, len(rows))):
        pending = sum(need)
        best = max(range(len(rows)), key=lambda i: (masks[i] & pending).bit_count())
        mask = masks[best]
        if not mask & pending:
            return None
        selected.append(best)
        masks[best] = 0
        for j in range(len(need) - 1, -1, -1):
            need[j] &= ~mask
            if j:
                need[j] |= need[j - 1] & mask
        if not any(need):
            return ColumnProbes(tuple(selected), max_errors, tuple(rows[i] for i in selected))
    return None


def candidate_columns(
    rows: list[QuantityRow],
    *,
    example: QuantityRow,
    expected: tuple[int, ...],
    valid: Callable[[tuple[int, ...]], bool] | None = None,
) -> tuple[tuple[str, ...], ...]:
    """List possible column orders before making any inference requests.

    Supply a reviewed example, a single authorized stable layout, and optionally
    a trusted pure invariant on the ordered quantities. Never derive that rule
    from labels on the new rows. The invariant must hold even for exceptions.
    An empty result means stop for review. A single proposal still needs review.
    """
    if (
        type(rows) is not list
        or not 1 <= len(rows) <= 1024
        or any(type(r) is not QuantityRow for r in rows)
        or type(example) is not QuantityRow
        or type(expected) is not tuple
        or len(expected) not in (2, 3)
        or any(type(x) is not int or not 0 <= x <= 10**9 for x in expected)
        or (valid is not None and not callable(valid))
    ):
        raise ValueError("Supply one layout and two or three reviewed quantities")
    reference = dict(example.fields)
    values = [dict(r.fields) for r in rows]
    if len(reference) < len(expected) or any(row.keys() != reference.keys() for row in values):
        raise ValueError("Reviewed and incoming columns must match exactly")
    options = [sorted(k for k, v in reference.items() if v == x) for x in expected]
    if prod(map(len, options)) * len(rows) > 100_000:
        raise ValueError("Limit the file to 100000 comparisons")

    def accepts(amounts):
        if valid is None:
            return True
        ok = valid(amounts)
        if type(ok) is not bool:
            raise ValueError("The invariant must return a boolean")
        return ok

    if not accepts(expected):
        raise ValueError("The rule conflicts with the reviewed example")
    candidates = []
    for labels in product(*options):
        if len(set(labels)) != len(labels):
            continue
        if valid is not None:
            conflicts = set()
            for row in values:
                amounts = tuple(row[k] for k in labels)
                if not accepts(amounts):
                    conflicts.add(amounts)
                    if len(conflicts) == 2:
                        break
            if len(conflicts) == 1:
                # An isolated typo, even if duplicated, could decide the entire file.
                return ()
            if conflicts:
                continue
        candidates.append(labels)
    return tuple(candidates)
