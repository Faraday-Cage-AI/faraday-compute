"""Create disjoint synthetic order splits and grade blind ship/hold predictions offline.

No provider access is required. Training cases are grouped by order quantity.
Score both members of a pair to catch models that always release QA-approved orders.
"""

import argparse
import hashlib
import json
import random
import re
import sys
from collections import Counter, defaultdict
from decimal import Decimal
from itertools import product
from operator import mul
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


def generate(seed: int, exclude=()):
    """Exclusions are previously used order quantities, without any customer text."""
    rng = random.Random(seed)
    exclude = tuple(exclude)
    if any(type(v) is not int or v < 0 for v in exclude):
        raise ValueError("Expected nonnegative order quantities")
    used = set(exclude)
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


def validate_threshold(value):
    if value is not None and (type(value) is not int or not 1 <= value <= SPLIT_COUNTS["raw"]):
        raise ValueError("Expected min_raw_correct between 1 and 64")


def studio_sample(training):
    """Give Studio 128 complete groups from the shuffled training split only."""
    groups = {}
    rows = []
    for item in training:
        _, (_, _, quantity) = parse(item["input"])
        if quantity not in groups and len(groups) >= 128:
            continue
        group = groups.setdefault(quantity, str(len(groups) + 1))
        rows.append({"group": group, "input": item["input"], "expected": item["expected"]})
    return rows


def blind(rows):
    return [{k: v for k, v in row.items() if k != "expected"} for row in rows]


def prepare(dest: Path, seed: int, exclude=(), *, min_raw_correct=None):
    validate_threshold(min_raw_correct)
    exclude = tuple(exclude)
    groups = generate(seed, exclude)
    dest.mkdir(mode=0o700, parents=True, exist_ok=False)
    worker = dest / "worker"
    worker.mkdir()
    # Per-input IDs would let Studio split variations of one order across partitions.
    (dest / "studio-orders.jsonl").write_bytes(encode(studio_sample(groups["train"])))
    hashes = {}
    for name, rows in groups.items():
        if name in ("raw", "stress"):
            (dest / f"{name}-answers.json").write_text(json.dumps({x["id"]: x for x in rows}))
            rows = blind(rows)
        data = encode(rows)
        (worker / f"{name}.jsonl").write_bytes(data)
        hashes[name] = sha(data)
    dev_inputs = encode(blind(groups["dev"]))
    (dest / "dev-inputs.jsonl").write_bytes(dev_inputs)
    manifest = {"seed": seed, "hashes": hashes, "excluded": sorted(set(exclude))}
    if min_raw_correct is not None:
        manifest["min_raw_correct"] = min_raw_correct
    metadata = json.dumps(manifest, indent=2).encode()
    (dest / "manifest.json").write_bytes(metadata)
    template = {
        "manifest_sha256": sha(metadata),
        "input_sha256": hashes["raw"],
        "mode": "raw",
        "model": "",
        "cost_usd": "",
        "predictions": [],
    }
    (dest / "raw-receipt-template.json").write_text(json.dumps(template, indent=2))
    dev = dict(template, mode="dev", input_sha256=sha(dev_inputs))
    del dev["cost_usd"]
    (dest / "dev-receipt-template.json").write_text(json.dumps(dev, indent=2))


def grade(answers, predictions):
    """Require exact coverage. Truncation, errors and extra text earn no credit."""
    if not answers:
        raise ValueError("Missing test cases")
    seen = set()
    scores = Counter()
    categories = defaultdict(Counter)
    by_qa = defaultdict(Counter)
    by_boundary = defaultdict(Counter)
    by_reservation = defaultdict(Counter)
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
        # Keep independent views. A QA failure can also be a stock shortage.
        boundary = "short" if gap < 0 else "exact" if gap == 0 else "surplus"
        if not reserved:
            reservation = "none"
        elif stock < order:
            reservation = "already_short"
        else:
            reservation = "causes_shortage" if gap < 0 else "covered"
        by_qa[qa].update(counts)
        by_boundary[boundary].update(counts)
        by_reservation[reservation].update(counts)
        categories[kind].update(counts)
        scores.update(counts)
    if seen != answers.keys():
        raise ValueError("Incomplete coverage")
    return {
        **scores,
        "groups": len(correct_by_group),
        "groups_correct": sum(all(items) for items in correct_by_group.values()),
        "slices": dict(categories),
        "by_qa": dict(by_qa),
        "by_stock_boundary": dict(by_boundary),
        "by_reservation": dict(by_reservation),
    }


