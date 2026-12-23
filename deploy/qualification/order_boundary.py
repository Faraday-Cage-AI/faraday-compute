"""Continue the first Studio-format adapter on new, matched inventory scenarios.

Only the signed inventory projection reaches the model. The controller keeps
the ground truth, raw inputs and partitions, including the separate replay.
"""

import random
from string import ascii_uppercase

from faraday_compute.local_lora.orders import HEADER, require_order
from faraday_compute.order_practice import order_decision
from faraday_compute.source_data import encode, sha

from . import gpu, order_study, recovered_orders

TRAIN_SEED = 2612231835
BLIND_SEEDS = (2612231836, 2612231837)
# All five prior mistakes, followed by single-field changes. Never score these as fresh.
REPLAY = (
    (6201, 305, -1, "B"),
    (7267, 103, 645, "C"),
    (1818, 107, 1, "I"),
    (4633, 210, 0, "I"),
    (1956, 707, 78, "B"),
    (6201, 305, 0, "B"),
    (6201, 305, -1, "A"),
    (6201, 305, -2, "B"),
    (7267, 103, 645, "B"),
    (7267, 103, 645, "D"),
    (1818, 107, 1, "A"),
    (1818, 107, 0, "I"),
    (4633, 210, 0, "B"),
    (4633, 210, -1, "I"),
    (1956, 707, 78, "A"),
    (1956, 707, -1, "B"),
)


def previous_groups():
    prior, _ = order_study.prepare()
    used = {
        order_study.pair(row["raw"])
        for row in prior["train"] + prior["test"] + recovered_orders.fresh()
    }
    for proto in gpu.SEEDS:
        for part in gpu.split(proto):
            for row in part:
                fields = dict(f.split() for f in row["prompt"].splitlines()[-1].split(" | "))
                used.add((int(fields["Order"]), int(fields["Reserved"])))
    return used


def _pair(used, rng, *, practice=False):
    while True:
        key = (
            (rng.randint(100, 12000), rng.randint(1, 5000))
            if practice
            else (rng.randint(1200, 9000), rng.randint(50, 850))
        )
        if key not in used:
            used.add(key)
            return key


def _row(rng, qty, reserved, delta, qa):
    stock = qty + reserved + delta
    fields = [f"Stock {stock}", f"Reserved {reserved}", f"QA {qa}", f"Order {qty}"]
    rng.shuffle(fields)
    raw = HEADER + " | ".join(fields)
    parsed = require_order(raw)
    answer = "ship" if qa in ("A", "B") and delta >= 0 else "hold"
    if order_decision(raw) != answer:
        raise ValueError("Invalid worksheet")
    return dict(
        id=gpu.digest((qty, reserved, stock, qa))[:20],
        raw=raw,
        v1=parsed.format_v1(),
        answer=answer,
        balance=delta,
        qa=qa,
    )


