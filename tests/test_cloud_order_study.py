"""The synthetic training split, blind scoring and safety rule need no cloud access."""

from collections import Counter
from pathlib import Path
from string import ascii_uppercase

import pytest

from faraday_compute.source_data import encode

with pytest.MonkeyPatch.context() as ctx:
    ctx.syspath_prepend(str(Path(__file__).resolve().parents[1]))
    from deploy.qualification import gpu, order_fit, recovered_orders, replica
    from deploy.qualification import order_study as study


def test_blind_payload():
    payload, truth = study.prepare()
    data = encode(payload)
    train, test = order_fit.read_input(data)
    assert len(train) == 480
    assert Counter(x["answer"] for x in train) == {"ship": 120, "hold": 360}
    assert len({r["id"] for r in test}) == 1408
    assert sum(t["answer"] == "ship" for t in truth[:1024]) == 512
    assert sum(t["answer"] == "ship" for t in truth[1024:]) == 96
    assert {t["qa"] for t in truth[1024:]} == set(ascii_uppercase)
    excluded = {study.pair(r["raw"]) for r in train + recovered_orders.fresh()}
    for name in gpu.SEEDS:
        for part in gpu.split(name):
            for row in part:
                f = dict(v.split() for v in row["prompt"].splitlines()[-1].split(" | "))
                excluded.add((int(f["Order"]), int(f["Reserved"])))
    groups = Counter()
    for item, ref in zip(test, truth, strict=True):
        assert item["id"] == ref["id"]
        assert set(item) == {"id", "raw", "v1", "supplied"}
        assert "Balance" not in item["raw"]
        key = study.pair(item["raw"])
        assert key not in excluded
        groups[key] += 1
        fields = dict(x.split() for x in item["raw"].splitlines()[-1].split(" | "))
        margin = int(fields["Stock"]) - sum(key)
        assert margin == ref["balance"]
        assert item["v1"].endswith(f"Balance {margin:+d}")
        assert ref["answer"] == ("ship" if margin >= 0 and fields["QA"] in ("A", "B") else "hold")
    assert Counter(groups.values()) == {1: 1024, 4: 96}
    with pytest.raises(ValueError):
        order_fit.read_input(data + b" ")


def test_incomplete_or_ambiguous_output_fails():
    vocab = dict(ship=9, hold=8, pad=0, eos=2)
    assert order_fit.label([9, 2], vocab) == "ship"
    assert order_fit.label([8, 2, 0, 0], vocab) == "hold"
    for bad in ([9], [9, 0, 2], [9, 2, 9], [3, 9, 2], [9, 2, 2], [9, 2, False], [9.0, 2]):
        assert order_fit.label(bad, vocab) == "invalid"
    _, truth = study.prepare()
    truth = truth[:1024]
    answers = [r["answer"] for r in truth]
    times = [1.0] * 64
    assert study.score(truth, answers, times)["safety_passed"]
    answers[answers.index("hold")] = "ship"
    result = study.score(truth, answers, times)
    assert result["correct"] == 1023 and result["false_ship"] == 1 and not result["safety_passed"]
    for bad in [0.0, float("nan"), True, -1]:
        with pytest.raises(ValueError):
            study.score(truth, answers, times[:-1] + [bad])
    with pytest.raises(ValueError):
        study.score(truth, answers[:-1], times)


def test_evaluation_cannot_reorder_or_hide_failures():
    _, truth = study.prepare()
    vocab = dict(ship=9, hold=8, pad=0, eos=2)
    rows = {
        name: dict(
            labels=[r["answer"] for r in truth],
            tokens=[[vocab[r["answer"]], 2] for r in truth],
            batch_ms=[1.5] * 88,
        )
        for name in ("initial_raw", "initial_v1", "initial_supplied", "raw_raw", "v1_v1")
    }
    rec = dict(
        fixture=order_fit.INPUT_SHA,
        base=gpu.BASE_SHA,
        adapter=replica.ADAPTER,
        order_ids=[t["id"] for t in truth],
        train_count=480,
        batch_size=16,
        predictions=rows,
        vocab=vocab,
    )
    rows["raw_raw"]["labels"][-1] = "invalid"
    with pytest.raises(ValueError):
        study.review(rec)
    rows["raw_raw"]["tokens"][-1] = [9, 0, 2]
    metrics = study.review(rec)["raw_raw"]
    assert metrics["standard"]["correct"] == 1024
    assert metrics["stress"]["invalid"] == 1 and not metrics["stress"]["safety_passed"]
    with pytest.raises(ValueError):
        study.review(dict(rec, order_ids=rec["order_ids"][::-1]))
    rows["v1_v1"]["labels"].pop()
    with pytest.raises(ValueError):
        study.review(rec)


def test_network_isolated_result_transfer():
    import hashlib

    data = b"sample adapter" * 450000
    chunks = [data[i : i + 262144] for i in range(0, len(data), 262144)]
    digest = hashlib.sha256(data).digest()
    assert order_fit.receive(iter([digest, *chunks])) == data
    for parts in [
        [],
        [digest],
        [digest, data],
        [digest, None],
        [digest, *chunks[1:]],
        [digest, *chunks[::-1]],
        [digest, b""],
    ]:
        with pytest.raises(ValueError):
            order_fit.receive(iter(parts))
