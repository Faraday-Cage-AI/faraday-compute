"""Offline contract and cost checks for the synthetic two-turn benchmark."""

import json
import sys
from types import SimpleNamespace
from uuid import UUID, uuid4

import httpx
import pytest

from faraday_compute.inference_packed import ChatRequest, PromptBatch


@pytest.fixture
def job(monkeypatch):
    monkeypatch.syspath_prepend("examples")
    import benchmark_lookups as demo

    sid = uuid4().hex
    state = SimpleNamespace(
        demo=demo,
        run=uuid4(),
        posts=[],
        compact=False,
        waits=[],
        elapsed=0,
        fault=None,
        serving=dict(
            session_id=sid,
            model="managed-" + sid,
            available=True,
            instance="ml.g5.xlarge",
            hourly_usd="1.40",
            max_batch_size=8,
            max_concurrency=8,
            requests_remaining=96,
            budget_requests_remaining=96,
            request_hold_usd="0.01",
            max_output_tokens=48,
        ),
    )
    tasks = {item["input"]: item for item in demo.cases()}

    def handle(request):
        if request.method == "GET":
            assert request.url.path == "/v1/trained-models/" + state.run.hex
            return httpx.Response(200, json=dict(access=dict(allowed=True), serving=state.serving))
        assert request.method == "POST"
        data = json.loads(request.content)
        assert data["model"] == "managed-" + sid and data["max_tokens"] == 48
        packed = request.url.path == "/v1/inference/batches"
        if packed:
            PromptBatch.model_validate(data)
            items = data["items"]
        else:
            assert request.url.path == "/v1/chat/completions"
            ChatRequest.model_validate(data)
            items = [dict(id=request.headers["Idempotency-Key"], messages=data["messages"])]
        state.posts.append(len(items))
        state.waits.append(request.headers.get("X-Faraday-Queue-Seconds"))
        state.elapsed += 1
        if state.fault == "network" and len(state.posts) == 2:
            raise httpx.ReadTimeout("no response")
        replies = []
        for i, item in enumerate(items):
            assert UUID(item["id"]).version == 4
            history = item["messages"]
            compact = state.compact and history[0]["content"] == demo.GUIDE[1]
            if compact:
                assert len(history) == 2
                task, actual = (
                    history[1]["content"].removeprefix("Task: ").split("\nRecorded tool result: ")
                )
            else:
                context, task = history[1]["content"].split("\nTask: ")
                assert json.loads(context.removeprefix("Tools: ")) == demo.CHOICES
            row = tasks[task]
            call = row["calls"][0]
            action = dict(tool=call["name"], arguments=call["arguments"])
            if len(history) == 2 and not compact:
                assert history[0]["content"] == demo.GUIDE[0]
                if state.fault == "one valid" and i:
                    action["arguments"] = {}
                if state.fault == "early":
                    action = dict(final=row["expected"])
            else:
                if compact:
                    result = json.loads(actual)
                else:
                    assert len(history) == 4 and history[0]["content"] == demo.GUIDE[1]
                    assert json.loads(history[2]["content"]) == action
                    result = json.loads(
                        history[3]["content"].removeprefix("Recorded tool result: ")
                    )
                assert result == call["result"]
                action = dict(final=result["previous_status" if state.fault == "old" else "status"])
            choice = dict(
                finish_reason="length" if state.fault == "cut" else "stop",
                message=dict(role="assistant", content=json.dumps(action)),
            )
            replies.append(dict(id=item["id"], model=data["model"], choices=[choice]))
            if state.compact:
                usage = dict(prompt_tokens=5 if compact else 10, completion_tokens=2)
                if state.fault == "missing usage" and len(state.posts) == 2 and i == 3:
                    usage["total_tokens"] = 0
                replies[-1]["usage"] = usage
        if state.fault == "reorder":
            replies.reverse()
        return httpx.Response(
            200, json=dict(model=data["model"], items=replies) if packed else replies[0]
        )

    monkeypatch.setattr(demo, "time", SimpleNamespace(perf_counter=lambda: state.elapsed))
    with httpx.Client(
        base_url="https://workspace.invalid", transport=httpx.MockTransport(handle)
    ) as client:
        state.call = lambda width=8, cap="0.96", wait=0: demo.benchmark(
            client, state.run, width, cap, wait, compact=state.compact
        )
        yield state


