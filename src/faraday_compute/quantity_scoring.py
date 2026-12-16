"""Suggest column names for review using one classification per distinct header."""

import math
from collections.abc import Iterable
from dataclasses import dataclass

from .header_similarity import HeaderSimilarity
from .quantity_batch import ReviewedSelection
from .quantity_consistency import _covers
from .quantity_constraints import ReviewedFields, _constrain, _reviewed_roles
from .quantity_layouts import ReviewedLayout
from .quantity_references import QuantityRow

_MAX_OPTIONS = 1024
_MAX_SEARCH = 100_000
_TOLERANCE = 1e-6


@dataclass(frozen=True, slots=True)
class SuggestedLayout:
    """An unapproved selection. Each layout uses a canonical, order-independent header set."""

    headers: tuple[str, ...]
    suggested: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class FileSuggestions:
    """The gap is a difference of raw scores, not a calibrated probability."""

    targets: tuple[str, ...]
    layouts: tuple[SuggestedLayout, ...]
    names_scored: int
    score_gap: float | None


@dataclass(frozen=True, slots=True)
class ColumnPages:
    """A finite stream of pages from one authorized file and workflow.

    Each page is a nonempty list of up to 1,024 rows. Use a generator to
    avoid keeping past pages alive. The scorer consumes it once, keeping
    only distinct layouts, and returns suggestions after the final page.
    """

    pages: Iterable[list[QuantityRow]]


@dataclass(frozen=True, slots=True)
class ColumnTask:
    """One source version with stable name meanings and optional prior reviews.

    Only attach reviews from the same authorized source, workflow and version.
    Each reviewed layout supplies one name per target. All other names in
    that layout are excluded from those targets throughout this task.
    For renamed fields supply ReviewedFields with trusted, stable source IDs.
    """

    selection: ReviewedSelection
    rows: list[QuantityRow] | ColumnPages
    reviewed: tuple[ReviewedLayout, ...] | ReviewedFields = ()


def _components(layouts):
    # Disconnected sets of headers have independent solutions. Enumerating their
    # Cartesian product would exhaust the search budget on simple files.
    pending = set(layouts)
    while pending:
        component = [min(pending)]
        pending.remove(component[0])
        for group in component:
            linked = [x for x in pending if not set(group).isdisjoint(x)]
            pending.difference_update(linked)
            component.extend(linked)
        yield sorted(component)


class _AmbiguousColumns(ValueError):
    """No unique proposal yet. Additional layouts can resolve a tie."""


def _best(choices, scores):
    # Each name is counted once per file, including aliases used by many layouts.
    # Subtracting the "none" logit gives the gain over leaving that name unused.
    ranks = []
    for role, covers in enumerate(choices):
        ranked = [
            (math.fsum(scores[h][role] - scores[h][-1] for h in option if h in scores), option)
            for option in covers
        ]
        ranked.sort(key=lambda pair: pair[0], reverse=True)
        ranks.append(ranked)
    remaining = _MAX_SEARCH
    best = second = -math.inf
    answer = None

    def search(chosen, used, total):
        nonlocal remaining, best, second, answer
        role = len(chosen)
        if role == len(choices):
            if total > best:
                second, best, answer = best, total, chosen
            elif total > second:
                second = total
            return
        # Even without conflicts the remaining roles cannot exceed this sum.
        upper = math.fsum(r[0][0] for r in ranks[role + 1 :])
        for gain, option in ranks[role]:
            remaining -= 1
            if remaining < 0:
                raise ValueError("Column search limit reached")
            if total + gain + upper < second - _TOLERANCE:
                break
            if not used.isdisjoint(option):
                continue
            search(chosen + (option,), used | option, total + gain)

    search((), frozenset(), 0.0)
    if answer is None:
        raise ValueError("No consistent column assignment")
    gap = best - second
    if gap <= _TOLERANCE:
        raise _AmbiguousColumns("Ambiguous column assignment")
    return answer, gap


