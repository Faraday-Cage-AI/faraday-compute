"""Synthetic credentials and loopback wires. Only the external exercise rents a GPU."""

import copy
import os
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from faraday_compute.api import create_app
from faraday_compute.inference_models import InferenceEndpoint
from faraday_compute.order_practice import order_decision

with pytest.MonkeyPatch.context() as paths:
    paths.syspath_prepend(str(Path(__file__).resolve().parents[1]))
    from deploy.qualification import gpu, order_study, raw_cases, raw_run, raw_studio, raw_worker


def test_sealed_raw_splits():
    data = raw_cases.make()
    seen = raw_cases.history()
    for name in data:
        spec = raw_cases.payload(data[name], name)
        raw_worker.validate(spec)
        assert all(
            set(y for y in fields if y in ("ship", "hold")) == set() for fields in spec["test"]
        )
        for rows in data[name].values():
            assert all(order_decision(x["raw"]) == x["expected"] for x in rows)
            assert all("Balance" not in x["raw"] for x in rows)
            assert sum(x["expected"] == "hold" for x in rows) == len(rows) // 2
    a, b = data.values()
    overlap = {x["id"] for x in a["test"]} & {x["id"] for x in b["test"]}
    assert len(overlap) == 512
    for part in [
        a["train"],
        b["train"],
        a["test"],
        [r for r in b["test"] if r["id"] not in overlap],
    ]:
        groups = {order_study.pair(r["raw"]) for r in part}
        assert len(groups) == len(part) and not groups & seen
        seen.update(groups)
    broken = copy.deepcopy(spec)
    broken["test"][4] = broken["train"][0][0]
    with pytest.raises(ValueError):
        raw_worker.validate(broken)


def test_worker_input_is_bounded():
    ready = dict(binding="a" * 64, parts=2)
    prompt = dict(binding=ready["binding"], id="e" * 32, view=0, indices=list(range(8)))
    raw_worker.validate_query(prompt, ready)
    raw_worker.validate_query(dict(binding=ready["binding"], part=1), ready)
    for update in (
        dict(binding="b" * 64),
        dict(indices=[-1]),
        dict(view=True),
        dict(indices=[1] * 9),
        dict(part=1),
        dict(data="unexpected"),
    ):
        with pytest.raises(ValueError):
            raw_worker.validate_query(dict(prompt, **update), ready)


def test_policy_digest_compatibility():
    endpoint = dict(
        name="test-model",
        provider="custom",
        model="fixture",
        model_revision="v1",
        base_url="http://127.0.0.1:7777/v1",
        api_key_env="TEST_ONLY",
        data_policy_ref="test",
    )
    config = InferenceEndpoint.model_validate(endpoint).model_dump(mode="json")
    assert "shipment_policy" not in config
    updated = InferenceEndpoint.model_validate(
        dict(endpoint, shipment_policy="qa-stock-v1")
    ).model_dump(mode="json")
    assert updated == {**config, "shipment_policy": "qa-stock-v1"}
    projected = InferenceEndpoint.model_validate(
        dict(endpoint, shipment_policy="qa-stock-inventory-v1")
    ).model_dump(mode="json")
    assert projected == {**config, "shipment_policy": "qa-stock-inventory-v1"}
    with pytest.raises(ValueError):
        InferenceEndpoint.model_validate(dict(endpoint, shipment_policy="qa-stock-unknown"))


def test_inventory_wire_accepts_only_the_reviewed_projection():
    rows = raw_cases.make()["modal"]["test"][:8]
    group = raw_studio.Group(rows, None)
    raw, projected = raw_cases.views(rows[0]["raw"])
    assert raw in group.lookup[0] and projected in group.lookup[1]
    for wrong, view in [(raw, 1), (projected, 0)]:
        with pytest.raises(KeyError):
            group.call(wrong, view)


