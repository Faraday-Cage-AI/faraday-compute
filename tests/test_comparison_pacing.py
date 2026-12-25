from types import SimpleNamespace

import pytest
from pydantic import ValidationError
from test_environment_runs import choices
from test_environments import benchmark as benchmark
from test_environments import environment as environment

from faraday_compute import environment_execution
from faraday_compute.environment_execution import ComparisonExecution
from faraday_compute.environment_schedule import pacing_expiry
from faraday_compute.mcp.benchmarks import Benchmark


class Clock:
    current = 0.0

    def monotonic(self):
        return self.current

    def sleep(self, seconds):
        self.current += seconds


def test_pacing_is_optional_and_bound_to_approval(benchmark):
    service, manifest, calls, _ = benchmark
    old = service.plan(manifest["id"], choices())
    limited = choices(requests_per_minute={"baseline": 10})
    plan = service.plan(manifest["id"], limited)
    assert "requests_per_minute" not in old["spec"]
    unpaced = Benchmark(environment_id=manifest["id"], **old["spec"], requests_per_minute={})
    assert "requests_per_minute" not in unpaced.model_dump(mode="json")
    assert "requests_per_minute" in Benchmark.model_json_schema()["properties"]
    assert plan["spec"]["requests_per_minute"] == {"baseline": 10}
    assert plan["approval_digest"] != old["approval_digest"]
    assert plan["budgets"] == old["budgets"]
    assert not plan["blockers"] and not calls
    args = Benchmark(environment_id=manifest["id"], **plan["spec"])
    assert args.model_dump(mode="json", exclude={"environment_id"})["requests_per_minute"] == {
        "baseline": 10
    }


@pytest.mark.parametrize("limits", [{"other": 10}, {"baseline": 0}, {"baseline": True}])
def test_invalid_rate(limits):
    with pytest.raises(ValidationError):
        choices(requests_per_minute=limits)


def test_too_slow_for_final_test_blocks_before_admission(benchmark):
    service, manifest, calls, _ = benchmark
    spec = choices(requests_per_minute={"baseline": 10}, deadline_seconds=18, split="test")
    plan = service.plan(manifest["id"], spec)
    assert "comparison_rate_deadline" in {item["code"] for item in plan["issues"]}
    assert not plan["test_used"] and not calls and not service.inference.requests()


def test_tool_steps_and_separate_cases_share_one_clock(benchmark, monkeypatch):
    service, manifest, calls, _ = benchmark
    clock = Clock()
    monkeypatch.setattr(environment_execution, "time", clock)
    starts = []
    complete = service.inference.complete

    def observe(*args, **kwargs):
        starts.append(clock.current)
        return complete(*args, **kwargs)

    monkeypatch.setattr(service.inference, "complete", observe)
    report = service.run(manifest["id"], choices(requests_per_minute={"baseline": 10}))
    assert starts == [0, 6, 12, 18]
    assert report["status"] == "completed" and len(calls) == 4
    assert [c["pacing_wait_ms"] for c in report["cases"]] == [6000, 12000]
    assert report["request_accounting"]["completed"] == 4


def test_stop_during_wait_does_not_reserve_another_call(benchmark, monkeypatch):
    service, manifest, calls, _ = benchmark
    clock = Clock()
    monkeypatch.setattr(environment_execution, "time", clock)
    cancelled = False

    def stop(seconds):
        nonlocal cancelled
        clock.current += seconds
        cancelled = True

    clock.sleep = stop
    spec = choices(requests_per_minute={"baseline": 10})
    report = service.run(manifest["id"], spec, authorize=lambda *_: not cancelled)
    assert report["stop_reason"] == "stop_requested"
    assert len(report["request_ids"]) == len(calls) == 1


def test_pacing_does_not_catch_up_or_delay_another_endpoint(benchmark, monkeypatch):
    service, manifest, _, _ = benchmark
    clock = Clock()
    monkeypatch.setattr(environment_execution, "time", clock)
    spec = choices(models=["baseline", "candidate"], requests_per_minute={"baseline": 10})
    run = ComparisonExecution(
        service, spec, [], manifest, {"plan": {"batches": [], "maximum_model_requests": 8}}, None
    )
    first = SimpleNamespace(execution=run, model="baseline", row={})
    second = SimpleNamespace(execution=run, model="baseline", row={})
    pace = environment_execution.ComparisonCase._pace
    assert pace(first, 10)
    clock.current = 100
    assert pace(first, 10)
    assert pace(second, 10)
    assert clock.current == 106 and second.row["pacing_wait_ms"] == 6000
    other = SimpleNamespace(execution=run, model="candidate", row={})
    assert pace(other, 5)
    assert clock.current == 106
    assert run.next_dispatch == {"baseline": 112, "candidate": 118}

    # A 12th dispatch cannot burst through a ten-per-minute ceiling.
    starts = [clock.current]
    for _ in range(11):
        assert pace(first, 10)
        starts.append(clock.current)
    assert all(x - y >= 60 for x, y in zip(starts[10:], starts[:-10], strict=True))


@pytest.mark.parametrize("seconds,blocked", [(60, True), (90, True), (91, False)])
def test_final_deadline_covers_sequential_model_batches(benchmark, seconds, blocked):
    service, manifest, calls, _ = benchmark
    # Both models need four calls at 4 rpm. Each fits in 45s in isolation.
    spec = choices(
        models=["baseline", "candidate"],
        requests_per_minute={"baseline": 4, "candidate": 4},
        deadline_seconds=seconds,
        split="test",
    )
    plan = service.plan(manifest["id"], spec)
    limits = [i["endpoint"] for i in plan["issues"] if i["code"] == "comparison_rate_deadline"]
    assert limits == (["candidate"] if blocked else [])
    assert not plan["test_used"] and not calls and not service.inference.requests()


def test_pacing_keeps_clocks_across_interleaved_batches():
    schedule = [
        {"model": name, "maximum_requests": 2} for name in ("baseline", "candidate", "baseline")
    ]
    settings = dict(
        models=["baseline", "candidate"],
        requests_per_minute={"baseline": 6, "candidate": 12},
    )
    # Dispatch at 0,10 / 10,15 / 20,30. Neither resetting the baseline
    # clock nor summing two independent 30 and 5 second limits is correct.
    assert pacing_expiry(schedule, choices(**settings, deadline_seconds=30)) == "baseline"
    assert pacing_expiry(schedule, choices(**settings, deadline_seconds=31)) is None
