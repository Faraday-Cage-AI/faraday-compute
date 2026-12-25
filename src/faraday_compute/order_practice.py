"""Paired stock and QA decisions. One inventory scenario stays in one partition."""

from collections import Counter, deque
from itertools import product
from random import Random
from string import ascii_uppercase

from .local_lora.orders import HEADER, parse
from .reviewed_uploads import Example
from .source_data import SourceStore, encode, sha
from .source_models import DatasetSpec

# The policy is constant. Only the description of the order changes. Each
# split has its own phrasing, chosen before looking at stock, grade or label.
_NOTES = {
    "train": (
        "Order for {Order} units. Stock is {Stock}, with {Reserved} reserved. QA grade {QA}.",
        "QA graded this lot {QA}. We have {Stock} on hand and {Reserved} set aside. "
        "The customer needs {Order}.",
        "Of {Stock} units in stock, {Reserved} are reserved. Can we fill an order for "
        "{Order} with a QA rating of {QA}?",
        "The order calls for {Order}. The lot is graded {QA} by QA. The warehouse counts "
        "{Stock} units, including {Reserved} already committed.",
        "We have reserved {Reserved} out of {Stock} units. The request is for {Order}. "
        "Quality grade {QA}.",
        "Quality check returned {QA}. There are {Stock} units on the shelf. "
        "Keep {Reserved} for other orders. This order needs {Order}.",
    ),
    "dev": (
        "A buyer wants {Order} units from a grade {QA} lot. Of the {Stock} in the warehouse, "
        "{Reserved} belong to other customers.",
        "Can dispatch use this lot for {Order} units? QA marked it {QA}. "
        "The count of {Stock} includes {Reserved} earmarked for other jobs.",
        "Set aside {Reserved} from the {Stock} we counted. "
        "The next ticket requests {Order} from this QA grade {QA} batch.",
    ),
    "test": (
        "The picking slip lists {Order} units. The bin contains {Stock} in total, "
        "including {Reserved} held for another shipment. The inspection grade is {QA}.",
        "The inspector recorded grade {QA} for this batch. A request for {Order} just "
        "arrived. The ledger shows {Stock} on hand and commitments of {Reserved}.",
        "Warehouse count came to {Stock} before deducting the {Reserved} promised elsewhere. "
        "Can the team send {Order} units from a lot rated {QA} by quality control?",
    ),
}


def order_decision(prompt: str) -> str | None:
    """Return a decision only for a complete worksheet with the exact release policy."""
    # A worksheet alone says nothing about a company's release policy.
    if not prompt.startswith(HEADER):
        return None
    order = parse(prompt)
    if order is None:
        return None
    return release_label(order)


def release_label(order):
    release = order.qa in ("A", "B") and order.stock - order.reserved >= order.order
    return "ship" if release else "hold"


def matches_rule(prompt: str, expected: str) -> bool:
    decision = order_decision(prompt)
    return decision is not None and expected == decision


def _scenarios(seed):
    """Interleave fresh inventory scenarios by the usual 60/20/20 group split.

    Choose scenarios before assigning stock, QA or labels. Never inspect or move
    any saved examples. Paging consumes the same prefix for every request.
    """
    split = DatasetSpec(
        name="orders",
        snapshot_ids=["0" * 64],
        input_field="prompt",
        target_field="answer",
        group_field="group",
    )
    rng = Random(f"order-checks-v1/scenarios/{seed}")
    units = iter(rng.sample(range(100, 10100), 10000))
    buckets = {key: deque() for key in ("train", "dev", "test")}
    for key in ("train", "dev", "test", "train", "train") * 50:
        while not buckets[key]:
            amount = next(units)
            reserved = rng.randint(20, 5000)
            group = sha(encode(["order-checks-v1", amount, reserved]))
            buckets[SourceStore._split(group, split)].append((amount, reserved, group))
        yield key, *buckets[key].popleft()


def order_practice(spec):
    """Change just QA or stock within each group. No lookups or model calls."""
    rng = Random(f"order-checks-v1/{spec.seed}")
    # Each full deck in a partition exercises all blocked grades.
    blocked = list(ascii_uppercase[2:])
    rng.shuffle(blocked)
    seen = Counter()
    rows = []
    for index, (partition, units, reserved, group) in enumerate(_scenarios(spec.seed)):
        if index * 4 >= spec.offset + spec.count:
            break
        position = seen[partition]
        seen[partition] += 1
        # Use each note for both passing grades in turn. Rotate on each deck
        # without advancing the worksheet RNG or changing pagination.
        notes = _NOTES[partition]
        note = notes[(position // 2 + position // len(blocked)) % len(notes)]
        allowed = "AB"[(position + position // len(blocked)) % 2]
        denied = blocked[position % len(blocked)]
        # Both stock levels cover the order before subtracting reservations.
        # One level sits at the boundary and the other is comfortably away.
        cutoff = units + reserved
        gap = rng.randint(2, min(500, reserved))
        low, high = (cutoff - 1, cutoff + gap) if rng.randrange(2) else (cutoff - gap, cutoff)
        fields = ["Stock", "Order", "Reserved", "QA"]
        rng.shuffle(fields)
        cases = list(product((allowed, denied), (low, high)))
        rng.shuffle(cases)
        if index * 4 < spec.offset:
            continue
        for grade, stock in cases:
            values = {"Order": units, "Reserved": reserved, "Stock": stock, "QA": grade}
            prompt = HEADER + (
                note.format(**values)
                if spec.varied_wording
                else " | ".join(f"{k} {values[k]}" for k in fields)
            )
            ship = grade == allowed and stock == high
            rows.append(
                Example(
                    row=spec.offset + len(rows) + 1,
                    group=group,
                    prompt=prompt,
                    answer="ship" if ship else "hold",
                    rejected=("hold" if ship else "ship") if spec.pairs else None,
                )
            )
    return {
        "recipe": spec.model_dump(),
        "version": "order-notes-v1" if spec.varied_wording else "order-checks-v1",
        "evidence_kind": "synthetic",
        "count": len(rows),
        "edge_cases": len(rows) // 2,
        "labels": dict(Counter(r.answer for r in rows)),
        "metric": "exact_match",
        "rows": [r.model_dump(exclude_none=True) for r in rows],
        "model_requests": 0,
    }
