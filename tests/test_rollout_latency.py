import threading
import time
from concurrent.futures import ThreadPoolExecutor

import pytest
from test_rollouts import ROOT, grade, propose, replay, reviewed, send, transition
from test_rollouts import aws_managed as aws_managed
from test_rollouts import pair as pair

from faraday_compute import inference
from faraday_compute.inference_queue import InferenceQueue
from faraday_compute.portability import Completion


def test_queue_time_survives_admission_retry_without_counting_rejected_calls(pair, monkeypatch):
    api, _, _, candidate, calls = pair
    shadow = transition(api, candidate, "shadow")
    assert replay(api, shadow).json()["passed"]
    stage = transition(api, candidate)
    entered, release, waiting = (threading.Event() for _ in range(3))
    pause = InferenceQueue.pause

    async def notice(self, *args):
        waiting.set()
        await pause(self, *args)

    def complete(endpoint, messages):
        calls.append(endpoint.name)
        if not entered.is_set():
            entered.set()
            assert release.wait(10)
        return Completion("answer", prompt_tokens=2, completion_tokens=1, usage_reported=True)

    monkeypatch.setattr(InferenceQueue, "pause", notice)
    monkeypatch.setattr(inference, "AwsCompleter", lambda _: complete)
    with ThreadPoolExecutor(2) as pool:
        first = pool.submit(send, api, stage, "candidate")
        try:
            assert entered.wait(5)
            assert (
                send(api, stage, "candidate", **{"X-Faraday-Queue-Seconds": "0"})[1].status_code
                == 429
            )
            queued = pool.submit(send, api, stage, "candidate", **{"X-Faraday-Queue-Seconds": "10"})
            assert waiting.wait(5)
            time.sleep(0.055)
        finally:
            release.set()
        first_reply = first.result(8)[1]
        second_reply = queued.result(8)[1]
    assert first_reply.status_code == second_reply.status_code == 200
    assert len(calls) == 3  # One shadow plus the two admitted calls
    receipt = second_reply.json()["faraday"]
    metrics = api.get(ROOT).json()["health"]["metrics"]["candidate"]

    assert metrics["total"] == 2
    assert receipt["service_ms"] >= receipt["elapsed_ms"] + 50
    times = sorted(r.json()["faraday"]["service_ms"] for r in (first_reply, second_reply))
    assert metrics["service_timed"] == 2
    assert metrics["service_p50_ms"] == times[0]
    assert metrics["service_p95_ms"] == times[1]


def test_optional_service_limit_binds_approval_and_rechecks_late_slow_requests(pair, monkeypatch):
    from types import SimpleNamespace

    from faraday_compute import inference_queue

    api, _, baseline, candidate, _ = pair
    proposal = propose(api, candidate)
    proposal["policy"]["max_service_p95_ms"] = 5000
    approval = reviewed(api, proposal)
    changed = {**approval, "policy": {**approval["policy"], "max_service_p95_ms": 6000}}
    assert api.post(ROOT + "/apply", json=changed).status_code == 409
    assert api.get(ROOT).json()["observed"] is None
    assert api.post(ROOT + "/apply", json=approval).json()["status"] == "applied"
    stage = api.get(ROOT).json()
    assert replay(api, stage).json()["passed"]
    shadow = api.get(ROOT).json()["health"]["metrics"]["shadow"]
    assert shadow["service_p95_ms"] >= shadow["p95_ms"]
    stage = transition(api, candidate)
    rid, result = send(api, stage, "candidate")
    assert result.status_code == 200
    assert grade(api, stage, rid).json()["passed"]
    # Simulate a six-second wait without slowing the provider or changing its deadline.
    lag = SimpleNamespace(
        time=time.time, monotonic=time.monotonic, perf_counter=lambda: time.perf_counter() - 6
    )
    monkeypatch.setattr(inference_queue, "time", lag)
    _, primary = send(api, stage, "baseline")
    assert primary.json()["faraday"]["service_ms"] >= 6000
    pending = reviewed(api, propose(api, candidate, "advance"))
    rid, result = send(api, stage, "candidate")
    assert result.json()["faraday"]["elapsed_ms"] < 1000
    assert grade(api, stage, rid).json()["passed"]
    health = api.get(ROOT).json()["health"]
    assert health["metrics"]["baseline"]["service_p95_ms"] >= 6000
    assert health["metrics"]["candidate"]["service_p95_ms"] >= 6000
    assert health["blockers"] == ["Server p95 including queue time exceeds the limit"]
    assert api.post(ROOT + "/apply", json=pending).status_code == 409
    assert api.get(ROOT).json()["observed"]["percent"] == 10
    assert transition(api, candidate, "rollback")["endpoint"] == baseline


def test_missing_service_time_is_explicit_and_blocks_only_an_opted_in_release(pair):
    import json

    api, runs, _, candidate, _ = pair
    for limited in [False, True]:
        proposal = propose(api, candidate)
        if limited:
            proposal["policy"]["max_service_p95_ms"] = 6000
        approval = reviewed(api, proposal)
        assert api.post(ROOT + "/apply", json=approval).json()["status"] == "applied"
        assert api.post(ROOT + "/apply", json=approval).json()["status"] == "applied"
        shadow = api.get(ROOT).json()
        assert ("max_service_p95_ms" in shadow["observed"]["policy"]) == limited
        assert replay(api, shadow).json()["passed"]
        stage = transition(api, candidate)
        rid, _ = send(api, stage, "candidate")
        assert grade(api, stage, rid).json()["passed"]
        assert send(api, stage, "candidate")[1].status_code == 200
        with runs.store.connection() as db:
            body = json.loads(
                db.execute("SELECT body FROM inference_requests WHERE id=?", (rid,)).fetchone()[
                    "body"
                ]
            )
            del body["service_ms"]  # A receipt recorded before the new timing was available.
            db.execute("UPDATE inference_requests SET body=? WHERE id=?", (json.dumps(body), rid))
        health = api.get(ROOT).json()["health"]
        observed = health["metrics"]["candidate"]
        assert observed["service_timed"] == 1
        assert observed["service_p50_ms"] is observed["service_p95_ms"] is None
        assert observed["p95_ms"] is not None
        if limited:
            assert health["blockers"] == ["Server timing including queue time is incomplete"]
            assert (
                api.post(ROOT + "/preview", json=propose(api, candidate, "advance")).status_code
                == 409
            )
        else:
            assert transition(api, candidate)["observed"]["percent"] == 50
        transition(api, candidate, "rollback")


def test_optional_limit_validation_preserves_the_legacy_wire_format():
    from pydantic import ValidationError

    from faraday_compute.rollouts import Approval, Criteria

    original = dict(min_samples=1, min_score=0.9, max_error_rate=0.0, max_p95_ms=1000)
    assert Criteria(**original).model_dump(mode="json") == original
    approval = dict(
        id="00000000-0000-4000-8000-000000000001",
        expected_digest="a" * 64,
        action="shadow",
        reason="Verify stage",
        endpoint="candidate",
        policy=original,
        approval_sha256="b" * 64,
    )
    for supplied in (original, dict(original, max_service_p95_ms=None)):
        assert Approval(**dict(approval, policy=supplied)).model_dump(mode="json") == approval
    limited = dict(approval, policy=dict(original, max_service_p95_ms=2000))
    assert Approval(**limited).model_dump(mode="json") == limited
    for value in (True, 0, -1, 1.5, "3", 3600001):
        with pytest.raises(ValidationError):
            Criteria(**original, max_service_p95_ms=value)
