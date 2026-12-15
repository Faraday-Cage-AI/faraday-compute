"""Use explicit same-source reviews to prune impossible column assignments."""

from .quantity_consistency import _covers
from .quantity_layouts import ReviewedLayout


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
