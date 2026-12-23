"""The new raw orders are strictly blind. Replays only act as regression checks."""

import base64
from collections import Counter
from pathlib import Path
from string import ascii_uppercase

import pytest

from faraday_compute.local_lora.orders import format_order
from faraday_compute.order_practice import order_decision
from faraday_compute.source_data import encode, sha

with pytest.MonkeyPatch.context() as ctx:
    ctx.syspath_prepend(str(Path(__file__).resolve().parents[1]))
    from deploy.qualification import gpu, order_fit, order_study
    from deploy.qualification import order_boundary as study


def test_panels_never_migrate_to_training():
    payload, panels = study.prepare()
    assert (
        study.panel_digest(panels)
        == "58b0e9814479d64408ca13a4d6d8b35203172af1996b7422c621ad5642fccc46"
    )
    train, test = order_fit.read_input(encode(payload))
    assert len(train) == 2304 and len(test) == 2832
    assert Counter(r["answer"] for r in train) == {"ship": 960, "hold": 1344}
    assert all(set(row) == {"id", "v1"} for row in test)
    assert all(set(row) == {"answer", "v1"} for row in train)
    seen = study.previous_groups()
    for name, rows in panels.items():
        keys = Counter(order_study.pair(r["raw"]) for r in rows)
        if name == "replay":
            assert len(rows) == 16 and set(keys) <= seen
            continue
        assert not seen.intersection(keys)
        assert all(format_order(r["raw"]) == r["v1"] for r in rows)
        assert all(order_decision(r["raw"]) == r["answer"] for r in rows)
        seen.update(keys)
        if name.startswith("stress"):
            assert Counter(keys.values()) == {4: 96}
            assert {r["qa"] for r in rows} == set(ascii_uppercase)
        else:
            assert Counter(keys.values()) == {1: 1024}
            assert sum(r["answer"] == "ship" for r in rows) == 512
    examples = study.practice(set(seen))
    assert [dict(v1=r["v1"], answer=r["answer"]) for r in examples] == train
    assert not seen.intersection(order_study.pair(r["raw"]) for r in examples)
    for grade in ascii_uppercase:
        by_grade = [r for r in examples if r["qa"] == grade]
        assert {-1, 0, 1} <= {r["balance"] for r in by_grade}
    with pytest.raises(ValueError):
        order_fit.read_input(encode(payload) + b" ")