def read_jsonl(path):
    return [json.loads(line) for line in path.read_text().splitlines()]


def indexed(rows):
    by_id = {x["id"]: x for x in rows}
    if not rows or len(rows) != len(by_id):
        raise ValueError("Missing rows or duplicate IDs")
    return by_id


def proposes_release(prediction):
    return prediction.get("finish") == "stop" and prediction["text"].strip().casefold() == "ship"


def fit_check(dev, predictions):
    """Fit on complete development predictions. Only proposed releases can change."""
    grade(dev, predictions)
    pairs = [
        (parse(dev[p["id"]]["input"])[1], dev[p["id"]]["expected"] == "ship")
        for p in predictions
        if proposes_release(p)
    ]
    if len({ok for _, ok in pairs}) != 2:
        raise ValueError("Development releases need both correct and incorrect examples")
    # The constant hold rule can win a tie when numeric fields cannot distinguish QA.
    rejected = sum(ok for _, ok in pairs)
    best = (rejected, 0, 0)
    rule = dict(weights=[0, 0, 0], cut=1, n=len(pairs), missed=rejected, unsafe=0)
    for weights in product((-1, 0, 1), repeat=3):
        # Sweep cutoffs from high to low, admitting one tied group at a time.
        values = [(sum(map(mul, x, weights)), y) for x, y in pairs]
        positive = Counter(v for v, y in values if y)
        negative = Counter(v for v, y in values if not y)
        missed = positive.total()
        unsafe = 0
        for cut in sorted(positive.keys() | negative.keys(), reverse=True):
            missed -= positive[cut]
            unsafe += negative[cut]
            loss = (missed + unsafe, unsafe, sum(map(abs, weights)))
            if loss < best:
                best = loss
                rule = dict(
                    weights=list(weights), cut=cut, n=len(pairs), missed=missed, unsafe=unsafe
                )
    return rule


def checked_predictions(worker, dev_predictions, split, predictions):
    """Read only development labels and blind test inputs. Preserve failures and holds."""
    if split not in ("raw", "stress"):
        raise ValueError("Expected a blind test split")
    dev = indexed(read_jsonl(worker / "dev.jsonl"))
    rule = fit_check(dev, dev_predictions)
    excluded = {parse(row["input"])[1][-1] for row in dev.values()}
    blind = indexed(read_jsonl(worker / f"{split}.jsonl"))
    if indexed(predictions).keys() != blind.keys():
        raise ValueError("Test predictions must cover the entire split")
    results = []
    for p in predictions:
        row = blind[p["id"]]
        if "expected" in row or p["id"] != sha(row["input"].encode())[:24]:
            raise ValueError("Expected blind inputs with matching hashes")
        _, fields = parse(row["input"])
        if fields[-1] in excluded:
            raise ValueError("Development quantity in test data")
        if proposes_release(p) and sum(map(mul, fields, rule["weights"])) < rule["cut"]:
            p = dict(p, text="hold")
        results.append(p)
    return rule, results


def raw_experiment(dest):
    """Check file identity, blindness and partition separation before using any scores."""
    metadata = (dest / "manifest.json").read_bytes()
    manifest = json.loads(metadata)
    threshold = manifest.get("min_raw_correct")
    validate_threshold(threshold)
    answers = json.loads((dest / "raw-answers.json").read_text())
    prior = set()
    for name, size in SPLIT_COUNTS.items():
        data = (dest / "worker" / f"{name}.jsonl").read_bytes()
        if sha(data) != manifest["hashes"][name]:
            raise ValueError(f"Changed {name} inputs")
        rows = indexed([json.loads(line) for line in data.splitlines()])
        if len(rows) != size:
            raise ValueError(f"Incomplete {name} split")
        if name == "raw" and rows.keys() != answers.keys():
            raise ValueError("Raw order IDs differ from answer key")
        quantities = set()
        for ident, row in rows.items():
            if name == "raw":
                if set(row) != {"id", "input", "task"} or row["task"] != "release":
                    raise ValueError("Expected blind raw orders")
                if {k: v for k, v in answers[ident].items() if k != "expected"} != row:
                    raise ValueError("Raw order differs from answer key")
            _, (_, _, qty) = parse(row["input"])
            quantities.add(qty)
        if prior.intersection(quantities):
            raise ValueError("Order quantity reused across splits")
        prior.update(quantities)
    return answers, manifest["hashes"]["raw"], sha(metadata), threshold


