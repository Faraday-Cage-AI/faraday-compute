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
