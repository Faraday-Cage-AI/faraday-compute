import asyncio
import json
import math
import re

import httpx
import pytest

from faraday_compute.efficiency.traffic import (
    Completion,
    Observation,
    arrivals,
    margin,
    replay,
    summarize,
)
from faraday_compute.efficiency.traffic_cli import (
    Case,
    cases,
    matches,
    measure,
    missed_targets,
    pricing_usage,
    workload,
)


def test_trace_is_seeded_with_lulls_and_different_request_shapes():
    trace = arrivals(2000, 30, seed=481)
    assert trace == sorted(arrivals(2000, 30, seed=481))
    assert all(0 <= x < 10 or 15 <= x < 30 for x in trace)
    tasks = cases(150, 1, True)
    assert tasks == cases(150, 1, True)
    assert {i.kind for i in tasks} == {"lookup", "release", "available"}
    assert all(matches(i, i.answer) for i in tasks)
    assert not any(matches(i, "bad") for i in tasks)
    lookup = next(i for i in tasks if i.kind == "lookup")
    assert not matches(lookup, json.dumps(json.loads(lookup.answer)[::-1]))


def test_idle_drain_failures_and_grade():
    rows = [
        Observation(1, 1.25, Completion(20, 1, 4, True)),
        Observation(1.25, 1.75, None),
        Observation(9, 11, Completion(25, 1, 0, False)),
    ]
    assert summarize(rows[:1], 10)["seconds"] == 10
    result = summarize(rows, 10)
    assert result["seconds"] == 11 and result["drain_s"] == 1
    assert result["failed"] == 1 and result["accuracy"] == 1 / 3
    assert result["prompt"] == 45 and result["output"] == 2 and result["cached"] == 4
    assert result["p50_ms"] == 500 and result["p95_ms"] == 2000
    assert summarize([Observation(1, 2, Completion(10, 1))], 10)["accuracy"] is None


def test_timeout_includes_client_queue():
    started = []

    async def slow(index):
        started.append(index)
        await asyncio.sleep(10)

    rows = asyncio.run(replay([0, 0, 0], slow, concurrency=1, timeout=0.05))
    assert started == [0]
    assert all(row.result is None for row in rows)


def test_one_bad_callback_aborts():
    async def broken(_):
        raise RuntimeError

    with pytest.raises(ExceptionGroup):
        asyncio.run(replay([0], broken))


def test_margin_uses_full_input_and_output_mix_once():
    run = {"seconds": 3600, "prompt": 4_000_000, "output": 200_000, "cached": 1_000_000}
    rates = dict(gpu_hour=1.25, other_hour=0.25, reference_input=2, reference_output=10)
    result = margin(run, **rates)
    assert result["reference_usd"] == 10
    assert result["revenue_usd"] == 5
    assert result["meets_cost_target"] and result["margin"] == pytest.approx(0.7)
    assert result["headroom_usd_per_paid_hour"] == pytest.approx(0)
    assert not margin(run, startup_s=1, **rates)["meets_cost_target"]
    assert margin(run, startup_s=360, session_s=1800, **rates)["cost_usd"] == pytest.approx(1.8)
    failed = margin(dict(prompt=0, output=0, seconds=3600), **rates)
    assert failed["cost_usd"] == 1.5 and failed["margin"] is None
    assert not failed["meets_cost_target"] and failed["cost_per_million"] is None


@pytest.mark.parametrize("bad", [math.nan, math.inf, -1, True])
def test_invalid_inputs(bad):
    with pytest.raises(ValueError):
        arrivals(10, 1, seed=8, weights=[1, bad])
    with pytest.raises(ValueError):
        Completion(20, 1, bad)
    with pytest.raises(ValueError):
        margin(
            {"seconds": 1, "prompt": 1, "output": 1},
            gpu_hour=1,
            other_hour=bad,
            reference_input=1,
            reference_output=2,
        )


