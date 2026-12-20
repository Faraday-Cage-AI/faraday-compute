"""No cloud credentials. Real timeouts are measured by the separate operator-run exercise."""

import base64
import io
import math
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from types import SimpleNamespace

import pytest

with pytest.MonkeyPatch.context() as paths:
    paths.syspath_prepend(str(Path(__file__).resolve().parents[1]))
    from deploy.aws.cloud import controller, live
    from deploy.qualification import continuation as ck
    from deploy.qualification import outage, replica, replica_pool


def make_pool(limit, *, clock=time.monotonic):
    policy = live.Requirements("a", "b", 1, 96, 90, 3, 500, synthetic=True)
    rows = [
        live.Measurement(p, "gpu", "a", "b", 1, 96, 94, 1, 80, 1, k, 5, True)
        for k, p in enumerate(("aws", "modal", "shadeform"), 1)
    ]
    return live.ConcurrentPool(policy, rows, wall=lambda: 6, limit=limit, clock=clock)


def request(pool, key, send, ttl=4):
    return pool.dispatch(
        key,
        [1],
        send,
        deadline=pool.clock() + ttl,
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
    monkeypatch.setattr(controller.time, "sleep", lambda _: None)
    summary = dict(modal_app="ap-123")
    assert replica_pool.stop_app(tmp_path, {}, summary)
    assert summary["modal_closed"] and calls == ["list", "stop", "list", "list"]


def test_stop_cannot_target_another_app(monkeypatch, tmp_path):
    import json

    queries = []

    def check(command, **kw):
        queries.append(command[2])
        return SimpleNamespace(
            stdout=json.dumps(
                [dict(app_id="ap-ABC", description="another", tasks=1, state="deployed")]
            )
        )

    monkeypatch.setattr(controller.subprocess, "run", check)
    with pytest.raises(RuntimeError, match="identity changed"):
        controller.release_modal(tmp_path, {}, "ap-ABC", "faraday-qualification")
    assert queries == ["list"]


@pytest.mark.parametrize("cause", ["ledger", "cancel", "error", "ok"])
def test_external_training_always_confirms_release(monkeypatch, tmp_path, cause):
    events = []

    class Client:
        returncode = None if cause in ("ledger", "cancel") else int(cause == "error")

        def __enter__(self):
            return self

        def __exit__(self, *args):
            pass

        def poll(self):
            return self.returncode

        def terminate(self):
            events.append("terminate")

        def wait(self, timeout):
            self.returncode = -15

    def cancelled():
        if cause == "ledger":
            raise OSError("ledger unavailable")
        return cause == "cancel"

    def release(folder, env, app, expected):
        events.append((app, expected))

    (tmp_path / "app-id").write_text("ap-ABC")
    monkeypatch.setattr(controller, "release_modal", release)
    monkeypatch.setattr(controller.subprocess, "Popen", lambda *a, **kw: Client())
    dispatch = SimpleNamespace(cancelled=cancelled)

    def check():
        controller.supervise_modal(dispatch, tmp_path, {}, "python", time.monotonic())

    if cause == "ok":
        check()
    else:
        with pytest.raises(
            {"ledger": OSError, "cancel": controller.Cancelled, "error": controller.WorkerFailed}[
                cause
            ]
        ):
            check()
    expected = ["terminate"] if cause in ("ledger", "cancel") else []
    assert events == expected + [("ap-ABC", "faraday-qualification")]


def test_receipt_needs_release_and_failed_closed_after_last_gpu():
    sample = dict(
        at=10,
        closed=True,
        sha="9" * 64,
        order=["modal", "shadeform", "aws"],
        steps=[4, 8, 12],
        clients=4,
        retry_ms=[801, 2133],
        batches=200,
        correct=3100,
        unsafe=90,
        denied=4,
    )
    report = live.loss_receipt(sample, 20)
    assert report["removal_order"] == sample["order"] and "launch_enabled" not in report
    for change in [
        dict(steps=[4, 8, 8]),
        dict(closed=False),
        dict(denied=0),
        dict(denied=True),
        dict(retry_ms=[1, 10001]),
        dict(order=["aws"] * 3),
        dict(sha="fake"),
        dict(correct=30000),
        dict(unsafe=101),
        dict(at=21),
        dict(clients=1),
    ]:
        assert live.loss_receipt(dict(sample, **change), 20) is None


def test_retired_allocation_rejects_inflight_success_and_never_receives_new_requests():
    removed = threading.Event()

    def reply():
        removed.set()
        return "late success"

    with pytest.raises(live.AllocationRemoved, match="Discarded"):
        live.checked_exchange(removed.is_set, reply)
    with pytest.raises(live.AllocationRemoved, match="no longer"):
        live.checked_exchange(removed.is_set, lambda: pytest.fail("New traffic to deleted GPU"))
    pool = make_pool(2)

    def send(provider, key, indices, timeout):
        if provider == "aws":
            return live.checked_exchange(removed.is_set, reply)
        return key

    row, result, attempts = request(pool, "original", send)
    assert row.provider == "modal" and result == "original"
    assert attempts == ["aws", "modal"] and pool.failures == {"aws": "AllocationRemoved"}


def test_interrupted_attempt_is_fenced(monkeypatch):
    from deploy.qualification import interrupted

    for scenario in ("timeout", "late", "unconfirmed"):
        active = threading.Event()
        lost = threading.Event()

        def train(provider, query, active=active, lost=lost, scenario=scenario):
            active.set()
            assert lost.wait(2)
            if scenario == "timeout":
                raise TimeoutError
            return {"uncommitted": "stale"}

        def remove(provider, active=active, lost=lost, scenario=scenario):
            assert active.is_set()
            lost.set()
            return scenario != "unconfirmed"

        monkeypatch.setattr(
            interrupted,
            "time",
            SimpleNamespace(monotonic=time.monotonic, sleep=lambda _, a=active: a.wait(2)),
        )
        request_body = dict(step=32, parent={"sha256": "a" * 64})
        if scenario == "unconfirmed":
            with pytest.raises(RuntimeError, match="Do not replay"):
                interrupted.interrupt(train, remove, "aws", request_body)
        else:
            result = interrupted.interrupt(train, remove, "aws", request_body)
            assert "uncommitted" not in result
            assert result["outcome"] == (
                "TimeoutError" if scenario == "timeout" else "DiscardedAfterRevocation"
            )


def test_training_prices_and_recipe_are_pinned():
    from deploy.qualification import interrupted

    prices = {"aws": 0.11, "modal": 0.058, "shadeform": 0.095}
    assert interrupted.routes(prices) == ["modal", "shadeform", "aws"]
    with pytest.raises(ValueError):
        interrupted.routes(dict(prices, modal=float("nan")))
    ck.validate(dict(drill=ck.EPOCH, step=32, parent={}))
    for bad in (
        dict(drill=ck.EPOCH, step=4, parent={}),
        dict(drill=ck.RECIPE, step=32, parent={}),
        dict(drill=ck.EPOCH, step=32, parent=None),
        dict(drill=ck.EPOCH, step=96, parent={}),
    ):
        with pytest.raises(ValueError):
            ck.validate(bad)


def test_idle_reaping_retries_management_outage_without_delaying_peers():
    from deploy.aws.cloud import leases

    p = make_pool(4)
    online = threading.Event()
    blocked = threading.Event()

    def aws():
        if not online.is_set():
            blocked.set()
            raise TimeoutError
        return True

    guards = dict(aws=aws, modal=lambda: True, shadeform=lambda: True)
    with leases.Leases(p, guards, idle_s=0.05, maximum_s=4, retry_s=0.02, drain_s=2) as h:
        assert blocked.wait(2)
        with p.ready:
            assert p.ready.wait_for(lambda: h.released == {"modal", "shadeform"}, timeout=2)
        assert not p.rank()
        online.set()
    assert h.released == set(p.rows)
    assert set(p.failures.values()) == {"Idle"}


def test_idle_excludes_inflight_and_restarts_on_completion():
    from deploy.aws.cloud import leases

    p = make_pool(1)
    guards = {n: lambda: True for n in p.rows}

    def send(provider, key, *args):
        with p.ready:
            assert p.ready.wait_for(lambda: len(h.released) == 2, timeout=2)
        assert provider == "aws" and provider not in h.released
        return key

    with leases.Leases(p, guards, idle_s=0.1, maximum_s=4, drain_s=2) as h:
        assert request(p, "one", send)[1] == "one"
        with p.ready:
            assert p.ready.wait_for(lambda: len(h.released) == 3, timeout=2)
    assert p.failures == dict.fromkeys(p.rows, "Idle")


def test_hard_expiry_fences_a_late_valid_reply():
    from deploy.aws.cloud import leases

    p = make_pool(1)
    guards = {n: lambda: True for n in p.rows}

    def locked(provider, key, *args):
        with p.ready:
            assert p.ready.wait_for(lambda: len(h.released) == 3, timeout=2)
        return key

    with leases.Leases(p, guards, idle_s=0.1, maximum_s=0.25, drain_s=2) as h:
        with pytest.raises(live.NoCapacity):
            request(p, "one", locked)
    assert p.failures["aws"] == "Expired"


def test_release_failure_is_never_success():
    from deploy.aws.cloud import leases

    p = make_pool(1)
    with pytest.raises(leases.ReleasePending):
        with leases.Leases(
            p, {n: lambda: 1 for n in p.rows}, idle_s=1, maximum_s=5, retry_s=0.01, drain_s=0.1
        ) as h:
            pass
    assert not h.released and not p.rank()
    for thread in h.workers:
        thread.join(1)
        assert not thread.is_alive()


def test_verify_weights_even_when_worker_rechecksums_wrong_payload():
    fixture = outage.identity()[0]
    a, b = 8 * 2560 * 4, 8 * 1024 * 4
    raw = b"a" * a + b"m" * (2 * a) + b"b" * b + b"n" * (2 * b)
    state = dict(
        recipe=ck.RECIPE,
        step=4,
        adapter=replica.ADAPTER,
        training=fixture,
        sha256=ck.digest(raw),
        payload=base64.b64encode(raw).decode(),
    )
    part = dict(
        provider="aws",
        gpu=outage.traffic.DEVICES["aws"],
        fixture=replica.FIXTURE,
        adapter=replica.ADAPTER,
        restored=replica.ADAPTER,
        before="0" * 64,
        after=ck.digest(b"a" * a + b"b" * b),
        losses=[1.0] * 4,
        checkpoint=state,
    )
    outage.verify_step(part, None, "aws", 0, fixture)
    corrupted = b"z" + raw[1:]
    state.update(sha256=ck.digest(corrupted), payload=base64.b64encode(corrupted).decode())
    with pytest.raises(ValueError, match="Checkpoint weights"):
        outage.verify_step(part, None, "aws", 0, fixture)


def test_shadeform_disconnected_cleanup_and_lost_ack(monkeypatch):
    clock = [0]
    monkeypatch.setattr(controller.time, "monotonic", lambda: clock[0])
    monkeypatch.setattr(controller.time, "sleep", lambda n: clock.__setitem__(0, clock[0] + n))
    actions = []
    item = dict(id="expected", name="ours", status="active")

    def find():
        if clock[0] < 15:
            raise TimeoutError
        if clock[0] >= 30:
            return []
        return [item]

    def delete():
        actions.append("stop")
        item["status"] = "deleting"
        raise TimeoutError

    controller.release_shade(find, delete, "expected", "ours")
    assert actions == ["stop"] and clock[0] == 30
    with pytest.raises(RuntimeError, match="identity"):
        controller.release_shade(lambda: [dict(item, id="other")], delete, "expected", "ours")
    with pytest.raises(RuntimeError, match="unconfirmed"):
        controller.release_shade(lambda: [item], delete, "expected", "ours")
    assert actions == ["stop"]


@pytest.mark.parametrize("during_send", [True, False])
@pytest.mark.parametrize("start", [55.0, math.nextafter(55.0, 0.0)])
def test_expiry_without_monitor_scheduling(during_send, start):
    from deploy.aws.cloud import leases

    # Adding 10 to the float just below 55 rounds up to 65. Subtracting
    # that start again used to give the transport more than 10 seconds.
    now = [start]
    p = make_pool(1, clock=lambda: now[0])
    sent = []

    def send(name, key, _, timeout):
        sent.append(name)
        assert 0 < timeout <= 10
        if start == 55.0:
            assert timeout == 10
        now[0] += 10
        return key

    with leases.Leases(p, {n: lambda: True for n in p.rows}, idle_s=5, maximum_s=10) as h:
        if not during_send:
            now[0] += 5
        with pytest.raises(live.NoCapacity):
            request(p, "a", send, ttl=30)
    assert h.released == set(p.rows)
    assert p.failures == dict.fromkeys(p.rows, "Expired" if during_send else "Idle")
    assert sent == (["aws"] if during_send else [])


def test_detect_per_client_stalls_even_after_one_reply():
    from deploy.qualification.blackout import client_gaps

    rows = [(0, 0, t, "modal", 1) for t in range(1, 9)]
    rows.append((1, 0, 1, "modal", 1))
    with pytest.raises(RuntimeError, match="stalled"):
        client_gaps(rows, 2, 0, 9, 4)
    rows.extend((1, 0, t, "modal", 1) for t in (4, 8))
    assert client_gaps(rows, 2, 0, 9, 4) == [1000, 4000]
