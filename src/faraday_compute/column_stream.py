"""Preview an in-progress column import without re-scoring unchanged workflows."""

from collections.abc import Callable, Iterable
from dataclasses import dataclass

from .quantity_batch import ReviewedSelection
from .quantity_references import QuantityRow
from .quantity_scoring import (
    FileSuggestions,
    HeaderQuery,
    _AmbiguousColumns,
    _validate_scores,
    suggest_column_groups,
)


@dataclass(frozen=True, slots=True)
class ColumnPreview:
    """A provisional snapshot. A later page may change any earlier suggestion."""

    page: int
    names_sent: int
    names_reused: int
    proposals: tuple[FileSuggestions, ...] | None


class _PageScores:
    """Keep just the last immutable response per workflow for this call."""

    def __init__(self, score_batch):
        self.score_batch = score_batch
        self.previous = {}
        self.sent = self.reused = 0

    def __call__(self, queries: tuple[HeaderQuery, ...]):
        # Each task has rows and no pre-approved bindings. The ordinary
        # planner therefore emits exactly one query per workflow in order.
        pending = [(i, q) for i, q in enumerate(queries) if (i, q) not in self.previous]
        missing = tuple(q for _, q in pending)
        self.sent = sum(len(q.names) for q in missing)
        self.reused = sum(len(q.names) for q in queries) - self.sent
        results = self.score_batch(missing) if missing else ()
        if type(results) not in (list, tuple) or len(results) != len(missing):
            raise ValueError("Expected one set of header scores per changed workflow")
        current = {key: self.previous[key] for key in enumerate(queries) if key in self.previous}
        for key, values in zip(pending, results, strict=True):
            _, query = key
            _validate_scores(query.names, query.codes, values)
            current[key] = {h: tuple(v) for h, v in values.items()}
        self.previous = current
        return tuple(current[k] for k in enumerate(queries))


def suggest_column_stream(
    selections: tuple[ReviewedSelection, ...],
    pages: Iterable[list[list[QuantityRow]]],
    *,
    score_batch,
    on_preview: Callable[[ColumnPreview], None],
    brief: bool = False,
) -> tuple[FileSuggestions, ...]:
    """Update draft column assignments as pages arrive for one authorized file.

    Keep the model, workflow order, source, version and units fixed. Supply
    one list of rows per workflow per page, with all workflows represented
    on the first page. A later page may leave individual lists empty.
    The scorer must process each query independently of the other queries.

    Call on_preview for each page. An unresolved tie has proposals=None.
    A late error invalidates all previews. Only the successful return is
    ready for human review. Never apply provisional results to source data.
    For one model pass after all input has arrived, use ColumnPages instead.
    """
    if (
        type(selections) is not tuple
        or not 1 <= len(selections) <= 8
        or any(type(x) is not ReviewedSelection for x in selections)
        or not callable(on_preview)
        or not callable(score_batch)
        or type(brief) is not bool
    ):
        raise ValueError("Expected one to eight workflows, a scorer and a preview callback")
    if not isinstance(pages, Iterable):
        raise ValueError("Expected a stream of pages")
    scorer = _PageScores(score_batch)
    layouts = [{} for _ in selections]
    preview = None
    for number, page in enumerate(pages, 1):
        if (
            type(page) is not list
            or len(page) != len(selections)
            or any(type(rows) is not list for rows in page)
            or not 1 <= sum(map(len, page)) <= 1024
            or (number == 1 and not all(page))
        ):
            raise ValueError("Expected 1 to 1024 rows in workflow order and a full first page")
        changed = False
        for seen, rows in zip(layouts, page, strict=True):
            for row in rows:
                if type(row) is not QuantityRow:
                    raise ValueError("Expected a quantity row")
                header = tuple(sorted(name for name, _ in row.fields))
                if header not in seen:
                    # Retain neither source amounts nor prior pages.
                    seen[header] = QuantityRow(tuple((name, 0) for name in header))
                    changed = True
        del page, rows, row
        if changed:
            grouped = [
                (s, list(seen.values())) for s, seen in zip(selections, layouts, strict=True)
            ]
            try:
                proposals = suggest_column_groups(grouped, score_batch=scorer, brief=brief)
            except _AmbiguousColumns:
                proposals = None
            preview = ColumnPreview(number, scorer.sent, scorer.reused, proposals)
        else:
            preview = ColumnPreview(
                number, 0, preview.names_sent + preview.names_reused, preview.proposals
            )
        on_preview(preview)
    if preview is None:
        raise ValueError("Expected at least one page")
    if preview.proposals is None:
        raise _AmbiguousColumns("Ambiguous column assignment")
    return preview.proposals
