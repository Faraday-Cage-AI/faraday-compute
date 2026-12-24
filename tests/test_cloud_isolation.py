"""Dedicated pool tests use synthetic grants, clocks and transports only."""

import hashlib
import threading
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from pathlib import Path
from unittest.mock import Mock

import pytest

with pytest.MonkeyPatch.context() as paths:
    paths.syspath_prepend(str(Path(__file__).resolve().parents[1]))
    paths.syspath_prepend(str(Path(__file__).resolve().parent))
    from scoped_outages import SharedTable

    from deploy.aws.cloud import leases, live, ownership
    from deploy.qualification import blackout


RED = live.Scope("red", "orders", "pilot", "a" * 64)
BLUE = replace(RED, workspace="blue")
PROVIDERS = ("aws", "modal", "shadeform")


def registry_backend():
    client = Mock()
    client.meta.region_name = "us-east-1"
    return ownership.Registry(
        client, "arn:aws:dynamodb:us-east-1:000000000000:table/faraday-gpu-owners"
    )


def pool_for(scope=RED, *, wall=lambda: 1000, mode=live.ConcurrentPool):
    grants = tuple(
        live.Allocation(
            scope,
            provider,
            f"{scope.workspace}-{provider}",
            "b" * 64,
            1050,
            device_sha256=hashlib.sha256((scope.workspace + provider).encode()).hexdigest(),
            capacity_type="on_demand",
        )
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
    return mode(policy, rows, wall=wall, registry=registry_backend())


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


@pytest.mark.parametrize("capacity", ["spot", "reserved", "", None, True])
def test_only_verified_on_demand_grants(capacity):
    pool = pool_for()
    aws, modal, shade = pool.policy.allocations
    with pytest.raises(ValueError):
        replace(aws, capacity_type=capacity)
    with pytest.raises(ValueError):
        replace(aws, device_sha256="missing")
    with pytest.raises(ValueError):
        replace(
            pool.policy, allocations=(aws, replace(modal, device_sha256=aws.device_sha256), shade)
        )
    with pytest.raises(live.NoCapacity):
        live.ConcurrentPool(pool.policy, list(pool.rows.values()), wall=lambda: 1000)


def test_shared_authority_is_required_before_transport_and_never_queried_per_request():
    pool = pool_for()
    db = pool.claim.registry.db
    (transaction,) = db.transact_write_items.call_args_list
    operations = transaction.kwargs["TransactItems"]
    assert len(operations) == 6
    assert all(op["Put"]["ConditionExpression"] == "attribute_not_exists(pk)" for op in operations)
    keys = [op["Put"]["Item"]["pk"]["S"] for op in operations]
    assert len(set(keys)) == 6
    assert "red-" not in str(operations) and "orders" not in str(operations)
    assert dispatch(pool, reply)[1] == "red"
    pool.recalibrate(replace(pool.rows["modal"], measured_at=990, hourly_usd=0.2))
    assert dispatch(pool, reply)[2] == ["modal"]
    assert db.transact_write_items.call_count == 1
    db.get_item.assert_not_called()

    for error in [TimeoutError(), PermissionError()]:
        registry = registry_backend()
        registry.db.transact_write_items.side_effect = error
        registry.db.get_item.side_effect = error
        with pytest.raises(live.NoCapacity):
            live.WarmPool(pool.policy, list(pool.rows.values()), registry=registry)


def test_ambiguous_claim_needs_every_strongly_consistent_binding():
    pool = pool_for()
    reg = registry_backend()
    rows = {}

    def lost(**request):
        for change in request["TransactItems"]:
            item = change["Put"]["Item"]
            rows[item["pk"]["S"]] = item
        raise TimeoutError

    def get(**request):
        assert request["ConsistentRead"] is True
        return {"Item": rows.get(request["Key"]["pk"]["S"])}

    reg.db.transact_write_items.side_effect = lost
    reg.db.get_item.side_effect = get
    second = live.WarmPool(pool.policy, list(pool.rows.values()), registry=reg, wall=lambda: 1000)
    assert dispatch(second, reply)[1] == "red"
    reg.db.transact_write_items.side_effect = TimeoutError()
    # The same tenant and rental are insufficient after another controller won.
    with pytest.raises(live.NoCapacity):
        live.WarmPool(pool.policy, list(pool.rows.values()), registry=reg)

    def partial(**request):
        try:
            lost(**request)
        finally:
            rows.popitem()

    reg.db.transact_write_items.side_effect = partial
    with pytest.raises(live.NoCapacity):
        live.WarmPool(pool.policy, list(pool.rows.values()), registry=reg)


def test_only_confirmed_release_can_unlock_a_device():
    pool = pool_for()
    db = pool.claim.registry.db
    grant = pool.rows["aws"].allocation
    with pytest.raises(ownership.OwnershipError):
        pool.claim.confirm_release(replace(grant, scope=BLUE))
    assert pool.release_provider("aws", lambda g: 1) is False
    assert pool.release_provider("aws", lambda g: False) is False
    assert db.transact_write_items.call_count == 1
    assert dispatch(pool, reply)[2] == ["modal"]
    db.transact_write_items.side_effect = TimeoutError()
    db.get_item.return_value = {"Item": {"state": {"S": "released"}}}
    with pytest.raises(ownership.OwnershipError):
        pool.release_provider("aws", lambda g: True)
    mark, remove = db.transact_write_items.call_args.kwargs["TransactItems"]
    assert mark["Update"]["Key"] == ownership.key(ownership.rental_key(grant))
    assert remove["Delete"]["Key"] == ownership.key(ownership.device_key(grant))
    for op in (mark["Update"], remove["Delete"]):
        assert "#claim = :claim" in op["ConditionExpression"]
        assert op["ExpressionAttributeValues"][":claim"] == {"S": pool.claim.token}
    db.get_item.return_value["Item"].update(
        claim={"S": pool.claim.token}, binding={"S": ownership.digest(ownership.asdict(grant))}
    )
    assert pool.release_provider("aws", lambda g: g == grant)


def test_reject_an_unshared_or_wrong_region_store():
    db = registry_backend().db
    for arn in [
        "other",
        "arn:aws:dynamodb:us-west-1:000000000000:table/faraday-gpu-owners",
        "arn:aws:dynamodb:us-east-1:000000000000:table/workspace-red",
    ]:
        with pytest.raises(ValueError):
            ownership.Registry(db, arn)
    db.meta.region_name = "us-west-1"
    with pytest.raises(ValueError):
        ownership.Registry(db, registry_backend().table)


def test_two_tenants_contend_for_one_device_and_cannot_evict_a_new_owner():
    table = SharedTable()
    red = pool_for().rows["aws"]
    blue = pool_for(BLUE).rows["modal"]
    alias = replace(
        blue, allocation=replace(blue.allocation, device_sha256=red.allocation.device_sha256)
    )
    barrier = threading.Barrier(2)

    def contend(row):
        registry = table.registry()
        policy = replace(pool_for().policy, allocations=(row.allocation,))
        barrier.wait(timeout=5)
        try:
            return live.ConcurrentPool(policy, [row], registry=registry, wall=lambda: 1000)
        except live.NoCapacity:
            return None

    with ThreadPoolExecutor(2) as workers:
        winners = [p for p in workers.map(contend, [red, alias]) if p]
    assert len(winners) == 1
    win = winners[0]
    (old,) = win.claim.grants
    next_gpu = alias.allocation if old == red.allocation else red.allocation
    remote = table.registry()
    assert win.release_provider(old.provider, lambda g: False) is False
    peer = replace(next_gpu, provider="shadeform", resource_id="spare", device_sha256="c" * 64)
    with pytest.raises(ownership.OwnershipError):
        remote.acquire([peer, next_gpu])
    assert len(table.state) == 2
    assert remote.read(ownership.rental_key(peer)) is None
    with pytest.raises(ownership.OwnershipError):
        remote.acquire([replace(old, scope=next_gpu.scope, device_sha256="f" * 64)])
    assert win.release_provider(old.provider, lambda g: g == old)
    new = remote.acquire([next_gpu])
    win.claim.confirm_release(old)
    assert remote.read(ownership.device_key(old))["claim"] == {"S": new.token}
    with pytest.raises(ownership.OwnershipError):
        remote.finish(next_gpu, win.claim.token)
    new.confirm_release(next_gpu)
    assert remote.read(ownership.device_key(old)) is None
    with pytest.raises(ownership.OwnershipError):
        remote.acquire([old])


def test_scoped_drill_cannot_take_over_another_workspace():
    pool = pool_for()

    def unexpected(*args):
        pytest.fail("Unexpected network, release or control call")

    for scope in (None, BLUE, replace(RED, checkpoint_sha256="d" * 64)):
        with pytest.raises(live.NoCapacity, match="workspace"):
            blackout.run(
                pool,
                unexpected,
                unexpected,
                dict.fromkeys(PROVIDERS, unexpected),
                unexpected,
                unexpected,
                seconds=1,
                clients=4,
                attempt_s=0.1,
                ttl=1,
                drain_s=1,
                scope=scope,
            )
    assert not pool.failures and pool.expires_at == float("inf")
    assert dispatch(pool, reply)[1] == RED.workspace


def test_stale_calibration_retires_only_the_unusable_gpu_without_traffic():
    pool = pool_for()
    pool.policy = replace(pool.policy, max_age_s=99)
    for provider in ("modal", "shadeform"):
        pool.recalibrate(replace(pool.rows[provider], measured_at=999))
    released = []

    def release(grant):
        released.append(grant)
        return True

    with leases.Leases(
        pool, dict.fromkeys(PROVIDERS, release), idle_s=10, maximum_s=30, drain_s=4
    ) as guard:
        with pool.ready:
            assert pool.ready.wait_for(lambda: "aws" in guard.released, 3)
        assert released == [pool.rows["aws"].allocation]
        assert pool.failures == {"aws": "Calibration"}
        assert dispatch(pool, reply)[2] == ["modal"]
    assert len(released) == 3


@pytest.mark.parametrize("mode", [live.WarmPool, live.ConcurrentPool])
@pytest.mark.parametrize("outcome", ["healthy", "mismatch", "timeout", "withdrawn"])
def test_soft_handoff_drains_the_wire_without_retiring_a_healthy_gpu(mode, outcome):
    pool = pool_for(mode=mode)
    release = threading.Event()
    calls = []

    def send(grant, key, indices, timeout):
        assert grant.scope == RED and indices == (1,)
        calls.append((grant.provider, key))
        if grant.provider == "aws" and key == "slow":
            assert timeout > 0.6
            assert release.wait(3)
            if outcome == "timeout":
                raise TimeoutError
            return reply(grant, "unrelated" if outcome == "mismatch" else key)
        return reply(grant, key)

    try:
        row, value, attempted = pool.dispatch(
            "slow", [1], send, deadline=pool.clock() + 0.9, scope=RED, verify=lambda *args: True
        )
        assert attempted == ["aws", "modal"] and row.provider == "modal" and value == RED.workspace
        assert pool.draining == {"aws": "slow"} and not pool.failures
        with pytest.raises(live.NoCapacity, match="Duplicate"):
            dispatch(pool, send, key="slow")
        assert dispatch(pool, send, key="second")[2] == ["modal"]
        assert calls == [("aws", "slow"), ("modal", "slow"), ("modal", "second")]
        if outcome == "withdrawn":
            pool._withdraw("aws", "Removed")
    finally:
        release.set()
    with pool.ready:
        assert pool.ready.wait_for(lambda: not pool.draining, 2)
    reasons = {"mismatch": "Integrity", "timeout": "TimeoutError", "withdrawn": "Removed"}
    assert pool.failures == ({"aws": reasons[outcome]} if outcome in reasons else {})
    assert dispatch(pool, send, key="third")[2] == (["aws"] if outcome == "healthy" else ["modal"])


@pytest.mark.parametrize("mode", [live.WarmPool, live.ConcurrentPool])
def test_two_stalls_can_only_dispatch_once_each(mode):
    pool = pool_for(mode=mode)
    release, replay = threading.Event(), threading.Event()
    calls = []

    def send(grant, key, indices, timeout):
        calls.append(grant.provider)
        if grant.provider == "aws":
            assert release.wait(3)
            replay.set()
        elif grant.provider == "modal":
            release.set()
            assert replay.wait(2)
            with pool.ready:
                assert pool.ready.wait_for(lambda: not pool.draining, 2)
            raise TimeoutError
        return reply(grant, key)

    try:
        _, result, attempted = pool.dispatch(
            "r", [1], send, deadline=pool.clock() + 1.5, scope=RED, verify=lambda *args: True
        )
    finally:
        release.set()
    assert calls == attempted == list(PROVIDERS) and result == RED.workspace
    assert pool.failures == {"modal": "TimeoutError"}


@pytest.mark.parametrize("mode", [live.WarmPool, live.ConcurrentPool])
def test_tight_budget_uses_one_wire_without_early_handoff(mode):
    pool = pool_for(mode=mode)
    pool.clock = lambda: 1
    current = threading.get_ident()

    def send(grant, key, indices, timeout):
        assert timeout == pytest.approx(0.15)
        assert threading.get_ident() == current
        return reply(grant, key)

    assert pool.dispatch("r", [1], send, deadline=1.15, scope=RED, verify=lambda *args: True)[
        2
    ] == ["aws"]