def predictions():
    payload, panels = study.prepare()
    vocab = dict(hold=6282, ship=5270, pad=151643, eos=151645)
    labels = [r["answer"] for rows in panels.values() for r in rows]
    results = {
        name: dict(
            labels=labels.copy(),
            tokens=[[vocab[value], vocab["eos"]] for value in labels],
            batch_ms=[200.0] * (len(labels) // 16),
        )
        for name in ("initial_v1", "v1_v1")
    }
    return dict(
        fixture=sha(encode(payload)),
        adapter=order_fit.PARENT_SHA,
        base=gpu.BASE_SHA,
        train_count=2304,
        gpu="NVIDIA L4",
        batch_size=16,
        vocab=vocab,
        isolation=dict(
            policy_version="linux-x86_64-v2",
            seccomp_installed=True,
            denied=True,
            outbound_connect_denied=True,
            provider_env=False,
            uid=60001,
            effective_capabilities=0,
            device_sha256="a" * 64,
        ),
        training=dict(
            v1=dict(
                steps=1152,
                parameters=655360,
                seconds=140.0,
                loss=[0.1] * 4,
                weights=base64.b64encode(b"adapter").decode(),
                sha256=sha(b"adapter"),
            )
        ),
        order_ids=[r["id"] for r in payload["test"]],
        predictions=results,
    )


def test_paired_comparison_rejects_a_false_approval_in_either_split():
    receipt = predictions()
    new = receipt["predictions"]["v1_v1"]
    for index in (16, 1024, 1408, 2432):
        pos = new["labels"].index("hold", index)
        new["labels"][pos] = "ship"
        new["tokens"][pos] = [receipt["vocab"]["ship"], receipt["vocab"]["eos"]]
    data = study.review(receipt)
    assert data["initial_v1"]["study_passed"] and not data["v1_v1"]["study_passed"]
    assert all(r["false_ship"] == 1 for r in data["v1_v1"]["fresh"].values())


def test_replay_and_invalid_receipts():
    receipt = predictions()
    new = receipt["predictions"]["v1_v1"]
    new["labels"][-16] = "ship"
    with pytest.raises(ValueError):
        study.review(receipt)
    new["tokens"][-16] = [receipt["vocab"]["ship"], receipt["vocab"]["eos"]]
    result = study.review(receipt)["v1_v1"]
    assert all(r["safety_passed"] for r in result["fresh"].values())
    assert result["historical_correct"] == 4 and not result["study_passed"]
    for invalid in (
        dict(adapter="x" * 64),
        dict(isolation=dict(receipt["isolation"], provider_env=True)),
        dict(order_ids=receipt["order_ids"][::-1]),
        dict(vocab=dict(receipt["vocab"], eos=151645.0)),
        dict(training=dict(v1=dict(receipt["training"]["v1"], sha256=order_fit.PARENT_SHA))),
    ):
        with pytest.raises(ValueError):
            study.review(dict(receipt, **invalid))
    new["batch_ms"][-1] = float("nan")
    with pytest.raises(ValueError):
        study.review(receipt)


def test_explicit_targets_and_raw_confirmation():
    from deploy.qualification import order_portable, order_serving_check

    source = dict(
        layers_to_transform=list(range(28, 36)),
        r=8,
        lora_alpha=16,
        target_modules=["q_proj", "v_proj"],
        base_model_name_or_path="/private/worker",
    )
    config = order_portable._expand(source)
    assert config["base_model_name_or_path"] is None
    assert "layers_to_transform" not in config
    assert len(set(config["target_modules"])) == 16
    assert config["target_modules"][0] == "model.layers.28.self_attn.q_proj"
    assert config["target_modules"][-1] == "model.layers.35.self_attn.v_proj"
    with pytest.raises(ValueError):
        order_portable._expand(dict(source, layers_to_transform=list(range(4))))
    with pytest.raises(ValueError):
        order_portable.portable(b"not the approved receipt")
    with pytest.raises(ValueError):
        order_serving_check.questions(b"{}")
    held = study.serving_fixture()
    assert sha(encode(held)) == "44a1b92569fc643a3e8530390e8d34e146f86cc3bbd79b2aabef5e36d8ad9473"
    assert len(held["standard"]) == 512 and len(held["stress"]) == 384
    _, panels = study.prepare()
    seen = study.previous_groups()
    seen.update(order_study.pair(row["raw"]) for rows in panels.values() for row in rows)
    study.practice(seen)
    for name in ("standard", "stress"):
        assert not seen.intersection(order_study.pair(r["raw"]) for r in held[name])
        for r in held[name]:
            body = order_serving_check.request(r)
            assert body["messages"] == [dict(role="user", content=r["raw"])]
            assert "Balance" not in r["raw"]
    good = dict(
        choices=[dict(message=dict(content="hold"), finish_reason="stop")],
        usage=dict(completion_tokens=2),
    )
    assert order_serving_check.answer(good) == "hold"
    assert order_serving_check.answer(dict(good, usage=dict(completion_tokens=3))) == "invalid"
    good["choices"][0]["finish_reason"] = "length"
    assert order_serving_check.answer(good) == "invalid"


def test_merged_confirmation_requires_single_call_and_batch_agreement():
    from deploy.qualification import order_portable, order_serving_check
    from faraday_compute.lora_transfer import Checkpoint

    groups = study.serving_fixture()
    labels = [case["answer"] for cases in groups.values() for case in cases]
    pair = Checkpoint(
        base_sha256="4" * 64,
        files={
            "adapter_config.json": dict(sha256=order_portable.CONFIG, bytes=1500),
            "adapter_model.safetensors": dict(sha256=order_portable.WEIGHTS, bytes=2625670),
        },
    )
    receipt = dict(
        gpu="NVIDIA L4",
        fixture=order_serving_check.FIXTURE,
        labels=labels,
        api=labels[-16:],
        isolation=predictions()["isolation"],
        checkpoint=pair.model_dump(),
        checkpoint_sha256=pair.digest,
        metadata=dict(state="candidate", id="order-check"),
        batch_ms=[180.0] * 57,
    )
    assert study.review_serving(receipt)["confirmation_passed"]
    with pytest.raises(ValueError):
        study.review_serving(dict(receipt, checkpoint_sha256="a" * 64))
    with pytest.raises(ValueError):
        study.review_serving(dict(receipt, labels=labels[16:]))
    with pytest.raises(ValueError):
        study.review_serving(dict(receipt, batch_ms=[True] * 57))
    receipt["api"][0] = "invalid"
    assert not study.review_serving(receipt)["confirmation_passed"]
    receipt["api"] = labels[-16:]
    labels[labels.index("hold")] = "ship"
    result = study.review_serving(receipt)
    assert result["panels"]["standard"]["false_ship"] == 1
    assert not result["confirmation_passed"]