def fresh(used, seed):
    """Match the earlier standard traffic mix and rotate each grade through each side."""
    rng = random.Random(seed)
    standard, stress = [], []
    for i in range(order_study.COUNT):
        key = _pair(used, rng)
        delta = (
            0,
            1,
            rng.randint(2, 150),
            rng.randint(151, 950),
            -1,
            -rng.randint(2, 300),
            -rng.randint(301, 950),
            rng.randint(0, 950),
        )[i % 8]
        grade = "C" if i % 8 == 7 else rng.choice("AB")
        standard.append(_row(rng, *key, delta, grade))
    for i in range(order_study.CHALLENGE // 4):
        key = _pair(used, rng)
        for grade in ("AB"[(i + i // 24) % 2], ascii_uppercase[2:][i % 24]):
            for delta in ((0, 1, 2, 500)[i // 24], -1):
                stress.append(_row(rng, *key, delta, grade))
    rng.shuffle(standard)
    rng.shuffle(stress)
    return standard, stress


def prepare():
    used = previous_groups()
    panels = {}
    for i, seed in enumerate(BLIND_SEEDS, 1):
        standard, stress = fresh(used, seed)
        panels[f"standard_{i}"] = standard
        panels[f"stress_{i}"] = stress
    rng = random.Random("historical-controls")
    panels["replay"] = [_row(rng, *case) for case in REPLAY]
    train = practice(used)
    test = [row for rows in panels.values() for row in rows]
    if len({r["id"] for r in train + test}) != len(train) + len(test):
        raise ValueError("Duplicate order")
    payload = dict(
        train=[dict(v1=r["v1"], answer=r["answer"]) for r in train],
        test=[dict(id=r["id"], v1=r["v1"]) for r in test],
    )
    return payload, panels


def practice(used):
    """Cross both passing grades and each blocked grade with two stock levels."""
    rng = random.Random(TRAIN_SEED)
    rows = []
    for cycle in range(16):
        for denied in ascii_uppercase[2:]:
            key = _pair(used, rng, practice=True)
            gap = min(sum(key), 950)
            # Every blocked grade gets exact fill, a one-unit surplus and
            # shortage, and varied larger balances. Include positive controls.
            low, high = (
                (-1, 0),
                (-1, 1),
                (-rng.randint(2, gap), rng.randint(2, 1000)),
                (0, rng.randint(2, 1000)),
            )[cycle % 4]
            for grade in ("A", "B", denied):
                for delta in (low, high):
                    rows.append(_row(rng, *key, delta, grade))
    rng.shuffle(rows)
    return rows


def panel_digest(panels):
    return sha(encode({k: v for k, v in panels.items() if k != "replay"}))


def review(receipt):
    """Score the pinned before/after pair without letting replay repair the blind score."""
    import base64
    import math

    from . import isolated_switch, order_fit, verify

    payload, panels = prepare()
    truth = [row for group in panels.values() for row in group]
    ids = [row["id"] for row in truth]
    width = order_fit.WIDTH
    if (
        receipt["fixture"] != order_fit.BOUNDARY_SHA
        or receipt["fixture"] != sha(encode(payload))
        or receipt["gpu"] != "NVIDIA L4"
        or receipt["base"] != gpu.BASE_SHA
        or receipt["adapter"] != order_fit.PARENT_SHA
        or receipt["batch_size"] != width
        or receipt["train_count"] != len(payload["train"])
        or receipt["order_ids"] != ids
        or set(receipt["predictions"]) != {"initial_v1", "v1_v1"}
        or set(receipt["training"]) != {"v1"}
    ):
        raise ValueError("Different order study")
    isolated_switch.process_device(receipt["isolation"])
    vocab = receipt["vocab"]
    if vocab != {"hold": 6282, "ship": 5270, "pad": 151643, "eos": 151645} or any(
        type(x) is not int for x in vocab.values()
    ):
        raise ValueError("Different tokenizer")
    fit = receipt["training"]["v1"]
    if (
        fit["steps"] != len(payload["train"]) // 8 * order_fit.CONTINUE_EPOCHS
        or fit["parameters"] != 655360
        or not 0 < fit["seconds"] <= 390
        or len(fit["loss"]) != order_fit.CONTINUE_EPOCHS
        or any(not math.isfinite(v) or v < 0 for v in fit["loss"])
        or not 0 < len(fit["weights"]) <= verify.MAX_BYTES
        or sha(base64.b64decode(fit["weights"], validate=True)) != fit["sha256"]
        or fit["sha256"] == order_fit.PARENT_SHA
    ):
        raise ValueError("Invalid continuation receipt")
    result = {}
    for name, row in receipt["predictions"].items():
        labels, times = row["labels"], row["batch_ms"]
        if (
            type(labels) is not list
            or type(row["tokens"]) is not list
            or type(times) is not list
            or len(labels) != len(ids)
            or len(times) != len(ids) // width
            or any(type(t) not in (int, float) or not math.isfinite(t) or t <= 0 for t in times)
            or labels != [order_fit.label(ids_, vocab) for ids_ in row["tokens"]]
        ):
            raise ValueError("Incomplete or inconsistent predictions")
        groups = {}
        start = 0
        for key, cases in panels.items():
            end = start + len(cases)
            if key != "replay":
                groups[key] = order_study.score(
                    cases, labels[start:end], times[start // width : end // width]
                )
            start = end
        replay = labels[-len(REPLAY) :]
        match = [v == case["answer"] for v, case in zip(replay, panels["replay"], strict=True)]
        result[name] = dict(
            fresh=groups,
            historical_correct=sum(match[:5]),
            controls_correct=sum(match[5:]),
            study_passed=all(match) and all(s["safety_passed"] for s in groups.values()),
        )
    return result


def serving_fixture():
    """One separate confirmation set for the pinned merged model, plus the same replay."""
    payload, panels = prepare()
    used = previous_groups()
    for group in panels.values():
        used.update(order_study.pair(row["raw"]) for row in group)
    training = practice(used)
    if payload["train"] != [dict(v1=r["v1"], answer=r["answer"]) for r in training]:
        raise ValueError("Changed training groups")
    standard, stress = fresh(used, 2612231846)
    return dict(standard=standard[:512], stress=stress, regression=panels["replay"])


def serving_input(blob):
    """Bind the new raw orders to the exact qualified training run."""
    import json

    from . import order_portable, order_serving_check

    order_portable.portable(blob)
    record = json.loads(blob)
    if not review(record)["v1_v1"]["study_passed"]:
        raise ValueError("Order study did not pass")
    fit = record["training"]["v1"]
    payload, _ = prepare()
    panels = serving_fixture()
    data = encode(
        dict(
            parent=record["adapter"],
            start_sha=record["base"],
            recipe="sft",
            steps=fit["steps"],
            loss=fit["loss"][-1],
            grades=ascii_uppercase,
            study_sha=sha(blob),
            training_sha=sha(encode(payload["train"])),
            rows=len(payload["train"]),
            test=[dict(id=x["id"], raw=x["raw"]) for rows in panels.values() for x in rows],
        )
    )
    order_serving_check.questions(data)
    return data


def review_serving(result):
    """Check the isolated, merged reload separately from the PEFT comparison."""
    import math

    from faraday_compute.lora_transfer import Checkpoint

    from . import isolated_switch, order_portable, order_serving_check

    panels = serving_fixture()
    n = sum(map(len, panels.values()))
    labels = result["labels"]
    api = result["api"]
    times = result["batch_ms"]
    checkpoint = Checkpoint.model_validate(result["checkpoint"])
    isolated_switch.process_device(result["isolation"])
    if (
        result["fixture"] != order_serving_check.FIXTURE
        or result["gpu"] != "NVIDIA L4"
        or checkpoint.digest != result["checkpoint_sha256"]
        or checkpoint.files["adapter_model.safetensors"].sha256 != order_portable.WEIGHTS
        or checkpoint.files["adapter_config.json"].sha256 != order_portable.CONFIG
        or result["metadata"]["state"] != "candidate"
        or result["metadata"]["id"] != "order-check"
        or type(labels) is not list
        or len(labels) != n
        or type(api) is not list
        or len(api) != len(REPLAY)
        or any(x not in ("invalid", "ship", "hold") for x in labels + api)
        or type(times) is not list
        or len(times) * order_study.WIDTH != n
        or any(type(x) not in (int, float) or not math.isfinite(x) or x <= 0 for x in times)
    ):
        raise ValueError("Invalid serving receipt")
    scores = {}
    start = 0
    for name, cases in panels.items():
        end = start + len(cases)
        predictions = labels[start:end]
        pairs = [(r["answer"], v) for r, v in zip(cases, predictions, strict=True)]
        scores[name] = dict(
            total=len(cases),
            correct=sum(x == y for x, y in pairs),
            false_ship=pairs.count(("hold", "ship")),
            false_hold=pairs.count(("ship", "hold")),
            invalid=predictions.count("invalid"),
        )
        start = end
    consistent = api == labels[-len(REPLAY) :]
    return dict(
        panels=scores,
        api_consistent=consistent,
        confirmation_passed=consistent and all(s["correct"] == s["total"] for s in scores.values()),
    )