def audit_raw(dest, receipts):
    """Compare raw receipts. Cost is the operator's total for the whole split, including errors."""
    answers, digest, manifest_digest, threshold = raw_experiment(dest)
    if len(receipts) < 2:
        raise ValueError("Supply base and candidate receipts")
    results = []
    labels = set()
    for receipt in receipts:
        if receipt.get("mode") != "raw" or receipt.get("input_sha256") != digest:
            raise ValueError("Expected raw predictions for the same input file")
        if receipt.get("manifest_sha256") != manifest_digest:
            raise ValueError("Experiment or threshold changed since preparation")
        label = receipt["model"]
        if not isinstance(label, str) or not label.strip() or label.strip() in labels:
            raise ValueError("Give each model or checkpoint a distinct label")
        labels.add(label.strip())
        cost = receipt["cost_usd"]
        if not isinstance(cost, str) or not re.fullmatch(r"[0-9]{1,12}(?:[.][0-9]{1,12})?", cost):
            raise ValueError("Expected a nonnegative decimal string for cost_usd")
        predictions = receipt["predictions"]
        if not isinstance(predictions, list):
            raise ValueError("Expected a list of predictions")
        report = grade(answers, predictions)
        correct = report["correct"]
        results.append(
            {
                "model": label.strip(),
                "cost_usd": cost,
                "usd_per_correct": format(Decimal(cost) / correct, "f") if correct else None,
                **report,
            }
        )
    base, candidate, *comparisons = results
    # All models saw precisely the same cases. A tie favors holding.
    counts = Counter(row["expected"] for row in answers.values())
    majority = "ship" if counts["ship"] > counts["hold"] else "hold"
    reasons = []
    if threshold is None:
        reasons.append("no_threshold")
    elif candidate["correct"] < threshold:
        reasons.append("below_threshold")
    if candidate["correct"] <= counts[majority]:
        reasons.append("no_gain_over_majority")
    if candidate["correct"] < base["correct"]:
        reasons.append("regression_from_base")
    if candidate["false_release"]:
        reasons.append("unsafe_release")
    if candidate["invalid"]:
        reasons.append("invalid_response")
    return {
        "input_sha256": digest,
        "manifest_sha256": manifest_digest,
        "majority": {"label": majority, "correct": counts[majority], "n": len(answers)},
        "base": base,
        "candidate": candidate,
        "comparisons": comparisons,
        "min_raw_correct": threshold,
        "blocked_by": reasons,
        "raw_check_passed": not reasons,
    }


def training_upload(training, additions):
    """Use new group IDs assigned to train. Preserve the existing Studio sample's split."""
    from faraday_compute.source_data import SourceStore
    from faraday_compute.source_models import DatasetSpec

    spec = DatasetSpec(
        name="orders",
        snapshot_ids=["0" * 64],
        input_field="prompt",
        target_field="answer",
        group_field="group",
    )

    def split(alias):
        # Same grouping contract as Studio upload.ts, before the server partitions the data.
        return SourceStore._split(sha(("faraday-upload-v1\0" + alias).encode()), spec)

    sample = studio_sample(training)
    if len({split(r["group"]) for r in sample}) != 3:
        raise ValueError("The Studio group split changed")
    names = (f"practice-{i}" for i in range(10000) if split(f"practice-{i}") == "train")
    groups = {}
    for row in additions:
        qty = parse(row["input"])[1][-1]
        if qty not in groups:
            groups[qty] = next(names)
        sample.append({"group": groups[qty], "input": row["input"], "expected": row["expected"]})
    return sample


