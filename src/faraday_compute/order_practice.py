"""Paired stock and QA decisions. One inventory scenario stays in one partition."""

from collections import Counter, deque
from itertools import product
from random import Random
from string import ascii_uppercase

from .local_lora.orders import HEADER, parse
from .reviewed_uploads import Example
from .source_data import SourceStore, encode, sha
from .source_models import DatasetSpec


def order_decision(prompt: str) -> str | None:
    """Return a decision only for a complete worksheet with the exact release policy."""
    # A worksheet alone says nothing about a company's release policy.
    if not prompt.startswith(HEADER):
        return None
    order = parse(prompt)
    if order is None:
        return None
    release = order.qa in "AB" and order.stock - order.reserved >= order.order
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
            prompt = HEADER + " | ".join(f"{k} {values[k]}" for k in fields)
            rows.append(
                Example(
                    row=spec.offset + len(rows) + 1,
                    group=group,
                    prompt=prompt,
                    answer="ship" if grade == allowed and stock == high else "hold",
                )
            )
    return {
        "recipe": spec.model_dump(),
        "version": "order-checks-v1",
        "evidence_kind": "synthetic",
        "count": len(rows),
        "edge_cases": len(rows) // 2,
        "labels": dict(Counter(r.answer for r in rows)),
        "metric": "exact_match",
        "rows": [r.model_dump(exclude_none=True) for r in rows],
        "model_requests": 0,
    }
