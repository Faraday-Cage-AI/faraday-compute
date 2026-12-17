"""Verifiable structured-serving study. All case data is synthetic.

There are two interfaces. The generator and grader see labels. A serving worker
gets only a task name, original request and tenant, never a label or case ID.
"""

import hashlib
import json
import random
import re
from dataclasses import dataclass, replace

from .traffic import arrivals
from .traffic_cli import Case, cases, workload

LABELS = {
    "release": ("hold", "ship"),
    "available": ("hold", "ship"),
    "quality": ("inspect", "accept"),
    "build": ("block", "promote"),
    "support": ("wait", "escalate"),
    "freight": ("split", "load"),
}
SYMBOLS = "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz"


@dataclass(frozen=True)
class Record:
    # A lookup has a candidate for each row. Decisions have one candidate.
    features: tuple[str, ...]
    rows: tuple[tuple[str, int], ...] = ()


def _rank_pair(a: int, b: int) -> tuple[str, str]:
    """Bound two quantities for a fixed schema. No direction or verdict is supplied."""
    # A common offset preserves equalities and order. Clipping can only affect
    # opposite ends of the scale because the offset straddles the midpoint.
    offset = (a + b) // 2 - 5 - (a + b) % 5
    return tuple(SYMBOLS[max(0, min(15, v - offset))] for v in (a, b))


def encode(kind: str, prompt: str) -> Record:
    """Encode a validated generated request. This is not a free-text parser."""
    body = prompt.splitlines()[-1]
    if kind == "lookup":
        lines = prompt.splitlines()
        left, right = re.findall(r"SKU-\d{5}-\d+", lines[0])
        rows = []
        for line in lines[1:]:
            sku, units = line.split(" | ")
            rows.append((sku, int(units.removesuffix(" units"))))
        if not 2 <= len(rows) <= 24 or len(set(k for k, v in rows)) != len(rows) or left == right:
            raise ValueError("expected distinct lookup rows")
        # A bijection, independent of row order and which keys are requested.
        # The model must match symbols. No selected row position enters a feature.
        keys = sorted((k for k, _ in rows), key=lambda s: hashlib.sha256(s.encode()).digest())
        token = dict(zip(keys, SYMBOLS, strict=False))
        return Record(
            tuple("L" + token[left] + token[right] + token[k] for k, _ in rows), tuple(rows)
        )
    if kind == "release":
        d = dict(field.split() for field in body.split(" | "))
        tag = "R" + d["QA"]
        a, b = int(d["Stock"]) - int(d["Reserved"]), int(d["Order"])
    elif kind == "available":
        a, b = map(int, re.findall(r"\d+", body))
        tag = "AA"
    else:
        data = json.loads(body)
        if kind == "quality":
            tag = "Q" + data["certificate"]
            a, b = data["tolerance_um"], abs(data["measured_um"] - data["nominal_um"])
        elif kind == "build":
            # The second symbol encodes both flags, independently of coverage.
            tag = (
                "B"
                + {"approved": ("A", "B"), "pending": ("C", "D")}[data["review"]][
                    bool(data["failures"])
                ]
            )
            a, b = data["coverage_bp"], data["minimum_bp"]
        elif kind == "support":
            tag = "S" + {"open": "A", "closed": "B", "paused": "C"}[data["state"]]
            a, b = data["now_min"] - data["created_min"], data["sla_min"]
        elif kind == "freight":
            tag = "F" + {"cleared": "A", "restricted": "B"}[data["lane"]]
            a, b = data["limit_kg"] - data["tare_kg"], data["count"] * data["kg_each"]
        else:
            raise ValueError("unknown task")
    return Record((tag + "".join(_rank_pair(a, b)),))


def render(kind: str, record: Record, classes: list[int]) -> str:
    """Only render a valid prediction. Abstentions and duplicate pointers fail."""
    if len(classes) != len(record.features):
        raise ValueError("invalid prediction count")
    if kind != "lookup":
        return LABELS[kind][classes[0]] if classes[0] in (0, 1) else ""
    if classes.count(1) != 1 or classes.count(2) != 1:
        return ""
    items = []
    for label in (1, 2):
        key, qty = record.rows[classes.index(label)]
        items.append(dict(sku=key, units=qty))
    return json.dumps(items, separators=(",", ":"))


def examples(case: Case):
    """Training only. Convert reference text into per-candidate supervision."""
    x = encode(case.kind, case.prompt)
    if not x.rows:
        return [(x.features[0], LABELS[case.kind].index(case.answer))]
    expected = json.loads(case.answer)
    order = {v["sku"]: j + 1 for j, v in enumerate(expected)}
    return [(feat, order.get(key, 0)) for feat, (key, _) in zip(x.features, x.rows, strict=True)]