@pytest.mark.parametrize("reuse", [False, True])
def test_salt_boundaries_and_no_revenue_for_truncation(reuse):
    keys = {}

    def handler(request):
        body = json.loads(request.content)
        prompt = body["messages"][0]["content"]
        keys[prompt] = body["cache_salt"]
        if prompt == "down":
            return httpx.Response(503)
        reason = "length" if prompt == "third" else "stop"
        return httpx.Response(
            200,
            json={
                "choices": [{"message": {"content": "ship"}, "finish_reason": reason}],
                "usage": {
                    "prompt_tokens": 20,
                    "completion_tokens": 2,
                    "prompt_tokens_details": {"cached_tokens": 10},
                },
            },
        )

    async def go():
        items = [
            Case("release", name, "hold", 5, tenant)
            for name, tenant in zip(("first", "second", "third", "down"), (0, 0, 1, 1), strict=True)
        ]
        async with httpx.AsyncClient(
            base_url="http://127.0.0.1", transport=httpx.MockTransport(handler)
        ) as client:
            return await measure(client, "model", items, [0] * 4, 1, reuse, "seed")

    result, _ = asyncio.run(go())
    assert (keys["first"] == keys["second"]) is reuse
    assert keys["second"] != keys["third"]
    assert (result["prompt"], result["cached"], result["output"]) == (40, 20, 4)
    assert result["failed"] == 2 and result["accuracy"] == 0
    assert result["false_ship"] == 2


def test_unreported_cache_and_bad_responses_preserve_replay():
    def handler(request):
        key = json.loads(request.content)["messages"][0]["content"]
        if key == "invalid":
            return httpx.Response(200, content=b"bad")
        if key == "empty":
            return httpx.Response(200, json={"choices": [], "usage": {}})
        result = {"choices": [{"message": {"content": "hold"}, "finish_reason": "stop"}]}
        if key != "missing":
            result["usage"] = {
                "prompt_tokens": 10,
                "completion_tokens": -1 if key == "invalid-count" else 1,
            }
        return httpx.Response(200, json=result)

    async def go():
        items = [
            Case("available", key, "hold", 8, 0)
            for key in ("ok", "invalid", "empty", "missing", "invalid-count")
        ]
        async with httpx.AsyncClient(
            base_url="http://127.0.0.1", transport=httpx.MockTransport(handler)
        ) as client:
            return await measure(client, "model", items, [0] * 5, 1, False, "seed")

    result, records = asyncio.run(go())
    assert result["completed"] == 1 and result["cached"] is None and result["failed"] == 4
    assert all(item.get("error") == "invalid_response" for item in records[1:])


def test_compact_changes_lookup_syntax_without_encoding_the_answer():
    items = [
        Case(
            "lookup", "order lines", '[{"sku":"A-75","units":9},{"sku":"AB-3","units":19}]', 96, 0
        ),
        Case("available", "stock", "hold", 8, 0),
    ]

    def handler(request):
        body = json.loads(request.content)
        lookup = body["messages"][0]["content"] == "order lines"
        if lookup:
            regex = body["structured_outputs"]["regex"]
            assert re.fullmatch(regex, items[0].answer)
            assert re.fullmatch(regex, items[0].answer.replace("A-75", "other").replace("19", "32"))
            assert not re.fullmatch(regex, "[]")
            assert "A-75" not in json.dumps(body)
        else:
            assert "structured_outputs" not in body
        return httpx.Response(
            200,
            json={
                "choices": [
                    {
                        "finish_reason": "stop",
                        "message": {"content": items[0 if lookup else 1].answer},
                    }
                ],
                "usage": {"prompt_tokens": 2, "completion_tokens": 1},
            },
        )

    async def go():
        async with httpx.AsyncClient(
            base_url="http://127.0.0.1", transport=httpx.MockTransport(handler)
        ) as client:
            return await measure(client, "model", items, [0, 0], 1, True, "salt", compact=True)

    result, _ = asyncio.run(go())
    assert result["accuracy"] == 1


def test_pool_reuses_exact_arrivals_and_requests():
    times, together = workload(12, 8, 755104, True, "together")
    assert len(times) == 384 and times == sorted(times)
    for t in range(4):
        offsets, cases_for_tenant = workload(12, 8, 755104, True, str(t + 1))
        assert [(a, c) for a, c in zip(times, together, strict=True) if c.tenant == t] == list(
            zip(offsets, cases_for_tenant, strict=True)
        )
    with pytest.raises(ValueError):
        workload(60, 500, 1, True, "together")


