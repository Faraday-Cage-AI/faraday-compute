"""Dedicated pool tests use synthetic grants, clocks and transports only."""

import threading
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from pathlib import Path

import pytest

with pytest.MonkeyPatch.context() as paths:
    paths.syspath_prepend(str(Path(__file__).resolve().parents[1]))
    from deploy.aws.cloud import leases, live


RED = live.Scope("red", "orders", "pilot", "a" * 64)
BLUE = replace(RED, workspace="blue")
PROVIDERS = ("aws", "modal", "shadeform")


def pool_for(scope=RED, *, wall=lambda: 1000, mode=live.ConcurrentPool):
    grants = tuple(
        live.Allocation(scope, provider, f"{scope.workspace}-{provider}", "b" * 64, 1050)
        for provider in PROVIDERS
    )
    rows = [
        live.DedicatedMeasurement(
            g.provider,
            "gpu",
            "model",
            "orders",
            1,
            100,
            98,
            0,
            50,
            1,
            rate,
            900,
            True,
            allocation=g,
        )
        for rate, g in enumerate(grants, 1)
    ]
    policy = live.Requirements("model", "orders", 1, 100, 98, 0, 100, allocations=grants)
    return mode(policy, rows, wall=wall)


def dispatch(pool, send, scope=RED, key="same-id", verify=lambda *args: True):
    return pool.dispatch(
        key,
        [1],
        send,
        deadline=pool.clock() + 5,
        scope=scope,
        verify=verify,
    )


def reply(grant, key, *_):
    return live.DedicatedReply(grant, key, grant.scope.workspace)


@pytest.mark.parametrize("mode", [live.WarmPool, live.ConcurrentPool])
def test_scope_is_checked_before_admission_and_on_restore(mode):
    pool = pool_for(mode=mode)
    for bad in (
        None,
        BLUE,
        replace(RED, project="new"),
        replace(RED, budget="new"),
        replace(RED, checkpoint_sha256="c" * 64),
    ):
        with pytest.raises(live.NoCapacity):
            dispatch(pool, lambda *_: pytest.fail("transport reached"), bad)
    a = pool.rows["aws"]
    b = pool_for(BLUE).rows["modal"]
    for changed in (
        b,
        replace(a, allocation=replace(a.allocation, resource_id="other")),
        replace(a, allocation=replace(a.allocation, evidence_sha256="d" * 64)),
    ):
        with pytest.raises(ValueError):
            mode(pool.policy, [changed])
    with pytest.raises(ValueError):
        replace(pool.policy, allocations=(a.allocation, b.allocation))
    with pytest.raises(ValueError):
        replace(pool.policy, synthetic=True)
    with pytest.raises(ValueError):
        replace(pool.policy, allocations=(a.allocation, a.allocation))
    assert not pool.failures
    assert dispatch(pool, reply)[1] == "red"


@pytest.mark.parametrize("mode", [live.WarmPool, live.ConcurrentPool])
@pytest.mark.parametrize("error", ["peer", "request", "unbound"])
def test_wrong_peer_or_replayed_reply_never_reaches_consumer_or_fallback(mode, error):
    pool = pool_for(mode=mode)
    calls = []

    def send(grant, key, *_):
        calls.append(grant.provider)
        if error == "unbound":
            return "red"
        if error == "peer":
            grant = pool_for(BLUE).rows["aws"].allocation
        return reply(grant, "another" if error == "request" else key)

    with pytest.raises(live.BadReply):
        dispatch(pool, send, verify=lambda *_: pytest.fail("untrusted content reached verifier"))
    assert calls == ["aws"]
    assert pool.failures == {"aws": "Integrity"}