def test_authenticated_workspaces_reject_wrong_orders(settings):
    cases = raw_cases.make()
    with ExitStack() as stack:
        api = stack.enter_context(TestClient(create_app(settings)))
        groups = {}
        lanes = {}
        for name in cases:
            rows = cases[name]["test"][:8]

            def predict(view, indices, rows=rows):
                # Deliberate wrong predictions exercise the live refusal path.
                return (
                    [("ship" if view == 0 else "hold") for _ in indices],
                    [31] * len(indices),
                    1.0,
                )

            group = groups[name] = raw_studio.Group(rows, predict)
            url, env = stack.enter_context(raw_studio.gateway(group))
            space = raw_studio.issue(api, settings, name)
            lanes[name] = raw_studio.StudioLane(
                api, settings, space, name, gpu.digest(name), url, env
            )
        peers = dict(zip(lanes, reversed(lanes.values()), strict=True))
        for name, lane in lanes.items():
            prompt = groups[name].cases[0]["raw"]
            assert len(lane.challenge(peers[name], prompt)) == 5
            assert lane.submit(prompt, 1, headers=peers[name].headers).status_code in (401, 403)
            assert lane.submit(prompt, 1, stream=True).status_code == 422
            for forged in (raw_cases.views(prompt)[1], prompt + " | Balance +1"):
                rejected = lane.submit(forged, 1)
                assert rejected.status_code == 422 and rejected.json()["code"] == "order_input"

        def run(name):
            for view in (0, 1):
                raw_studio.exercise(lanes[name], groups[name], view, pace=0)
            return lanes[name].verify(16, peers[name], raw_studio.request_id(0, 0))

        with ThreadPoolExecutor(max_workers=2) as threads:
            assert all(x["used"] == 16 for x in threads.map(run, lanes))


def test_require_both_baselines_and_real_workspace_binding():
    spec = raw_cases.payload(raw_cases.make()["modal"], "alpha")
    original = raw_run.replica.ADAPTER
    new_hash = "f" * 64
    proof = dict(
        device_sha256="3" * 64,
        uid=1001,
        effective_capabilities=0,
        policy_version="linux-x86_64-v2",
        seccomp_installed=True,
        denied=True,
        outbound_connect_denied=True,
        provider_env=False,
    )
    worker = dict(
        gpu="NVIDIA L4",
        isolation=proof,
        original=original,
        steps=raw_worker.STEPS,
        reloaded=True,
        sha=new_hash,
        manifest=gpu.digest(spec),
        binding=gpu.digest([spec["scope"], gpu.digest(spec), new_hash]),
        baseline={name: ["hold"] * raw_cases.TEST_COUNT for name in raw_studio.VIEWS},
    )
    assert raw_run.verify_worker("modal", "alpha", spec, worker) == proof["device_sha256"]
    with pytest.raises(ValueError, match="manifest"):
        raw_run.verify_worker("modal", "beta", spec, worker)
    del worker["baseline"]["inventory"]
    with pytest.raises(ValueError, match="baseline"):
        raw_run.verify_worker("modal", "alpha", spec, worker)


def test_training_covers_grade_and_stock_without_supplying_decision():
    for cases in raw_cases.make().values():
        for grade in "CDEFGHIJKLMNOPQRSTUVWXYZ":
            margins = [row["gap"] for row in cases["train"] if row["grade"] == grade]
            assert len(margins) == 8 and min(margins) < 0 < max(margins) and 0 in margins
        for row in cases["train"] + cases["test"]:
            raw, facts = raw_cases.views(row["raw"])
            assert raw == row["raw"] and facts.endswith("QA " + row["grade"])
            assert "ship" not in facts.lower() and "hold" not in facts.lower()
            sign = "minus" if row["gap"] < 0 else "plus" if row["gap"] > 0 else "zero"
            assert f"Balance {row['gap']:+d} | Sign {sign}" in facts


@pytest.mark.skipif(os.name != "posix", reason="Modal controller uses POSIX pipes")
def test_modal_pipe_preserves_frames_and_bounds_partial_lines():
    from deploy.qualification.replica_pool import pull

    read, write = os.pipe()
    with os.fdopen(read, "rb") as stdout, os.fdopen(write, "wb", buffering=0) as sender:
        proc = SimpleNamespace(stdout=stdout)
        pending = bytearray()
        sender.write(b'log line\nFC {"part":0}\nFC {"part":1}\nFC {')
        assert pull(proc, 1, pending) == {"part": 0}
        assert pull(proc, 1, pending) == {"part": 1}
        with pytest.raises(TimeoutError):
            pull(proc, 0.02, pending)