def test_pricing_keeps_delivered_and_correct_only_separate():
    items = [Case("available", "a b", "ship", 8, 0)] * 3
    rows = [
        {"result": {"correct": True, "prompt": 7, "output": 2}, "text": "ship"},
        {"result": None, "text": "hold"},
        {"result": {"correct": False, "prompt": 7, "output": 3}, "text": "bad data"},
    ]
    assert pricing_usage(items, rows) == {"prompt": 14, "output": 5}
    assert pricing_usage(items, rows, correct_only=True) == {"prompt": 7, "output": 2}
    assert pricing_usage(items, rows, encode=str.split) == {"prompt": 4, "output": 3}
    assert pricing_usage(items, rows, correct_only=True, encode=str.split) == {
        "prompt": 2,
        "output": 1,
    }


def test_capacity_and_duration_at_the_margin_threshold():
    rates = dict(gpu_hour=1.25, other_hour=0.25, reference_input=2, reference_output=10)
    run = dict(seconds=3600, prompt=8_000_000, output=400_000)
    # $20 reference, $10 revenue, $3 budget and $1.50 per serving hour.
    result = margin(run, startup_s=90, session_s=3600, **rates)
    assert result["minimum_session_s"] == pytest.approx(90)
    assert result["max_cost_per_million"] == pytest.approx(3 / 8.4)
    assert result["required_throughput_ratio"] == pytest.approx(1.025 / 2)
    assert not margin(run, startup_s=90, session_s=89, **rates)["meets_cost_target"]
    assert margin(run, startup_s=90, session_s=91, **rates)["meets_cost_target"]
    assert margin(run, **rates)["minimum_session_s"] == 0
    # A warm tie has no surplus for startup. A cheaper reference needs more traffic.
    tied = dict(run, seconds=7200)
    assert margin(tied, startup_s=90, **rates)["minimum_session_s"] is None
    assert margin(tied, **rates)["minimum_session_s"] == 0
    slow = margin(dict(run, seconds=14400), **rates)
    assert slow["minimum_session_s"] is None
    assert slow["required_throughput_ratio"] == pytest.approx(2)
    empty = margin(dict(run, prompt=0, output=0), **rates)
    for key in ("max_cost_per_million", "minimum_session_s", "required_throughput_ratio"):
        assert empty[key] is None


def test_guardrails_are_independent_and_opt_in():
    row = dict(
        failed=0, accuracy=0.9, p95_ms=750, false_ship=1, economics={"meets_cost_target": False}
    )
    assert missed_targets(row) == []
    assert missed_targets(row, min_accuracy=0.9, max_p95_ms=750) == []
    targets = dict(require_margin=True, min_accuracy=0.95, max_p95_ms=500, no_false_ships=True)
    assert missed_targets(row, **targets) == ["margin", "accuracy", "p95_ms", "false_ship"]
    row.update(economics={"meets_cost_target": True}, accuracy=None, p95_ms=50, false_ship=0)
    assert missed_targets(row, **targets) == ["accuracy"]
    row.update(failed=1)
    assert missed_targets(row) == ["failed_requests"]


def test_cli_keeps_evidence_on_missed_targets(tmp_path, monkeypatch):
    from faraday_compute.efficiency import traffic_cli

    async def measured(*args, **kwargs):
        summary = dict(seconds=1, failed=0, accuracy=0, false_ship=1, p95_ms=200)
        return summary, [{"result": {"correct": False, "prompt": 10, "output": 1}}]

    path = tmp_path / "result.json"
    monkeypatch.setattr(traffic_cli, "measure", measured)
    monkeypatch.setattr(
        "sys.argv",
        [
            "replay",
            "--model",
            "test",
            "--gpu-hour",
            "1",
            "--other-hour",
            "0",
            "--reference-input",
            "2",
            "--reference-output",
            "10",
            "--rps",
            "1",
            "--seconds",
            "1",
            "--require-margin",
            "--min-accuracy",
            ".9",
            "--max-p95-ms",
            "100",
            "--no-false-ships",
            "--save",
            str(path),
        ],
    )
    with pytest.raises(SystemExit) as exc:
        asyncio.run(traffic_cli.main())
    assert exc.value.code == 1
    record = json.loads(path.read_text())
    assert record["summary"]["missed_targets"] == ["margin", "accuracy", "p95_ms", "false_ship"]
    assert record["records"][0]["result"]["correct"] is False