def test_tenants_can_reuse_request_ids_during_outage_and_price_changes():
    red, blue = pool_for(), pool_for(BLUE)
    rendezvous = threading.Barrier(2, timeout=4)

    def run(pool, scope):
        observed = []

        def send(grant, key, *_):
            assert grant.scope == scope
            if grant.provider == "aws":
                rendezvous.wait()
                if scope == RED:
                    raise live.Unavailable()
            return reply(grant, key)

        for i in range(64):
            if i == 1 and scope == RED:
                row = pool.rows["shadeform"]
                assert pool.recalibrate(replace(row, measured_at=950, hourly_usd=0.1)) == [
                    "shadeform",
                    "modal",
                ]
            row, answer, _ = dispatch(pool, send, scope, str(i))
            assert answer == scope.workspace
            observed.append(row.provider)
            if scope == BLUE:
                send = reply
        return observed

    with ThreadPoolExecutor(2) as workers:
        a = workers.submit(run, red, RED)
        b = workers.submit(run, blue, BLUE)
        assert a.result() == ["modal"] + ["shadeform"] * 63
        assert b.result() == ["aws"] * 64
    assert not blue.failures


@pytest.mark.parametrize(
    "delta",
    [dict(correct=97), dict(unsafe=1), dict(p95_ms=101), dict(failures=1), dict(isolated=False)],
)
def test_recalibration_fences_active_replies_and_cannot_revive_or_switch_rentals(delta):
    pool = pool_for()
    prior = pool.rows["aws"]
    for bad in (
        prior,
        replace(prior, measured_at=1001),
        replace(prior, measured_at=950, device="other"),
        replace(pool_for(BLUE).rows["aws"], measured_at=950),
    ):
        with pytest.raises(ValueError):
            pool.recalibrate(bad)

    def send(grant, key, *_):
        if grant.provider == "aws":
            assert pool.recalibrate(replace(prior, measured_at=950, **delta)) == [
                "modal",
                "shadeform",
            ]
        return reply(grant, key)

    assert dispatch(pool, send)[2] == ["aws", "modal"]
    with pytest.raises(ValueError):
        pool.recalibrate(replace(prior, measured_at=990))
    assert pool.failures == {"aws": "Calibration"}


@pytest.mark.parametrize("mode", [live.WarmPool, live.ConcurrentPool])
def test_grant_expires_during_request(mode):
    now = [1049]
    pool = pool_for(mode=mode, wall=lambda: now[0])

    def send(grant, key, indices, remaining):
        assert remaining == 1
        now[0] = 1050
        return reply(grant, key)

    with pytest.raises(live.NoCapacity):
        dispatch(pool, send)
    assert not pool.rank()


def test_expired_grants_released_even_without_new_requests():
    pool = pool_for(wall=lambda: 1051)
    released = []

    def release(grant):
        released.append(grant)
        return True

    with leases.Leases(
        pool, dict.fromkeys(PROVIDERS, release), idle_s=10, maximum_s=30, drain_s=4
    ) as guard:
        with pool.ready:
            assert pool.ready.wait_for(lambda: len(guard.released) == 3, 3)
    assert set(released) == set(pool.policy.allocations)
    assert len(released) == 3


@pytest.mark.parametrize("mode", [live.WarmPool, live.ConcurrentPool])
@pytest.mark.parametrize("passes", [True, False])
def test_withdrawal_and_refresh_while_transport_is_busy(mode, passes):
    now = [1000]
    pool = pool_for(mode=mode, wall=lambda: now[0])
    pool.policy = replace(pool.policy, max_age_s=100)
    prior = pool.rows["aws"]
    started, resume = threading.Event(), threading.Event()

    def send(grant, key, *_):
        if grant.provider == "aws":
            started.set()
            assert resume.wait(5)
        return reply(grant, key)

    with ThreadPoolExecutor(2) as workers:
        dispatching = workers.submit(dispatch, pool, send)
        assert started.wait(3)
        try:
            pending = workers.submit(
                pool.recalibrate, replace(prior, measured_at=999, correct=98 if passes else 97)
            )
            assert ("aws" in pending.result(timeout=3)) is passes
            if passes:
                now[0] = 1002
        finally:
            resume.set()
        assert dispatching.result()[2] == (["aws"] if passes else ["aws", "modal"])
    if passes:
        assert not pool.failures and pool.rank() == [pool.rows["aws"]]
    else:
        assert pool.failures == {"aws": "Calibration"}
