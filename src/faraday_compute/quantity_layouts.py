"""Inspect model suggestions and apply separately reviewed column names locally."""

from dataclasses import dataclass, field

from .quantity_batch import ReviewedSelection, select_quantities
from .quantity_references import QuantityRow


@dataclass(frozen=True, slots=True)
class ColumnProposal:
    """One unverified selection of source columns, with its managed request ID."""

    request_id: str
    targets: tuple[str, ...]
    headers: tuple[str, ...]
    suggested: tuple[str, ...]


def propose_columns(
    client,
    model: str,
    selection: ReviewedSelection,
    rows: list[QuantityRow],
    *,
    width: int = 1,
    canonical_order: bool = False,
) -> list[ColumnProposal]:
    """One suggestion per distinct layout. Keep all amounts and row IDs local.

    An operator can inspect the suggested field names even when several fields
    contain the same amount. Never infer column identity by comparing values.
    """
    if (
        type(rows) is not list
        or not 1 <= len(rows) <= 1024
        or any(type(row) is not QuantityRow for row in rows)
        or type(canonical_order) is not bool
    ):
        raise ValueError("Supply one file of 1 to 1024 quantity rows and a column order policy")
    layouts = {}
    for row in rows:
        headers = tuple(name for name, _ in row.fields)
        if canonical_order:
            headers = tuple(sorted(headers))
        if headers not in layouts:
            layouts[headers] = QuantityRow(tuple((k, i) for i, k in enumerate(headers, 1)))
    answers = select_quantities(client, model, selection, list(layouts.values()), width=width)
    return [
        ColumnProposal(
            answer.request_id,
            selection.targets,
            headers,
            tuple(headers[i - 1] for i in answer.values),
        )
        for headers, answer in zip(layouts, answers, strict=True)
    ]


@dataclass(frozen=True, slots=True)
class ReviewedLayout:
    """An operator's explicit mapping for one source, task and schema version.

    The caller scopes this value to one authorized source and workflow. It
    stores labels only. No global cache, network client or automatic fallback.
    """

    targets: tuple[str, ...]
    headers: tuple[str, ...]
    columns: tuple[str, ...]
    canonical_order: bool = field(default=False, kw_only=True)

    def __post_init__(self):
        if (
            type(self.targets) is not tuple
            or not 1 <= len(self.targets) <= 8
            or type(self.headers) is not tuple
            or not 1 <= len(self.headers) <= 32
            or type(self.columns) is not tuple
            or len(self.columns) != len(self.targets)
            or type(self.canonical_order) is not bool
        ):
            raise ValueError("Expected reviewed targets, headers and one column per target")
        for names in (self.targets, self.headers, self.columns):
            QuantityRow(tuple((name, 0) for name in names))
        if not set(self.columns) <= set(self.headers):
            raise ValueError("Reviewed columns must exist in the source layout")
        if self.canonical_order:
            object.__setattr__(self, "headers", tuple(sorted(self.headers)))

    def apply(self, rows: list[QuantityRow]) -> list[tuple[int, ...]]:
        """Project one uniform file in input order. Fail the whole call on drift."""
        if type(rows) is not list or not rows:
            raise ValueError("Supply a nonempty list of quantity rows")
        result = []
        for row in rows:
            if type(row) is not QuantityRow:
                raise ValueError("Expected validated quantity rows")
            values = dict(row.fields)
            keys = tuple(sorted(values)) if self.canonical_order else tuple(values)
            if keys != self.headers:
                raise ValueError("Source layout changed. Review the new headers before use")
            result.append(tuple(values[name] for name in self.columns))
        return result
