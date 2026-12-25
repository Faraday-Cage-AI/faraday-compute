"""Synthetic credentials and loopback wires. Only the external exercise rents a GPU."""

import copy
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from faraday_compute.api import create_app
from faraday_compute.inference_models import InferenceEndpoint
from faraday_compute.order_practice import order_decision

with pytest.MonkeyPatch.context() as paths:
    paths.syspath_prepend(str(Path(__file__).resolve().parents[1]))
    from deploy.qualification import gpu, order_study, raw_cases, raw_studio, raw_worker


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
            assert len(lane.challenge(peers[name], groups[name].cases[0]["raw"])) == 5

        def run(name):
            for view in (0, 1):
                raw_studio.exercise(lanes[name], groups[name], view, pace=0)
            return lanes[name].verify(16, peers[name], raw_studio.request_id(0, 0))

        with ThreadPoolExecutor(max_workers=2) as threads:
            assert all(x["used"] == 16 for x in threads.map(run, lanes))