def _rows(rows):
    pages = rows.pages if type(rows) is ColumnPages else (rows,)
    if not isinstance(pages, Iterable):
        raise ValueError("Expected an iterable of pages")
    found = False
    for page in pages:
        if type(page) is not list or not 1 <= len(page) <= 1024:
            raise ValueError("Supply 1 to 1024 rows per file or page")
        found = True
        yield from page
    if not found:
        raise ValueError("Supply at least one page")


def _plan(selection, rows, reviewed=()):
    if type(selection) is not ReviewedSelection or len(selection.targets) not in (2, 3):
        raise ValueError("Supply two or three reviewed targets")
    layouts = {}
    names = set()
    for row in _rows(rows):
        if type(row) is not QuantityRow or len(row.fields) < len(selection.targets):
            raise ValueError("Missing source columns")
        layout = tuple(sorted(h for h, _ in row.fields))
        layouts[layout] = None
        names.update(layout)
        if len(layouts) > 64 or len(names) > 128:
            raise ValueError("Limit one file to 64 layouts and 128 distinct headers")
    roles = (
        reviewed._roles(selection.targets, layouts)
        if type(reviewed) is ReviewedFields
        else _reviewed_roles(reviewed, selection.targets)
    )
    plans = []
    needed = set()
    count = len(selection.targets)
    for component in _components(layouts):
        component_names = set().union(*component)
        if not component_names.isdisjoint(roles):
            choices, uncertain = _constrain(component, roles, count, _MAX_OPTIONS)
            plans.append((component, choices))
            needed.update(uncertain)
            continue
        covers = _covers(component, limit=_MAX_OPTIONS)
        if covers is None:
            raise ValueError("Too many candidate column sets")
        if len(covers) < count:
            raise ValueError("No consistent column assignment")
        plans.append((component, [covers] * count))
        needed.update(component_names)
    return tuple(sorted(needed)), tuple(layouts), plans


@dataclass(frozen=True, slots=True)
class HeaderQuery:
    """One task's classification inputs. No row amounts or source identifiers."""

    instruction: str
    names: tuple[str, ...]
    codes: str

    def __post_init__(self):
        if (
            type(self.names) is not tuple
            or not 1 <= len(self.names) <= 128
            or any(type(name) is not str or not 1 <= len(name) <= 64 for name in self.names)
            or len(set(self.names)) != len(self.names)
            or type(self.instruction) is not str
            or not 1 <= len(self.instruction) <= 1024
            or type(self.codes) is not str
            or self.codes not in ("ABC", "ABCD")
        ):
            raise ValueError("Invalid classification input")


def _prompt(selection, *, brief=False):
    columns = selection.example.fields
    descriptions = [
        f"{target} (example: {columns[pos - 1][0]})"
        for target, pos in zip(selection.targets, selection.positions, strict=True)
    ]
    descriptions.append("None of these fields")
    codes = "ABCD"[: len(descriptions)]
    choices = "\n".join(f"{code}. {text}" for code, text in zip(codes, descriptions, strict=True))
    question = (
        "Select the matching field for this header. Only output its letter."
        if brief
        else "Which field means the same thing as this column? Answer with the letter only."
    )
    return question + "\n" + choices, codes


def suggest_columns(
    selection: ReviewedSelection,
    rows: list[QuantityRow] | ColumnPages,
    *,
    score_headers,
    reviewed: tuple[ReviewedLayout, ...] | ReviewedFields = (),
) -> FileSuggestions:
    """Score one authorized, order-independent file with stable header meanings.

    The scorer receives (instruction, ordered names, letter codes). It returns a dict
    of name to next-token logits in code order, ending with "none". Amounts, example
    amounts and row IDs stay local. Every target must occur exactly once per layout.
    Ambiguous, infeasible and over-budget searches fail the whole file. The caller
    reviews suggestions before constructing ReviewedLayout bindings. If
    supplied, order-independent reviews constrain the task as in ColumnTask.
    A completely determined mapping needs no scoring call.
    """
    names, layouts, plans = _plan(selection, rows, reviewed)
    prompt, codes = _prompt(selection)
    scores = score_headers(prompt, names, codes) if names else {}
    return _resolve(selection, names, layouts, plans, codes, scores)