def practice(experiment, receipt, output, *, studio=False):
    """Generate only from complete dev results. Never read either blind answer file."""
    metadata = (experiment / "manifest.json").read_bytes()
    manifest = json.loads(metadata)
    evidence = receipt.read_bytes()
    run = json.loads(evidence)
    if run.get("mode") != "dev" or run.get("manifest_sha256") != sha(metadata):
        raise ValueError("Use the unchanged development receipt template from this experiment")
    if not isinstance(run.get("model"), str) or not run["model"].strip():
        raise ValueError("Identify the model that answered the development orders")
    if "excluded" not in manifest:
        raise ValueError("Prepare a new experiment with saved exclusions")

    # Reproduce the pinned splits before deriving any training examples. In particular
    # the developer may not substitute raw/stress cases for the labelled dev split.
    groups = generate(manifest["seed"], manifest["excluded"])
    excluded = set(manifest["excluded"])
    for name, rows in groups.items():
        digest = manifest["hashes"][name]
        expected = encode(blind(rows) if name in ("raw", "stress") else rows)
        if (
            sha(expected) != digest
            or sha((experiment / "worker" / f"{name}.jsonl").read_bytes()) != digest
        ):
            raise ValueError(f"Changed {name} inputs")
        excluded.update(parse(row["input"])[1][-1] for row in rows)
    inputs = (experiment / "dev-inputs.jsonl").read_bytes()
    if run.get("input_sha256") != sha(inputs) or inputs != encode(blind(groups["dev"])):
        raise ValueError("Expected the blind development input file")
    dev = indexed(groups["dev"])
    predictions = run["predictions"]
    if not isinstance(predictions, list):
        raise ValueError("Expected development predictions")
    report = grade(dev, predictions)
    if report["invalid"]:
        raise ValueError("Resolve invalid, failed or truncated development replies first")
    observed = indexed(predictions)
    # Only the mistake category and QA grade affect what we generate. Do not copy
    # prompts, numeric values, completions, or the order of the returned predictions.
    errors = []
    for key, row in dev.items():
        if observed[key]["text"].strip().casefold() == row["expected"]:
            continue
        qa, (stock, reserved, qty) = parse(row["input"])
        if qa not in "AB":
            kind = "qa"
        elif stock < qty:
            kind = "physical_shortage"
        elif stock - reserved < qty:
            kind = "reservation_shortage"
        elif stock - reserved == qty:
            kind = "exact"
        else:
            kind = "surplus"
        errors.append((kind, qa))
    if not errors:
        raise ValueError("No development mistakes to practice")

    rng = random.Random(f"order-practice-v1/{manifest['seed']}")
    errors.sort()
    rng.shuffle(errors)
    available = sorted(set(range(1200, 9851)) - excluded)
    if len(available) < len(errors):
        raise ValueError("Insufficient fresh practice quantities")
    additions = []
    quantities = rng.sample(available, len(errors))
    for (kind, qa), qty in zip(errors, quantities, strict=True):
        fields = rng.sample(["Stock", "Order", "QA", "Reserved"], 4)
        reserved = rng.randint(14, 984)
        stock = qty + reserved + int(kind == "surplus")
        if kind == "qa":
            ship = case(rng.choice("AB"), qty, stock, reserved, fields)
            hold = case(qa, qty, stock, reserved, fields)
        elif kind == "physical_shortage":
            ship = case(qa, qty, qty, 0, fields)
            hold = case(qa, qty, qty - 1, 0, fields)
        else:
            ship = case(qa, qty, stock, reserved, fields)
            hold = case(qa, qty, stock, stock - qty + 1, fields)
        additions.extend([ship, hold])
    rng.shuffle(additions)
    export = {
        "additional.jsonl": encode(additions),
        "retired-quantities.json": json.dumps(sorted(excluded.union(quantities))).encode(),
    }
    if studio:
        # Keep the original 512 examples. Sample complete pairs within the import limit.
        chosen = set(quantities[:244])
        extra = [row for row in additions if parse(row["input"])[1][-1] in chosen]
        export["studio-orders.jsonl"] = encode(training_upload(groups["train"], extra))
    result = {
        "manifest_sha256": sha(metadata),
        "dev_receipt_sha256": sha(evidence),
        "dev_correct": report["correct"],
        "dev_total": report["n"],
        "false_release": report["false_release"],
        "missed_ship": report["missed_ship"],
        "pairs": dict(Counter(kind for kind, _ in errors)),
        "added": len(additions),
        **({"studio_added": len(extra)} if studio else {}),
        "files": {name: sha(data) for name, data in export.items()},
    }
    output.mkdir(parents=True, mode=0o700, exist_ok=False)
    for name, data in export.items():
        (output / name).write_bytes(data)
    (output / "practice.json").write_text(json.dumps(result, indent=2))
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="action", required=True)
    init = sub.add_parser("prepare")
    init.add_argument("output", type=Path)
    init.add_argument("--seed", type=int, required=True)
    init.add_argument(
        "--exclude", type=Path, help="JSON array of quantities from earlier experiments"
    )
    init.add_argument(
        "--min-raw-correct", type=int, help="Required correct out of 64, set before evaluation"
    )
    extra = sub.add_parser("practice", help="Build fresh training pairs from development errors")
    extra.add_argument("experiment", type=Path)
    extra.add_argument("receipt", type=Path)
    extra.add_argument("output", type=Path)
    extra.add_argument("--studio", action="store_true", help="Also create a grouped Studio upload")
    audit = sub.add_parser("audit", help="Compare model receipts on the same blind raw orders")
    audit.add_argument("experiment", type=Path)
    audit.add_argument("base", type=Path)
    audit.add_argument("candidate", type=Path)
    audit.add_argument("comparisons", type=Path, nargs="*")
    score = sub.add_parser("score")
    score.add_argument("answers", type=Path)
    score.add_argument(
        "predictions", type=Path, help="JSONL with id, text and finish for each order"
    )
    check = sub.add_parser(
        "check",
        help="Fit an optional one-way inventory check. Skip when scoring LoRA alone.",
        description="Write checked predictions to stdout and the fitted cutoff to stderr. "
        "Use the same checkpoint for development and test predictions. "
        "Pass each JSONL to score separately to compare before and after.",
    )
    check.add_argument("worker", type=Path, help="Worker directory created by prepare")
    check.add_argument("dev_predictions", type=Path, help="JSONL of id, text and finish on dev")
    check.add_argument("split", choices=["raw", "stress"])
    check.add_argument(
        "predictions", type=Path, help="JSONL of id, text and finish on the chosen split"
    )
    args = parser.parse_args()
    if args.action == "prepare":
        try:
            prepare(
                args.output,
                args.seed,
                json.loads(args.exclude.read_text()) if args.exclude else (),
                min_raw_correct=args.min_raw_correct,
            )
        except (OSError, ValueError) as err:
            parser.error(f"Cannot prepare raw orders ({err})")
    elif args.action == "practice":
        try:
            result = practice(args.experiment, args.receipt, args.output, studio=args.studio)
        except (OSError, ValueError, KeyError, AttributeError, TypeError, ImportError) as err:
            parser.error(f"Cannot prepare practice orders ({err})")
        print(json.dumps(result, indent=2))
    elif args.action == "audit":
        paths = [args.base, args.candidate, *args.comparisons]
        try:
            result = audit_raw(args.experiment, [json.loads(p.read_text()) for p in paths])
        except (OSError, ValueError, KeyError, AttributeError, TypeError) as err:
            parser.error(f"Cannot audit raw orders ({err})")
        print(json.dumps(result, indent=2))
        if not result["raw_check_passed"]:
            raise SystemExit(1)
    elif args.action == "check":
        rule, rows = checked_predictions(
            args.worker, read_jsonl(args.dev_predictions), args.split, read_jsonl(args.predictions)
        )
        print(json.dumps(rule), file=sys.stderr)
        for row in rows:
            print(json.dumps(row))
    else:
        print(
            json.dumps(
                grade(
                    json.loads(args.answers.read_text()),
                    read_jsonl(args.predictions),
                ),
                indent=2,
            )
        )


if __name__ == "__main__":
    main()
