import asyncio
import hashlib
import json

import pytest
from fastapi.testclient import TestClient
from test_structured_replay import sample
from test_workspace_mcp import operator, stdio, tool

from faraday_compute.api import create_app
from faraday_compute.efficiency.capacity import Report, Scenario, Window, price


def window():
    return dict(
        receipt="a" * 64,
        schedule="c" * 64,
        traffic="compact",
        implementation="direct",
        vcpu=0.5,
        target_rps=256,
        wait_ms=15,
        calls=400,
        seconds=4,
        ready_s=2,
        cpu_s=1.1,
        peak_mib=95,
        throttled=3,
        p50_ms=10,
        p95_ms=25,
        p99_ms=35,
        sent_bytes=230_000,
        received_bytes=160_000,
        correct_input=50000,
        correct_output=1500,
        models={
            "qwen3-8b": dict(
                archive="f" * 64, requests=1024, correct=1024, unsafe=0, failures=0, p95_ms=25
            )
        },
    )


def report(tenant, *windows):
    return dict(
        tenant=tenant,
        replay="d" * 64,
        kind="local-linux-arm64-structured-v1",
        windows=list(windows),
    )


def test_sizing_keeps_fixed_costs_during_lulls_and_rejects_slow_model():
    x = Window(**window())
    v = price(x, Scenario())
    assert v["passes"] and v["effective_rps"] == 256
    assert v["compute_hour"] == pytest.approx(3600 * (0.0000089944 + 2 * 0.0000009889))
    assert v["cost_hour"] == pytest.approx(v["compute_hour"] + 0.0525 + 0.25 + v["network_hour"])
    assert v["network_hour"] == pytest.approx(0.008 * 0.4212 + 0.09 * 1.2 * 0.16 * 0.9)
    assert v["revenue_hour"] == pytest.approx(0.5 * (0.1 * 50000 + 0.5 * 1500) / 1e6 * 900)
    assert v["max_reserve_hour"] == pytest.approx(0.3 * v["revenue_hour"] - v["cost_hour"] + 0.25)
    slow = price(x, Scenario(duty=0.1))
    assert not slow["passes"]
    assert slow["compute_hour"] == v["compute_hour"]
    assert slow["revenue_hour"] == pytest.approx(v["revenue_hour"] / 10)
    assert slow["network_hour"] == pytest.approx(v["network_hour"] / 10)
    x.models["qwen3-8b"].p95_ms = 51
    assert not price(x, Scenario())["passes"]
    assert price(x, Scenario(p95_ms=55))["passes"]
    x.models["qwen3-8b"].correct = 0
    x.correct_input = x.correct_output = 0
    assert price(x, Scenario())["margin"] is None
    assert not price(x, Scenario())["passes"]


@pytest.mark.parametrize(
    "bad",
    [
        {"calls": 20},
        {"seconds": 3.99},
        {"p95_ms": 80},
        {"peak_mib": 1025},
        {"vcpu": 0.4},
        {"correct_input": 0},
        {"cpu_s": float("inf")},
        {"correct_output": 10**8},
        {"text": "private"},
    ],
)
def test_reject_inconsistent_windows(bad):
    with pytest.raises(ValueError):
        Window(**(window() | bad))


def test_matching_schedules_and_receipts():
    with pytest.raises(ValueError):
        Report(**report("demo", window(), window()))
    with pytest.raises(ValueError):
        Report(**report("demo", window(), window() | {"receipt": "b" * 64, "schedule": "e" * 64}))
    with pytest.raises(ValueError):
        Scenario(duty=1.1)


def test_operator_mcp_scope_and_change_detection(settings, tmp_path, monkeypatch):
    payload = sample(settings.tenant)
    payload["candidates"] = [dict(model="qwen3-8b", archive="f" * 64, method="expanded")]
    replay = tmp_path / "replay.json"
    replay.write_text(json.dumps(payload))
    path = tmp_path / "capacity.json"
    path.write_text(json.dumps(report(settings.tenant, window())))
    monkeypatch.setenv("FARADAY_SERVING_REPLAY", str(replay))
    monkeypatch.setenv("FARADAY_CAPACITY_REPORT", str(path))
    monkeypatch.setenv("FARADAY_CAPACITY_SHA256", hashlib.sha256(path.read_bytes()).hexdigest())
    route = "/v1/operator/inference-study/capacity"
    auth = {"Authorization": "Bearer " + settings.token}
    with TestClient(create_app(settings)) as http:
        assert http.get(route).status_code == 401
        assert http.get(route + "?duty=0", headers=auth).status_code == 422
        value = http.get(route + "?duty=0.2", headers=auth).json()
        assert value["available"] and value["scope"].startswith("local-linux")
        assert value["windows"][0]["effective_rps"] == 51.2

    async def run():
        async with stdio(api, settings) as client:
            assert await tool(client, "compare_serving_capacity", duty=0.2) == {
                **value,
                "workspace_id": "home",
                "compute_target": "default",
            }

    with operator(settings) as api:
        asyncio.run(run())
    with TestClient(create_app(settings)) as http:
        payload["candidates"][0]["archive"] = "3" * 64
        replay.write_text(json.dumps(payload))
        assert http.get(route, headers=auth).status_code == 409
        payload["tenant"] = "another"
        replay.write_text(json.dumps(payload))
        assert http.get(route, headers=auth).json() == {"available": False}
        payload["tenant"] = settings.tenant
        replay.write_text(json.dumps(payload))
        path.write_text("private")
        failure = http.get(route, headers=auth)
        assert failure.status_code == 409 and "private" not in failure.text


@pytest.mark.parametrize("reserve", [0, 0.25, 1.5])
@pytest.mark.parametrize("sent,received", [(400, 400), (230_000, 160_000), (3_000_000, 4_000_000)])
def test_margin_minutes_match_whole_paid_hour_scenarios(reserve, sent, received):
    x = Window(**(window() | dict(sent_bytes=sent, received_bytes=received)))

    def quote(share):
        return price(x, Scenario(duty=share, reserve_hour=reserve))

    needed = quote(0.25)["margin_minutes"]
    assert needed == quote(1.0)["margin_minutes"]
    assert needed == next((m for m in range(1, 61) if quote(m / 60)["passes"]), None)
    x.models["qwen3-8b"].p95_ms = 60
    assert quote(1.0)["margin_minutes"] == needed
    assert not quote(1.0)["passes"]
    x.correct_input = x.correct_output = 0
    x.models["qwen3-8b"].correct = 0
    assert quote(1.0)["margin_minutes"] is None
