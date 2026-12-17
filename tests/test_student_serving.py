import asyncio
import json
import random
from uuid import uuid4

import httpx
import pytest
from pydantic import ValidationError

from faraday_compute.efficiency.batching import BatchError, StudentBatcher
from faraday_compute.efficiency.distill import _fit_student, _size
from faraday_compute.table_tree import features, fit, predict, transform

PIN = dict(run_id=str(uuid4()), sha256="d" * 64, bits=8, evidence_kind="synthetic")


def test_category_first_can_remove_an_incidental_scale_split():
    rng = random.Random(43)
    terms = features(list(range(3)), [0, 1])
    data, targets = [], []
    for fine in (0, 1):
        limit = 8 if fine else 32
        for i in range(24):
            diff = limit + [-6, -3, -2, -1, 0, 1, 4, 17][i % 8]
            low = rng.randint(20, 5000)
            data.append(transform([low + diff, low, fine], terms))
            targets.append(int(diff <= limit))
    greedy = fit(data, targets)
    simple = _fit_student(data, targets, [2])
    assert _size(simple) == (0, 4, 2)
    assert _size(greedy)[0] == 0
    assert predict([12008, 12000, 1], terms, greedy) == 0
    assert [
        predict([12000 + d, 12000, t], terms, simple) for d, t in [(8, 1), (9, 1), (32, 0), (33, 0)]
    ] == [1, 0, 1, 0]
    assert _fit_student(data, targets, []) == greedy


def connect(handler):
    return httpx.AsyncClient(
        transport=httpx.MockTransport(handler),
        base_url="https://example.invalid",
        follow_redirects=True,
    )


def response(req, **changes):
    assert req.url.path == "/v1/operator/inference-study/predict-student"
    payload = json.loads(req.content)
    rows = payload.pop("rows")
    predictions = ["yes" if r["Elapsed"] - r["Paused"] >= 15 else "no" for r in rows]
    return httpx.Response(
        200,
        json={
            **payload,
            "execution": "operator_cpu",
            "provider_requests": 0,
            "predictions": predictions,
            **changes,
        },
    )


def example(i):
    return {"Tier": "urgent", "Elapsed": i, "Paused": 1}


def test_separate_runs_with_identical_sha_and_no_cross_delivery():
    other = PIN | dict(run_id=str(uuid4()), bits=4)
    calls = []

    async def handler(req):
        payload = json.loads(req.content)
        rows = payload.pop("rows")
        assert payload in (PIN, other)
        calls.append((payload["bits"], len(rows)))
        if len(rows) == 32:
            await asyncio.sleep(0.01)
        return response(req)

    async def main():
        async with connect(handler) as client:
            async with StudentBatcher(client, **PIN) as a, StudentBatcher(client, **other) as b:
                with pytest.raises(ValidationError):
                    await a.predict({"Elapsed": True})
                results = await asyncio.gather(
                    *(m.predict(example(i)) for i in range(36) for m in (a, b))
                )
                assert results == ["no"] * 32 + ["yes"] * 40
                assert sorted(calls) == [(4, 4), (4, 32), (8, 4), (8, 32)]
            assert not client.is_closed

    asyncio.run(main())


@pytest.mark.parametrize(
    "change",
    [
        {"run_id": str(uuid4())},
        {"sha256": "f" * 64},
        {"bits": 16},
        {"evidence_kind": "live"},
        {"provider_requests": 1},
        {"provider_requests": False},
        {"execution": "remote"},
        {"predictions": ["yes", "no"]},
        {"predictions": ["Other\nresponse"]},
    ],
)
def test_no_retries_or_unverified_results(change):
    async def main():
        calls = []

        def handler(req):
            calls.append(req.url)
            return response(req, **change)

        async with connect(handler) as client:
            with pytest.raises(ValidationError):
                StudentBatcher(client, **(PIN | {"evidence_kind": "live"}))
            async with StudentBatcher(client, **PIN, wait_ms=0) as model:
                with pytest.raises(BatchError, match="^Could not verify this batch$"):
                    await model.predict(example(4))
        assert len(calls) == 1

    asyncio.run(main())
