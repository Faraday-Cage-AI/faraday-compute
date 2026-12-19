"""No cloud credentials. Real timeouts are measured by the separate operator-run exercise."""

import base64
import io
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from types import SimpleNamespace

import pytest

with pytest.MonkeyPatch.context() as paths:
    paths.syspath_prepend(str(Path(__file__).resolve().parents[1]))
    from deploy.aws.cloud import live
    from deploy.qualification import continuation as ck
    from deploy.qualification import outage, replica, replica_pool


def make_pool(limit):
    policy = live.Requirements("a", "b", 1, 96, 90, 3, 500)
    rows = [
        live.Measurement(p, "gpu", "a", "b", 1, 96, 94, 1, 80, 1, k, 5, True)
        for k, p in enumerate(("aws", "modal", "shadeform"), 1)
    ]
    return live.ConcurrentPool(policy, rows, wall=lambda: 6, limit=limit)


def request(pool, key, send, ttl=4):
    return pool.dispatch(
        key,
        [1],
        send,
        deadline=time.monotonic() + ttl,
        verify=lambda row, answer, k, indices: answer == k,
    )


def test_saturated_pool_and_request_replay():
    pool = make_pool(4)
    entered = threading.Barrier(4)
    release = threading.Event()
    calls = {}

    def send(p, k, indices, remaining):
        calls.setdefault(k, []).append(p)
        if k != "waiting" and len(calls[k]) == 1:
            entered.wait(3)
            assert release.wait(3)
            if p == "aws":
                raise live.Unavailable
        return k

    with ThreadPoolExecutor(max_workers=4) as executor:
        work = [executor.submit(request, pool, str(i), send) for i in range(3)]
        entered.wait(3)
        assert pool.busy == {"aws", "modal", "shadeform"}
        with pytest.raises(live.NoCapacity, match="Duplicate"):
            request(pool, "0", send)
        with pytest.raises(live.NoCapacity, match="timeout"):
            request(pool, "short", send, 0.02)
        assert not pool.waiting
        pending = executor.submit(request, pool, "waiting", send)
        release.set()
        replies = [job.result() for job in [*work, pending]]
    assert {reply[1] for reply in replies} == {"0", "1", "2", "waiting"}
    assert sum(len(order) > 1 for order in calls.values()) == 1
    assert pool.failures == {"aws": "Unavailable"}
    assert not pool.active and not pool.busy and not pool.waiting


def test_corruption_quarantine_and_outage():
    pool = make_pool(1)
    with pytest.raises(live.BadReply):
        request(pool, "bad", lambda *args: "other")

    def fail(*args):
        raise TimeoutError

    with pytest.raises(live.NoCapacity):
        request(pool, "failure", fail)
    assert pool.failures == {
        "aws": "Integrity",
        "modal": "TimeoutError",
        "shadeform": "TimeoutError",
    }
    with pytest.raises(live.NoCapacity):
        request(pool, "late", lambda *args: pytest.fail("Retired route reused"))


def test_checkpoint_binding_and_immutable_restore():
    fixture = outage.identity()[0]
    raw = b"\x00" * 12
    state = dict(
        step=4,
        recipe=ck.RECIPE,
        adapter=replica.ADAPTER,
        training=fixture,
        payload=base64.b64encode(raw).decode(),
        sha256=ck.digest(raw),
    )

    def check(value):
        return ck.unpack(value, adapter=replica.ADAPTER, fixture=fixture, step=4)

    assert check(state) == raw
    for change in [
        dict(training="test"),
        dict(step=8),
        dict(adapter="other"),
        dict(payload="AA=="),
        dict(recipe="other"),
        dict(sha256="0" * 64),
    ]:
        with pytest.raises(ValueError):
            check(dict(state, **change))
    saved = {}

    def put(**kw):
        assert kw["IfNoneMatch"] == "*" and kw["ServerSideEncryption"] == "AES256"
        saved[kw["Key"]] = kw["Body"]

    store = SimpleNamespace(
        put_object=put, get_object=lambda **kw: {"Body": io.BytesIO(saved[kw["Key"]])}
    )
    digest = outage.commit(store, "private", "x/", 4, state)
    assert outage.restore(store, "private", "x/", 4, digest) == state
    saved["x/committed/4.json"] += b" "
    with pytest.raises(ValueError):
        outage.restore(store, "private", "x/", 4, digest)


def test_app_stop_must_observe_zero_tasks(monkeypatch, tmp_path):
    import json

    calls = []
    states = iter([("ephemeral", 1), ("stopped", 1), ("stopped", 0)])

    def check(command, **kw):
        calls.append(command[2])
        if command[2] == "stop":
            assert command[3:] == ["--yes", "ap-123"]
            return SimpleNamespace(stdout=b"")
        state, tasks = next(states)
        return SimpleNamespace(
            stdout=json.dumps(
                [
                    {
                        "App ID": "ap-123",
                        "State": state,
                        "Tasks": tasks,
                        "Description": "faraday-inference-drill",
                    }
                ]
            )
        )

    monkeypatch.setattr(replica_pool.subprocess, "run", check)
    monkeypatch.setattr(
        replica_pool, "time", SimpleNamespace(time=lambda: 20, sleep=lambda s: None)
    )
    summary = dict(modal_app="ap-123")
    assert replica_pool.stop_app(tmp_path, {}, summary)
    assert summary["modal_closed"] and calls == ["list", "stop", "list", "list"]
