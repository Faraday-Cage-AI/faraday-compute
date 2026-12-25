"""New synthetic input-only shipment qualification. No customer records or live destinations."""

import random
import string

from faraday_compute.local_lora.orders import HEADER, require_order

from . import gpu, order_boundary, order_study, paired_orders

PROVIDERS = ("modal", "shadeform")
TRAIN_COUNT = 768
TEST_COUNT = 1024


def original_groups():
    used = order_boundary.previous_groups()
    _, panels = order_boundary.prepare()
    for group in panels.values():
        used.update(order_study.pair(x["raw"]) for x in group)
    order_boundary.practice(used)
    order_boundary.fresh(used, 2612231846)
    for p in PROVIDERS:
        for rows in paired_orders.panels(p).values():
            used.update(order_study.pair(x["raw"]) for x in rows)
    return used


def panel(used, seed, count, *, training=False, balanced=False):
    """Deduplicate by quantity and reserved units before choosing stock, grade or label."""
    rng = random.Random(seed)
    cases = []
    blocked = string.ascii_uppercase[2:]
    while len(cases) < count:
        units, reserved = rng.randint(1200, 9000), rng.randint(50, 850)
        if (units, reserved) in used:
            continue
        used.add((units, reserved))
        i = len(cases)
        k = i % 8
        gap = (
            0,
            1,
            rng.randint(2, 150),
            rng.randint(151, 950),
            -1,
            -rng.randint(2, 950),
            rng.randint(0, 950),
            rng.randint(0, 950),
        )[k]
        grade = rng.choice("AB")
        if k == 6:
            grade = "C"
        if k == 7:
            grade = blocked[(i // 8 + seed) % len(blocked)]
        if training and k == 7 and i // 8 % 3 == 0:
            gap = rng.randint(-950, -1)
        if balanced and training and k in (6, 7):
            # Eight examples per blocked grade. Rotate shortages through every grade.
            j = (i // 8) * 2 + k - 6
            grade = blocked[(j + seed) % len(blocked)]
            cycle = j // len(blocked)
            gap = (0, 1, -1, -rng.randint(2, 950))[cycle] if cycle < 4 else rng.randint(2, 950)
        if balanced and not training and k == 7 and (i // 8) // len(blocked) == 1:
            gap = -rng.randint(1, 950)
        stock = units + reserved + gap
        fields = [f"Stock {stock}", f"Reserved {reserved}", f"Order {units}", f"QA {grade}"]
        rng.shuffle(fields)
        raw = HEADER + " | ".join(fields)
        cases.append(
            dict(
                id=gpu.digest(raw),
                raw=raw,
                grade=grade,
                gap=gap,
                expected="ship" if k < 4 else "hold",
            )
        )
    rng.shuffle(cases)
    return cases


def first_run():
    used = original_groups()
    train = {
        p: panel(used, 261225101 + i, TRAIN_COUNT, training=True) for i, p in enumerate(PROVIDERS)
    }
    common = panel(used, 261225110, TEST_COUNT // 2)
    result = {}
    for i, p in enumerate(PROVIDERS):
        test = common + panel(used, 261225111 + i, TEST_COUNT // 2)
        random.Random(261225114).shuffle(test)
        result[p] = dict(train=train[p], test=test)
    return result


def history():
    used = original_groups()
    for panel_set in first_run().values():
        for rows in panel_set.values():
            used.update(order_study.pair(x["raw"]) for x in rows)
    return used


def make():
    used = history()
    train = {
        p: panel(used, 261225201 + i, TRAIN_COUNT, training=True, balanced=True)
        for i, p in enumerate(PROVIDERS)
    }
    common = panel(used, 261225210, TEST_COUNT // 2, balanced=True)
    result = {}
    for i, p in enumerate(PROVIDERS):
        test = common + panel(used, 261225211 + i, TEST_COUNT // 2, balanced=True)
        random.Random(261225214).shuffle(test)
        result[p] = dict(train=train[p], test=test)
    return result


def views(text):
    """Both views start at the same raw worksheet. Only the controller computes the projection."""
    order = require_order(text)
    return [text, order.inventory_facts()]


def payload(cases, tenant):
    return dict(
        scope=gpu.digest(tenant),
        train=[[views(x["raw"]), x["expected"]] for x in cases["train"]],
        test=[views(x["raw"]) for x in cases["test"]],
    )
