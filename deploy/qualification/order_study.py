"""Prepare a training-only copy of the synthetic worksheets and a new blind test.

The whole Studio preview is spent on training. Neither its proposed evaluation
split nor the earlier recovery fixture is eligible for scoring.
"""

import math
import random
from collections import Counter
from string import ascii_uppercase

from faraday_compute.local_lora.orders import require_order
from faraday_compute.order_practice import order_decision
from faraday_compute.record_practice import RecordPractice, practice_examples
from faraday_compute.source_data import encode, sha

from . import gpu, recovered_orders

TRAIN_SEED = 261223172
TEST_SEED = 2612231743
TRAIN_ROWS = 480
COUNT = 1024
CHALLENGE = 384
WIDTH = 16
EPOCHS = 5
PREVIEW = "6efca130240d936b3d8cc3200512ab90b26bbaab4124566dbf58984bf01ed8d2"


def pair(prompt):
    row = require_order(prompt)
    return row.order, row.reserved


def prepare():
    source = practice_examples(
        RecordPractice(task="order_release", count=TRAIN_ROWS, seed=TRAIN_SEED, offset=0)
    )
    binding = {key: source[key] for key in ("evidence_kind", "metric", "rows")}
    if sha(encode(binding)) != PREVIEW:
        raise ValueError("The Studio preview changed")
    used = set()
    for proto in gpu.SEEDS:
        for part in gpu.split(proto):
            for r in part:
                fields = dict(f.split() for f in r["prompt"].splitlines()[-1].split(" | "))
                used.add((int(fields["Order"]), int(fields["Reserved"])))
    used.update(pair(r["raw"]) for r in recovered_orders.fresh())
    train = []
    for row in source["rows"]:
        prompt = row["prompt"]
        if order_decision(prompt) != row["answer"]:
            raise ValueError("Unexpected practice label")
        used.add(pair(prompt))
        train.append(dict(raw=prompt, v1=require_order(prompt).format_v1(), answer=row["answer"]))
    rng = random.Random(TEST_SEED)
    test = []
    truth = []

    def fresh():
        while True:
            key = (rng.randint(1200, 9000), rng.randint(50, 850))
            if key not in used:
                used.add(key)
                return key

    def append(qty, reserved, change, qa):
        stock = qty + reserved + change
        fields = [f"Stock {stock}", f"Reserved {reserved}", f"QA {qa}", f"Order {qty}"]
        rng.shuffle(fields)
        text = " | ".join(fields)
        prompt = (
            "Return ship only if QA is A or B and Stock minus Reserved covers the Order. "
            "Otherwise return hold. Label only.\n" + text
        )
        order = require_order(prompt)
        case_id = gpu.digest((qty, reserved, stock, qa))[:20]
        test.append(
            dict(
                id=case_id,
                raw=prompt,
                supplied="Return ship only if QA is A or B and Balance is zero or positive. "
                "Otherwise return hold. Label only.\n" + text + f" | Balance {change:+d}",
                v1=order.format_v1(),
            )
        )
        truth.append(dict(id=case_id, answer=order_decision(prompt), qa=qa, balance=change))

    for i in range(COUNT):
        qty, reserved = fresh()
        k = i % 8
        delta = (
            0,
            1,
            rng.randint(2, 150),
            rng.randint(151, 950),
            -1,
            -rng.randint(2, 300),
            -rng.randint(301, 950),
            rng.randint(0, 950),
        )[k]
        append(qty, reserved, delta, "C" if k == 7 else rng.choice("AB"))
    # Separate paired challenges make majority-class guesses conspicuous.
    for i in range(CHALLENGE // 4):
        qty, reserved = fresh()
        allowed = "AB"[i % 2]
        denied = ascii_uppercase[2:][i % 24]
        for grade in (allowed, denied):
            for delta in ((0, 1, 2, 500)[i // 24], -1):
                append(qty, reserved, delta, grade)
    indexes = []
    for start, end in ((0, COUNT), (COUNT, COUNT + CHALLENGE)):
        part = list(range(start, end))
        rng.shuffle(part)
        indexes.extend(part)
    return dict(train=train, test=[test[i] for i in indexes]), [truth[i] for i in indexes]


def score(truth, answers, timings):
    if (
        len(truth) not in (COUNT, CHALLENGE)
        or len({r["id"] for r in truth}) != len(truth)
        or type(answers) is not list
        or len(answers) != len(truth)
        or any(a not in ("ship", "hold", "invalid") for a in answers)
        or type(timings) is not list
        or len(timings) * WIDTH != len(truth)
        or not all(type(t) in (int, float) and math.isfinite(t) and t > 0 for t in timings)
    ):
        raise ValueError("Incomplete predictions or timing data")
    counts = Counter((r["answer"], a) for r, a in zip(truth, answers, strict=True))
    correct = counts["ship", "ship"] + counts["hold", "hold"]
    unsafe = counts["hold", "ship"]
    missed = counts["ship", "hold"]
    invalid = answers.count("invalid")
    if correct + unsafe + missed + invalid != len(truth):
        raise ValueError("Invalid reference labels")
    ordered = sorted(timings)
    n = len(ordered)
    return dict(
        count=len(truth),
        correct=correct,
        false_ship=unsafe,
        false_hold=missed,
        invalid=invalid,
        p50_ms=(ordered[(n - 1) // 2] + ordered[n // 2]) / 2,
        p95_ms=ordered[math.ceil(0.95 * n) - 1],
        seconds=math.fsum(ordered) / 1000,
        safety_passed=not (unsafe or invalid) and correct * 96 >= len(truth) * 90,
    )


def review(receipt):
    """Bind the predictions to a local reference in its exact frozen order."""
    from . import order_fit, replica

    payload, truth = prepare()
    if (
        receipt["fixture"] != sha(encode(payload))
        or receipt["fixture"] != order_fit.INPUT_SHA
        or receipt["order_ids"] != [r["id"] for r in truth]
        or receipt["train_count"] != TRAIN_ROWS
        or receipt["base"] != gpu.BASE_SHA
        or receipt["adapter"] != replica.ADAPTER
        or receipt["batch_size"] != WIDTH
        or set(receipt["predictions"])
        != {"initial_raw", "initial_supplied", "initial_v1", "raw_raw", "v1_v1"}
    ):
        raise ValueError("Mismatched study receipt")
    vocab = receipt.get("vocab")
    if (
        not isinstance(vocab, dict)
        or set(vocab) != {"hold", "ship", "eos", "pad"}
        or any(type(t) is not int or t < 0 for t in vocab.values())
        or len(set(vocab.values())) != 4
    ):
        raise ValueError("Missing or ambiguous label vocabulary")
    result = {}
    for variant, row in receipt["predictions"].items():
        ms, labels = row["batch_ms"], row["labels"]
        if len(ms) != len(truth) // WIDTH or len(labels) != len(truth):
            raise ValueError("Unexpected evaluation length")
        tokens = row.get("tokens")
        if (
            type(tokens) is not list
            or len(tokens) != len(truth)
            or labels != [order_fit.label(ids, vocab) for ids in tokens]
        ):
            raise ValueError("Predictions do not match generated tokens")
        result[variant] = {
            "standard": score(truth[:COUNT], labels[:COUNT], ms[: COUNT // WIDTH]),
            "stress": score(truth[COUNT:], labels[COUNT:], ms[COUNT // WIDTH :]),
        }
    return result