def suggest_column_groups(
    tasks: list[tuple[ReviewedSelection, list[QuantityRow] | ColumnPages] | ColumnTask],
    *,
    score_batch,
    brief: bool = False,
    similarity: HeaderSimilarity | None = None,
) -> tuple[FileSuggestions, ...]:
    """Score related tasks from a single authorized file, in input order.

    Validate the entire file before handing any header to the scorer. Each
    task has its own instruction, reviewed example, scores and constraints.
    Never combine tenants, sources or schema versions. A failure in any
    task invalidates the entire batch. No result is a reviewed binding.
    Each ColumnTask keeps its own reviews. Only tasks that still require
    scores are sent to score_batch, in their original relative order.
    An optional local encoder scores those same candidates against target
    names and approved example names before assignment.
    """
    if type(brief) is not bool or type(tasks) is not list or not 1 <= len(tasks) <= 8:
        raise ValueError("Supply one to eight tasks and a boolean prompt setting")
    if similarity is not None and type(similarity) is not HeaderSimilarity:
        raise ValueError("Expected a local HeaderSimilarity configuration")
    prepared = []
    queries = []
    file_scope = None
    row_count = name_count = 0
    for task in tasks:
        if type(task) is tuple and len(task) == 2:
            task = ColumnTask(*task)
        if type(task) is not ColumnTask:
            raise ValueError("Expected a reviewed selection and rows for each task")
        selection, rows = task.selection, task.rows
        names, layouts, plans = _plan(selection, rows, task.reviewed)
        if type(task.reviewed) is ReviewedFields:
            current = task.reviewed.incoming._file_scope
            if file_scope is not None and file_scope != current:
                raise ValueError("Field IDs in a batch must share a tenant, source and version")
            file_scope = current
        # Streaming inputs contribute one retained entry per distinct layout.
        row_count += len(layouts) if type(rows) is ColumnPages else len(rows)
        name_count += len(names)
        if row_count > 1024 or name_count > 256:
            raise ValueError("Limit the file to 1024 rows and 256 header scores")
        instruction, codes = _prompt(selection, brief=brief)
        if names:
            queries.append(HeaderQuery(instruction, names, codes))
        prepared.append((selection, names, layouts, plans, codes))
    results = score_batch(tuple(queries)) if queries else ()
    if type(results) not in (list, tuple) or len(results) != len(queries):
        raise ValueError("Expected one set of header scores per task")
    if queries and similarity is not None:
        for query, scores in zip(queries, results, strict=True):
            _validate_scores(query.names, query.codes, scores)
        groups = []
        for selection, names, *_ in prepared:
            if names:
                examples = tuple(selection.example.fields[p - 1][0] for p in selection.positions)
                groups.append((selection.targets, examples, names))
        results = similarity._adjust(groups, results)
    remaining = iter(results)
    return tuple(_resolve(*plan, next(remaining) if plan[1] else {}) for plan in prepared)


def _validate_scores(names, codes, scores):
    if type(scores) is not dict or set(scores) != set(names):
        raise ValueError("Need exactly one score vector per source name")
    for vector in scores.values():
        if (
            type(vector) not in (list, tuple)
            or len(vector) != len(codes)
            or not all(type(x) in (int, float) and -1e6 <= x <= 1e6 for x in vector)
        ):
            raise ValueError("Invalid column scores")


def _resolve(selection, names, layouts, plans, codes, scores):
    _validate_scores(names, codes, scores)
    gap = math.inf
    by_layout = {}
    for component, choices in plans:
        chosen, distance = _best(choices, scores)
        gap = min(gap, distance)
        for layout in component:
            selected = tuple(next(name for name in layout if name in group) for group in chosen)
            by_layout[layout] = SuggestedLayout(layout, selected)
    return FileSuggestions(
        selection.targets,
        tuple(by_layout[k] for k in layouts),
        len(names),
        gap if math.isfinite(gap) else None,
    )
