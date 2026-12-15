"""Use explicit same-source reviews to prune impossible column assignments."""

import re
from dataclasses import dataclass

from .quantity_consistency import _covers
from .quantity_layouts import ReviewedLayout
from .quantity_references import QuantityRow

_ID = re.compile(r"[a-zA-Z0-9][a-zA-Z0-9.:_/-]{0,127}")


@dataclass(frozen=True, slots=True, kw_only=True)
class SourceFields:
    """Exact header to field IDs from a trusted connector, scoped to one task."""

    tenant: str
    source: str
    workflow: str
    version: str
    columns: tuple[tuple[str, str], ...]

    def __post_init__(self):
        if any(type(s) is not str or not _ID.fullmatch(s) for s in self._scope):
            raise ValueError("Expected a tenant, source, workflow and schema version")
        if type(self.columns) is not tuple or not 1 <= len(self.columns) <= 128:
            raise ValueError("Expected IDs for 1 to 128 distinct source names")
        seen = set()
        for pair in self.columns:
            if type(pair) is not tuple or len(pair) != 2:
                raise ValueError("Expected header and field ID pairs")
            name, identity = pair
            QuantityRow(((name, 0),))
            if type(identity) is not str or not _ID.fullmatch(identity) or name in seen:
                raise ValueError("Each source name needs one valid field ID")
            seen.add(name)

    @property
    def _scope(self):
        return self.tenant, self.source, self.workflow, self.version

    @property
    def _file_scope(self):
        return self.tenant, self.source, self.version


@dataclass(frozen=True, slots=True, kw_only=True)
class ReviewedFields:
    """Carry reviewed choices across display name changes in a single schema.

    Both catalogs must come from the authorized source. Names and field IDs
    are matched exactly. No IDs or source metadata are sent to the model.
    """

    reviews: tuple[ReviewedLayout, ...]
    original: SourceFields
    incoming: SourceFields

    def _roles(self, targets, layouts):
        if type(self.original) is not SourceFields or type(self.incoming) is not SourceFields:
            raise ValueError("Expected original and incoming source fields")
        if self.original._scope != self.incoming._scope:
            raise ValueError("Field IDs cannot cross tenant, source, workflow or version")
        original = _reviewed_roles(self.reviews, targets)
        before = _index(self.original, (r.headers for r in self.reviews))
        after = _index(self.incoming, layouts)
        by_id = {}
        for name, role in original.items():
            if by_id.setdefault(before[name], role) != role:
                raise ValueError("Conflicting reviews of the same field ID")
        roles = {}
        unknown = set()
        for name, identity in after.items():
            if name in before and before[name] != identity:
                raise ValueError("A reviewed source name changed field ID")
            if identity in by_id:
                roles[name] = by_id[identity]
            elif identity in unknown:
                # Independent names for the same unknown field could receive
                # different roles in separate layouts. Require a review first.
                raise ValueError("Review the aliases of an unknown field ID")
            else:
                unknown.add(identity)
        return roles


def _index(fields, layouts):
    index = dict(fields.columns)
    names = set()
    for layout in layouts:
        names.update(layout)
        if any(h not in index for h in layout):
            raise ValueError("Missing field ID for a source name")
        if len({index[h] for h in layout}) != len(layout):
            raise ValueError("Repeated field ID in one layout")
    if names != index.keys():
        raise ValueError("Unexpected field ID outside the supplied layouts")
    return index


def _reviewed_roles(reviews, targets):
    if type(reviews) is not tuple or len(reviews) > 64:
        raise ValueError("Supply a tuple of up to 64 reviewed layouts")
    roles = {}
    for review in reviews:
        if type(review) is not ReviewedLayout or review.targets != targets:
            raise ValueError("Reviewed layouts must match the ordered targets")
        if not review.canonical_order:
            raise ValueError("Reusing names requires an order-independent review")
        assigned = {name: index for index, name in enumerate(review.columns)}
        for name in review.headers:
            # An omitted header cannot later be assigned a target in this task.
            role = assigned.get(name, -1)
            if roles.setdefault(name, role) != role:
                raise ValueError("Conflicting reviews of the same source name")
            if len(roles) > 128:
                raise ValueError("Limit reviews to 128 distinct headers")
    return roles


def _options_for_role(layouts, roles, role, limit):
    # A name selected in one layout must be selected wherever it occurs.
    # Remove satisfied layouts and their other names before enumerating covers.
    fixed = set()
    blocked = {name for name, index in roles.items() if index != role}
    remaining = []
    for layout in layouts:
        selected = [name for name in layout if roles.get(name) == role]
        if len(selected) > 1:
            raise ValueError("Two reviewed names for one target in a layout")
        if selected:
            fixed.add(selected[0])
            blocked.update(layout)
        else:
            remaining.append(layout)
    reduced = [tuple(h for h in layout if h not in blocked) for layout in remaining]
    covers = _covers(reduced, limit=limit)
    if covers is None:
        raise ValueError("Too many candidate column sets")
    if not covers:
        raise ValueError("No consistent column assignment")
    return [cover.union(fixed) for cover in covers]


def _disjoint_masks(left, right):
    """For each choice on the left, one bit per compatible choice on the right."""
    blockers = {}
    for i, option in enumerate(right):
        for name in option:
            blockers[name] = blockers.get(name, 0) | (1 << i)
    all_bits = (1 << len(right)) - 1
    for option in left:
        allowed = all_bits
        for name in option:
            allowed &= ~blockers.get(name, 0)
        yield allowed


def _supported(choices):
    """Retain only options in at least one complete assignment of distinct names.

    There are two or three roles. For each compatible pair, a bit intersection
    tests every third-role option at once. No cubic enumeration of assignments.
    """
    first, second = choices[:2]
    third = choices[2] if len(choices) == 3 else [frozenset()]
    with_second = _disjoint_masks(first, second)
    with_third = _disjoint_masks(first, third)
    second_third = list(_disjoint_masks(second, third))
    use_a = use_b = use_c = 0
    for i, (bs, cs) in enumerate(zip(with_second, with_third, strict=True)):
        while bs and cs:
            bit = bs & -bs
            bs ^= bit
            common = cs & second_third[bit.bit_length() - 1]
            if common:
                use_a |= 1 << i
                use_b |= bit
                use_c |= common
    if not use_a:
        raise ValueError("No consistent column assignment")
    masks = (use_a, use_b, use_c)
    return [
        [choice for i, choice in enumerate(options) if masks[role] & (1 << i)]
        for role, options in enumerate(choices)
    ]


def _constrain(layouts, roles, count, limit):
    choices = _supported([_options_for_role(layouts, roles, role, limit) for role in range(count)])
    # Names in every valid cover of a role have constant contributions to
    # every ranking. Names absent from all covers can never be selected.
    uncertain = set()
    for options in choices:
        possible = set.union(set(), *options)
        forced = options[0].intersection(*options[1:])
        uncertain.update(possible - forced)
    return choices, uncertain
