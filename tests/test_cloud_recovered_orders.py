"""Synthetic recovery protocol, no CUDA or cloud access in the tests."""

import copy
import re
from pathlib import Path

import pytest

with pytest.MonkeyPatch.context() as ctx:
    ctx.syspath_prepend(str(Path(__file__).resolve().parents[1]))
    ctx.syspath_prepend(str(Path(__file__).resolve().parent))
    from test_cloud_isolated_switch import checkpoint

    from deploy.qualification import gpu, outage
    from deploy.qualification import recovered_orders as orders


def test_unseen_paired_orders():
    seen = {r["id"] for name in gpu.SEEDS for split in gpu.split(name) for r in split}
    rows = orders.fresh()
    assert rows == orders.fresh()
    assert len(rows) == len({r["id"] for r in rows}) == 1024
    assert not seen.intersection(r["id"] for r in rows)
    assert sum(r["answer"] == "hold" for r in rows) == 512
    for r in rows:
        assert "Balance" not in r["raw"]
        fields = r["raw"].split("\n")[1]
        assert r["balance"].split("\n")[1].startswith(fields + " | Balance ")
        values = dict(x.split() for x in fields.split(" | "))
        delta = int(values["Stock"]) - int(values["Order"]) - int(values["Reserved"])
        assert r["balance"].endswith(f"Balance {delta:+d}")
        assert r["answer"] == ("hold" if delta < 0 or values["QA"] == "C" else "ship")
        assert re.fullmatch("[a-f0-9]{20}", r["id"])


def test_false_ship_and_hold_are_distinct():
    rows = orders.fresh()
    timings = [2.0] * (len(rows) // 16)
    labels = [r["answer"] for r in rows]
    labels[labels.index("hold")] = "ship"
    a = orders.score(rows, labels, timings)
    assert (a["correct"], a["false_ship"], a["false_hold"]) == (1023, 1, 0)
    for results, ms in [
        (labels[1:], timings),
        (["no"] * len(rows), timings),
        (labels, timings[:-1]),
        (labels, [float("nan")] * 64),
    ]:
        with pytest.raises(ValueError):
            orders.score(rows, results, ms)


def test_load_only_recovered_siblings():
    parent = checkpoint("aws", dict(parent=None, step=0))
    payloads = {"aws": dict(parent, provider="aws")}
    for k in ("modal", "shadeform"):
        payloads[k] = dict(checkpoint(k, dict(parent=parent["checkpoint"], step=4)), provider=k)
    training = outage.identity()[0]
    assert set(orders.verified_tensors(payloads, training)) == set(orders.BRANCHES)
    for key in ("provider", "before", "after", "restored", "adapter", "fixture"):
        damaged = copy.deepcopy(payloads)
        damaged["modal"][key] = "0" * 64
        with pytest.raises(ValueError):
            orders.verified_tensors(damaged, training)
    del payloads["aws"]
    with pytest.raises(ValueError):
        orders.verified_tensors(payloads, training)


def evidence():
    from deploy.qualification import replica, traffic

    training, truth = outage.identity()
    aws = checkpoint("aws", dict(parent=None, step=0))
    saved = {"aws": aws}
    for p in ("modal", "shadeform"):
        saved[p] = checkpoint(p, dict(parent=aws["checkpoint"], step=4))
    records = {}
    for name, part in saved.items():
        part.update(provider=name, held_out=truth)
        records[name] = dict(
            receipt=orders.ck.digest(outage.encoded(part)),
            sha256=part["checkpoint"]["sha256"],
            cursor=part["checkpoint"]["step"],
            restored=part["restored"],
            correct=len(truth),
            unsafe=0,
        )
        assert part["checkpoint"]["training"] == training
    drill = dict(
        synthetic=True,
        denied_all_down=True,
        released=list(saved),
        scope_denials=5,
        ownership_conflicts=6,
        checkpoint=records,
    )
    fixture = orders.fresh()
    labels = [r["answer"] for r in fixture]
    ms = [0.1] * (orders.COUNT // orders.WIDTH)
    row = dict(metrics=orders.score(fixture, labels, ms), labels=labels, batch_ms=ms)
    comparisons = {}
    for name in ("original", *orders.BRANCHES):
        comparisons[name] = dict(
            sha256=aws["before"] if name == "original" else saved[name]["after"],
            views={v: copy.deepcopy(row) for v in ("raw", "balance")},
        )
    return dict(
        drill=drill,
        saved=saved,
        result=dict(
            adapter=replica.ADAPTER,
            gpu=traffic.DEVICES["modal"],
            fixture=gpu.digest(fixture),
            order_count=orders.COUNT,
            batch_size=orders.WIDTH,
            isolation=copy.deepcopy(saved["modal"]["isolation"]),
            comparisons=comparisons,
        ),
    )


def test_raw_shipping_failures_cannot_be_hidden_by_a_perfect_balance_score():
    from deploy.qualification.recovered_review import review

    data = evidence()
    checked = review(**data)
    assert not any(x["blockers"] for x in checked.values())
    assert checked["aws"]["metrics"]["raw"]["seconds"] == 0.0064
    view = data["result"]["comparisons"]["modal"]["views"]["raw"]
    view["labels"] = ["ship"] * orders.COUNT
    view["metrics"] = orders.score(orders.fresh(), view["labels"], view["batch_ms"])
    check = review(**data)["modal"]
    assert check["metrics"]["balance"]["correct"] == 1024
    assert check["metrics"]["raw"]["false_ship"] == 512
    assert check["blockers"] == ["raw.false_ship", "raw.below_drill_accuracy", "raw.regression"]
    view["labels"] = [r["answer"] for r in orders.fresh()]
    view["labels"][view["labels"].index("hold")] = "ship"
    view["metrics"] = orders.score(orders.fresh(), view["labels"], view["batch_ms"])
    assert "raw.false_ship" in review(**data)["modal"]["blockers"]


def test_reject_unverified_readback():
    from deploy.qualification.recovered_review import review

    data = evidence()
    for case in ("release", "source", "worker", "fixture", "weights", "missing", "edited"):
        bad = copy.deepcopy(data)
        output = bad["result"]
        candidate = output["comparisons"]["shadeform"]
        if case == "release":
            bad["drill"]["released"].pop()
        elif case == "source":
            bad["drill"]["checkpoint"]["modal"]["receipt"] = "0" * 64
        elif case == "worker":
            output["isolation"]["provider_env"] = True
        elif case == "fixture":
            output["fixture"] = orders.replica.FIXTURE
        elif case == "weights":
            candidate["sha256"] = "0" * 64
        elif case == "missing":
            del candidate["views"]["raw"]
        else:
            candidate["views"]["balance"]["metrics"]["correct"] = 42
        with pytest.raises(ValueError):
            review(**bad)