def test_offline_plan_needs_no_account(job, monkeypatch, capsys):
    monkeypatch.setattr(sys, "argv", ["benchmark_lookups.py"])
    monkeypatch.setattr(job.demo.api, "connection", lambda: pytest.fail("unexpected network"))
    job.demo.main()
    plan = json.loads(capsys.readouterr().out)
    assert plan["max_calls"] == 96 and plan["tasks"] == 48
    assert (
        plan["cases_sha256"] == "2f288a150f240fa5b281afb567abc33a65185b62a1cdcc63a21073230924f6b0"
    )


@pytest.mark.parametrize("width", [1, 4, 8])
def test_account_for_entire_two_turn_wall_time(job, width):
    result = job.call(width)
    assert result["complete"] and result["correct"] == 48 and result["calls"] == 96
    assert job.posts == [width] * (96 // width)
    assert len({rid for ids in result["receipts"].values() for rid in ids}) == 96
    assert result["active_usd_per_1000_correct"] == pytest.approx(
        1.4 * len(job.posts) / 3600 * 1000 / 48
    )
    assert result["group_p95_ms"] == 2000
    assert "ref-" not in json.dumps(result)


@pytest.mark.parametrize("fault", ["early", "cut", "old"])
def test_no_credit_for_skipping_tools_truncation_or_previous_status(job, fault):
    job.fault = fault
    result = job.call()
    assert result["complete"] and result["correct"] == 0
    assert result["active_usd_per_1000_correct"] is None
    assert result["calls"] == (96 if fault == "old" else 48)


def test_only_valid_calls_get_a_followup(job):
    job.fault = "one valid"
    job.serving["hourly_usd"] = None
    r = job.call()
    assert r["correct"] == 6 and r["calls"] == 54 and job.posts == [8, 1] * 6
    assert r["active_compute_usd"] is r["active_usd_per_1000_correct"] is None


@pytest.mark.parametrize("fault", ["network", "reorder"])
def test_uncertain_send_keeps_ids_and_stops(job, fault):
    job.fault = fault
    r = job.call()
    assert not r["complete"] and "active_compute_usd" not in r
    assert len(job.posts) == (2 if fault == "network" else 1)
    assert sum(map(len, r["receipts"].values())) == sum(job.posts)


@pytest.mark.parametrize(
    "field,value",
    [
        ("model", "replaced"),
        ("max_batch_size", 4),
        ("budget_requests_remaining", 95),
        ("requests_remaining", 95),
        ("max_concurrency", 4),
        ("available", False),
        ("max_output_tokens", 47),
        ("request_hold_usd", "0.01001"),
    ],
)
def test_preflight_covers_both_turns(job, field, value):
    job.serving[field] = value
    with pytest.raises(job.demo.api.SessionError):
        job.call()
    assert job.posts == []


def test_wait_is_explicit_and_bounded_on_both_turns(job):
    with pytest.raises(job.demo.api.SessionError):
        job.call(wait=16)
    assert not job.posts
    job.fault = "one valid"
    result = job.call(wait=5)
    assert result["queue_seconds"] == 5 and job.waits == ["5"] * 12


def test_compact_final_preserves_evidence_and_counts_wall_once(job):
    job.compact = True
    result = job.call()
    assert result["correct"] == 48 and result["calls"] == 96
    assert result["protocol"] == "lookup-compact-v1"
    assert result["cases_sha256"] == job.demo.plan(8)["cases_sha256"]
    assert result["turns"]["tool"] == dict(
        seconds=6, dispatches=6, requests=48, prompt_tokens=480, completion_tokens=96
    )
    assert result["turns"]["answer"] == dict(
        seconds=6, dispatches=6, requests=48, prompt_tokens=240, completion_tokens=96
    )
    assert result["seconds"] == 12 and result["other_seconds"] == 0
    assert result["tokens_per_second"] == 912 / 12
    assert result["active_usd_per_million_tokens"] == pytest.approx(
        1.4 * 12 / 3600 * 1_000_000 / 912
    )


def test_bad_usage_cannot_create_a_unit_price(job):
    job.compact = True
    job.fault = "missing usage"
    result = job.call()
    assert result["turns"]["answer"]["prompt_tokens"] is None
    assert result["turns"]["tool"]["prompt_tokens"] == 480
    assert result["tokens_per_second"] is result["active_usd_per_million_tokens"] is None
    assert result["correct"] == 48 and result["active_usd_per_1000_correct"] > 0


def test_compact_mode_rejects_the_old_status(job):
    job.compact = True
    job.fault = "old"
    result = job.call()
    assert result["correct"] == 0 and result["active_usd_per_1000_correct"] is None