def _extra(i, rng, tenant):
    kind = rng.choice(("quality", "support", "build", "freight"))
    diff = rng.choice([0, 1, -1, rng.randint(-5, 5), rng.randint(-80, 80)])
    if kind == "quality":
        nom = rng.randint(10000, 99999)
        tol = rng.randint(90, 1400)
        value = nom + rng.choice((-1, 1)) * (tol + diff)
        cert = rng.choice("AAABBC")
        fields = dict(nominal_um=nom, tolerance_um=tol, measured_um=value, certificate=cert)
        yes = cert in {"A", "B"} and nom - tol <= value <= nom + tol
        question = (
            "Return accept for certificate A or B with dimension in the "
            "inclusive tolerance band. Otherwise inspect. Label only."
        )
    elif kind == "build":
        target = rng.randrange(6500, 9500)
        measured = target + diff
        review = rng.choice(("approved", "approved", "approved", "pending"))
        fail = rng.choice((0, 0, 0, rng.randint(1, 32)))
        fields = dict(failures=fail, review=review, coverage_bp=measured, minimum_bp=target)
        yes = not fail and review == "approved" and measured >= target
        question = (
            "Return promote if review is approved, no tests failed and "
            "coverage meets the minimum. Otherwise block. Label only."
        )
    elif kind == "support":
        sla = rng.choice((120, 240, 480, 1440))
        created = rng.randrange(100000, 900000)
        state = rng.choice(("open", "open", "open", "paused", "closed"))
        now = created + sla + diff
        fields = dict(sla_min=sla, state=state, created_min=created, now_min=now)
        yes = state == "open" and created + sla < now
        question = (
            "Return escalate for open cases past the SLA deadline. At "
            "the deadline or otherwise return wait. Label only."
        )
    else:
        tare = rng.randint(400, 7000)
        count = rng.randint(3, 80)
        kg = rng.randint(50, 500)
        lane = rng.choice(("cleared", "cleared", "cleared", "restricted"))
        limit = tare + count * kg + diff
        fields = dict(lane=lane, tare_kg=tare, limit_kg=limit, count=count, kg_each=kg)
        yes = lane == "cleared" and count * kg + tare <= limit
        question = (
            "Return load if the lane is cleared and the loaded weight "
            "including tare is within the limit. Otherwise split. Label only."
        )
    fields["reference"] = f"{rng.getrandbits(48):012x}-{i}"
    items = list(fields.items())
    rng.shuffle(items)
    return Case(
        kind,
        question + "\n" + json.dumps(dict(items), separators=(",", ":")),
        LABELS[kind][yes],
        8,
        tenant,
    )


def varied(n, seed):
    rng = random.Random(seed)
    return [
        case if rng.random() < 0.48 else _extra(i, rng, case.tenant)
        for i, case in enumerate(cases(n, seed + 103, True))
    ]


def boundary(n, seed):
    """Cover the whole release schema, especially equality and close calls."""
    rng = random.Random(seed)
    result = []
    for i in range(n):
        order = rng.randint(500, 95000)
        reserved = rng.randint(0, 3500)
        grade = rng.choice("ABCD")
        gap = rng.choice((-1, 0, 1, rng.randint(-24, 24), rng.randint(-450, 500)))
        stock = order + reserved + gap
        parts = [f"Order {order}", f"Reserved {reserved}", f"QA {grade}", f"Stock {stock}"]
        rng.shuffle(parts)
        prompt = (
            "Return ship only if QA is A or B and Stock minus Reserved covers the Order. "
            "Otherwise return hold. Label only.\n" + " | ".join(parts)
        )
        flag = grade in ("A", "B") and gap >= 0
        result.append(Case("release", prompt, "ship" if flag else "hold", 8, i % 4))
    return result


def refit_cases(seed: int):
    """Cross QA grades with small surpluses and shortages, then sample extra lookups."""
    for i, item in enumerate(boundary(40 * 4 * 5 * 10, seed + 91)):
        gap = i % 40 - 20
        grade = "ABCD"[(i // 40) % 4]
        order = 9000 + 5 * (i // 800) + ((i // 160) % 5) + i * 10
        reserved = 2000 + i % 37
        body = f"Stock {order + reserved + gap} | QA {grade} | Order {order} | Reserved {reserved}"
        prompt = item.prompt.splitlines()[0] + "\n" + body
        target = "ship" if gap >= 0 and grade in ("A", "B") else "hold"
        yield replace(item, prompt=prompt, answer=target)
    yield from (x for x in cases(14000, seed + 89, True) if x.kind == "lookup")


def stream(shape: str, rps: int, seconds: int, seed: int):
    """Replay independently shifted 8 RPS workspaces, or one synchronized rush."""
    if rps < 1 or rps % 8 or seconds < 1 or rps * seconds > 100_000:
        raise ValueError("invalid replay size")
    if shape == "original":
        if (seconds, rps, seed) != (120, 32, 60871):
            raise ValueError("fixed reference stream")
        return workload(seconds, 8, seed, True, "together")
    if shape not in ("orders", "varied", "rush", "boundary"):
        raise ValueError("unknown traffic")
    generate = {"varied": varied, "boundary": boundary}.get(shape, lambda n, s: cases(n, s, True))
    windows = []
    for tenant in range(rps // 8):
        stream_seed = seed + tenant * 4571
        items = generate(seconds * 8, stream_seed)
        times = arrivals(len(items), seconds, seed=stream_seed + 31)
        shift = 0 if shape == "rush" else seconds * tenant / (rps // 8)
        windows.extend(
            (((t + shift) % seconds), tenant, j, replace(x, tenant=tenant))
            for j, (t, x) in enumerate(zip(times, items, strict=True))
        )
    windows.sort()
    return [e[0] for e in windows], [e[-1] for e in windows]
