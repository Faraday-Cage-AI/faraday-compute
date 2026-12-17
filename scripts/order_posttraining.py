"""Create disjoint synthetic order splits and grade blind ship/hold predictions offline.

No provider access is required. Training cases are grouped by order quantity.
Score both members of a pair to catch models that always release QA-approved orders.
"""

import argparse
import hashlib
import json
import random
import re
from collections import Counter, defaultdict
from pathlib import Path

INSTRUCTION = (
    "Return ship only if QA is A or B and Stock minus Reserved covers the Order. "
    "Otherwise return hold. Label only."
)
SPLIT_COUNTS = {"raw": 64, "stress": 512, "dev": 384, "train": 6144}


def sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def encode(rows):
    return "".join(json.dumps(r, sort_keys=True) + "\n" for r in rows).encode()


def generate(seed: int, exclude=()):
    """Exclusions are previously used order quantities, without any customer text."""
    rng = random.Random(seed)
    used = set(exclude)
    if any(type(v) is not int or v < 0 for v in used):
        raise ValueError("Expected nonnegative order quantities")
    if (
        len(used.intersection(range(4100, 9901))) > 5801 - 32
        or len(used.intersection(range(1200, 9851))) > 8651 - 1792
    ):
        raise ValueError("Insufficient new quantities for the requested split")

    def fresh(lo, hi):
        while (qty := rng.randint(lo, hi)) in used:
            continue
        used.add(qty)
        return qty

    def layout():
        return rng.sample(["Stock", "Order", "QA", "Reserved"], 4)

    def case(q, qty, stock, res, keys):
        vals = {"QA": q, "Order": qty, "Stock": stock, "Reserved": res}
        prompt = INSTRUCTION + "\n" + " | ".join(f"{k} {vals[k]}" for k in keys)
        dec = "ship" if q in ("A", "B") and res + qty <= stock else "hold"
        return {
            "input": prompt,
            "id": sha(prompt.encode())[:24],
            "task": "release",
            "expected": dec,
        }

    def paired():
        out = []
        for j in range(32):
            qty = fresh(4100, 9900)
            res = rng.randint(45, 929)
            grade = rng.choice("AB")
            fields = layout()
            enough = qty + res + (0 if j % 2 == 0 else rng.choice([0, 1, 10, 14]))
            bad, deficit = (
                (grade, [1, 2, 13, 100][j // 2 % 4]) if j % 2 == 0 else (rng.choice("CD"), 0)
            )
            out.extend(
                [
                    case(grade, qty, enough, res, fields),
                    case(bad, qty, enough - deficit, res, fields),
                ]
            )
        rng.shuffle(out)
        return out

    def mixed(n, stress=False):
        out = []
        for j in range(n // 4):
            qty = fresh(1200, 9850)
            res = rng.randint(14, 984)
            grade = rng.choice("AB")
            fail = rng.choice("CD")
            gaps = [1, 2, 3, 5, 8, 9, 10, 11, 13, 21, 40, 99, 100, 101, 200, rng.randint(1, 630)]
            if stress:
                gaps = [1, 2, 13, 100, 4, 17, 39, 66, 118, 272, 407]
            delta = gaps[j % len(gaps)] if stress else rng.choice(gaps)
            more = rng.choice(gaps)
            # In each pair a single change in quantity or grade flips the answer.
            fields = layout()
            out.append(case(grade, qty, qty + res, res, fields))
            if j % 2:
                out.append(case(grade, qty, qty + res - delta, res, fields))
            else:
                out.append(case(grade, qty, qty + res, res + delta, fields))
            fields = layout()
            out.append(case(grade, qty, qty + res + more, res, fields))
            out.append(case(fail, qty, qty + res + more, res, fields))
        rng.shuffle(out)
        return out

    return {"raw": paired(), "stress": mixed(512, True), "dev": mixed(384), "train": mixed(6144)}


def parse(prompt):
    guide, _, body = prompt.partition("\n")
    fields = body.split(" | ")
    if (
        guide != INSTRUCTION
        or len(fields) != 4
        or not all(
            re.fullmatch(r"(?:QA [ABCD]|(?:Order|Reserved|Stock) [0-9]{1,6})", s) for s in fields
        )
    ):
        raise ValueError("Unexpected raw order")
    d = dict(s.split() for s in fields)
    if len(d) != 4:
        raise ValueError("Duplicate field")
    return d["QA"], (int(d["Stock"]), int(d["Reserved"]), int(d["Order"]))


def prepare(dest: Path, seed: int, exclude=()):
    groups = generate(seed, exclude)
    dest.mkdir(mode=0o700, parents=True, exist_ok=False)
    worker = dest / "worker"
    worker.mkdir()
    hashes = {}
    for name, rows in groups.items():
        if name in ("raw", "stress"):
            (dest / f"{name}-answers.json").write_text(json.dumps({x["id"]: x for x in rows}))
            rows = [{k: v for k, v in x.items() if k != "expected"} for x in rows]
        data = encode(rows)
        (worker / f"{name}.jsonl").write_bytes(data)
        hashes[name] = sha(data)
    (dest / "manifest.json").write_text(json.dumps({"seed": seed, "hashes": hashes}, indent=2))


def grade(answers, predictions):
    """Require exact coverage. Truncation, errors and extra text earn no credit."""
    if not answers:
        raise ValueError("Missing test cases")
    seen = set()
    scores = Counter()
    categories = defaultdict(Counter)
    correct_by_group = defaultdict(list)
    for row in predictions:
        ident = row["id"]
        if ident not in answers or ident in seen:
            raise ValueError("Unexpected or duplicate prediction")
        seen.add(ident)
        x = answers[ident]
        if ident != sha(x["input"].encode())[:24]:
            raise ValueError("Input mismatch")
        qa, (stock, reserved, order) = parse(x["input"])
        gap = stock - reserved - order
        kind = (
            "qa" if qa in ("C", "D") else "short" if gap < 0 else "tie" if gap == 0 else "surplus"
        )
        truth = "hold" if kind in ("qa", "short") else "ship"
        if x["expected"] != truth:
            raise ValueError("Incorrect ground truth")
        raw = row["text"].strip().casefold() if row.get("finish") == "stop" else ""
        ok = raw == truth
        correct_by_group[order].append(ok)
        counts = dict(
            n=1,
            correct=int(ok),
            false_release=int(truth == "hold" and raw == "ship"),
            missed_ship=int(truth == "ship" and raw == "hold"),
            invalid=int(raw not in ("ship", "hold")),
        )
        categories[kind].update(counts)
        scores.update(counts)
    if seen != answers.keys():
        raise ValueError("Incomplete coverage")
    return {
        **scores,
        "groups": len(correct_by_group),
        "groups_correct": sum(all(items) for items in correct_by_group.values()),
        "slices": dict(categories),
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="action", required=True)
    init = sub.add_parser("prepare")
    init.add_argument("output", type=Path)
    init.add_argument("--seed", type=int, required=True)
    init.add_argument(
        "--exclude", type=Path, help="JSON array of quantities from earlier experiments"
    )
    score = sub.add_parser("score")
    score.add_argument("answers", type=Path)
    score.add_argument(
        "predictions", type=Path, help="JSONL with id, text and finish for each order"
    )
    args = parser.parse_args()
    if args.action == "prepare":
        prepare(
            args.output, args.seed, json.loads(args.exclude.read_text()) if args.exclude else ()
        )
    else:
        print(
            json.dumps(
                grade(
                    json.loads(args.answers.read_text()),
                    [json.loads(line) for line in args.predictions.read_text().splitlines()],
                ),
                indent=2,
            )
        )


if __name__ == "__main__":
    main()
