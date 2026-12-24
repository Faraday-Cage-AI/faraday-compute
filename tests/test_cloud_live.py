"""Control-plane tests only. Never launch a GPU or impersonate a provider receipt."""

import dataclasses
import hashlib
import sys
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

with pytest.MonkeyPatch.context() as paths:
    paths.syspath_prepend(str(Path(__file__).resolve().parents[1]))
    from deploy.aws.cloud import ledger, live, ownership
    from deploy.qualification import gpu, replica, replica_pool, traffic
    from deploy.qualification.replica_pool import transport_call


SCOPE = live.Scope("workspace", "orders", "pilot", "a" * 64)
GRANTS = {
    p: live.Allocation(
        SCOPE,
        p,
        "resource-" + p,
        "b" * 64,
        2000,
        device_sha256=hashlib.sha256(p.encode()).hexdigest(),
        capacity_type="on_demand",
    )
    for p in ("aws", "modal", "shadeform")
}


def approved(send):
    def exchange(grant, key, indices, timeout):
        return live.DedicatedReply(grant, key, send(grant.provider, key, indices, timeout))

    return exchange


def sample(provider="aws", **updates):
    row = live.DedicatedMeasurement(
        provider,
        "gpu",
        "checkpoint",
        "fixture",
        16,
        96,
        93,
        2,
        60,
        1,
        1,
        900,
        True,
        allocation=GRANTS[provider],
    )
    return dataclasses.replace(row, **updates)


def registry_backend():
    client = Mock()
    client.meta.region_name = "us-east-1"
    return ownership.Registry(
        client, "arn:aws:dynamodb:us-east-1:000000000000:table/faraday-gpu-owners"
    )


def router(*rows, public_fixture=False):
    policy = live.Requirements(
        "checkpoint",
        "fixture",
        16,
        96,
        90,
        3,
        100,
        synthetic=public_fixture,
        allocations=() if public_fixture else tuple(GRANTS.values()),
    )
    return live.WarmPool(
        policy, rows, wall=lambda: 1000, clock=lambda: 1, registry=registry_backend()
    )


def test_economics():
    expensive = sample(hourly_usd=0.5, seconds=4)
    faster = sample("modal", hourly_usd=1.2, seconds=1)
    slower = sample("shadeform", hourly_usd=1, seconds=1, other_usd=0.002)
    assert router(expensive, slower, faster).rank() == [faster, expensive, slower]
    assert router(sample(correct=92), sample("modal", correct=93)).rank()[0].provider == "modal"
    with pytest.raises(ValueError):
        router(expensive, expensive)
    with pytest.raises(ValueError):
        router(dataclasses.replace(expensive, provider="unknown"))


@pytest.mark.parametrize(
    "delta",
    [
        dict(correct=89),
        dict(correct=True),
        dict(unsafe=4),
        dict(unsafe=2, correct=96),
        dict(seconds=0),
        dict(failures=1),
        dict(fixture="different"),
        dict(model="different"),
        dict(p95_ms=101),
        dict(isolated=False),
        dict(batch_size=8),
        dict(measured_at=-3000),
        dict(measured_at=1001),
        dict(hourly_usd=float("inf")),
        dict(seconds=float("nan")),
        dict(hourly_usd=0),
        dict(other_usd=-1),
        dict(samples=90),
    ],
)
def test_unqualified(delta):
    assert router(sample(**delta)).rank() == []


def test_eligibility_never_changes_the_privacy_policy():
    scoped = sample("shadeform", isolated=False)
    external = live.Measurement(**{k: v for k, v in vars(scoped).items() if k != "allocation"})
    assert router(external, public_fixture=True).rank() == [external]
    assert not router(scoped).rank()
    with pytest.raises(ValueError):
        router(dataclasses.replace(external, isolated=True))
    with pytest.raises(ValueError):
        router(scoped, public_fixture=True)


def test_quarantine_and_idempotent_replay():
    r = router(sample(), sample("modal"), sample("shadeform"))
    calls = []

    def send(provider, key, indices, timeout):
        assert timeout == {"aws": 2 / 3, "modal": 1, "shadeform": 2}[provider]
        assert indices == tuple(range(16))
        calls.append((provider, key))
        if provider == "aws":
            raise live.Unavailable
        if provider == "modal":
            raise TimeoutError
        return key

    for key in ("a", "b"):
        which, _, attempts = r.dispatch(
            key,
            range(16),
            approved(send),
            scope=SCOPE,
            deadline=3,
            verify=lambda _, reply, k, indices: reply == k,
        )
        assert which.provider == "shadeform"
        assert len(attempts) == (3 if key == "a" else 1)
    assert calls == [("aws", "a"), ("modal", "a"), ("shadeform", "a"), ("shadeform", "b")]
    assert len(r.failures) == 2


def test_reject_late_malformed_and_exhausted():
    r = router(sample(), sample("modal"))

    def call():
        return r.dispatch(
            "a",
            range(16),
            approved(lambda *a: None),
            scope=SCOPE,
            deadline=2,
            verify=lambda *a: False,
        )

    with r.lock, pytest.raises(live.NoCapacity):
        call()
    with pytest.raises(live.BadReply):
        call()
    assert len(r.failures) == 1
    r.clock = iter((1, 2)).__next__
    with pytest.raises(live.NoCapacity):
        call()
    r.clock = lambda: 1
    with pytest.raises(live.NoCapacity):
        call()
    assert r.rank() == []


def test_batch_contract():
    assert replica.batch(dict(id="0" * 32, indices=[0, 95])) == [0, 95]
    for query in (
        dict(drill="terminate"),
        dict(id="x", indices=[0]),
        dict(id="0" * 32, indices=[True]),
        dict(id="0" * 32, indices=[96]),
        dict(id="0" * 32, indices=[1], prompt="x"),
    ):
        with pytest.raises(ValueError):
            replica.batch(query)


def test_stopped_process_has_no_replacement():
    import subprocess

    worker = object.__new__(replica.Replica)
    with subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"]) as process:
        worker.process = process
        assert worker.request({"drill": "terminate"}) == {"exit_code": -9}
        assert worker.request({"id": "0" * 32, "indices": [0]}) == dict(
            unavailable=True, exit_code=-9
        )


def test_evidence_replay(monkeypatch):
    # A logical clock exercises accounting and verification, never a benchmark result.
    now = [0.0]
    monkeypatch.setattr(
        traffic, "time", SimpleNamespace(monotonic=lambda: now[0], time=lambda: 1000)
    )
    truth = gpu.split("balance")[2]
    dropped = set()

    def send(provider, key, indices, deadline):
        now[0] += 0.2
        if provider in dropped:
            raise live.Unavailable
        return dict(
            id=key,
            indices=list(indices),
            adapter=replica.ADAPTER,
            fixture=replica.FIXTURE,
            answers=[truth[i]["answer"] for i in indices],
            ms=50,
            cuda="test",
            gpu=traffic.DEVICES[provider],
        )

    def terminate(provider):
        dropped.add(provider)
        return {"exit_code": -9}

    monkeypatch.setattr(live.WarmPool, "__init__", clocked(live.WarmPool.__init__, now))
    evidence = traffic.run(
        send,
        terminate,
        dict(aws=2.03, modal=1.12, shadeform=0.98),
        lambda *a, **kw: None,
        period_s=30,
    )
    assert evidence["ranking"] == ["shadeform", "modal", "aws"]
    assert len(traffic.verify(evidence)) == 3
    before = evidence["faults"][0]["gap_s"]
    evidence["faults"][0]["gap_s"] = 90
    with pytest.raises(ValueError, match="Unconfirmed outage"):
        traffic.verify(evidence)
    evidence["faults"][0]["gap_s"] = before
    evidence["requests"][2]["id"] = evidence["requests"][1]["id"]
    with pytest.raises(ValueError, match="Duplicate"):
        traffic.verify(evidence)


def clocked(original, clock):
    def init(self, policy, rows):
        original(self, policy, rows, clock=lambda: clock[0], wall=lambda: 1000)

    return init


def test_reviewed_metering_preserves_receipt_and_rejects_repricing():
    original = dict(
        job_id="abc", state="completed", hold_cents=330, attempts=[dict(state="completed")]
    )
    rec = dict(
        original_sha256=ledger.receipt_hash(original),
        evidence_sha256="f" * 64,
        metered_cents=21,
        buffer_cents=19,
    )
    jobs = dict(abc=original)
    amended = ledger.reconcile(jobs, dict(abc=rec))
    assert ledger.committed(jobs) == 330
    assert ledger.committed(amended) == 40
    assert ledger.reconcile(amended, dict(abc=rec)) == amended
    with pytest.raises(ledger.Conflict):
        ledger.reconcile(amended, dict(abc=dict(rec, buffer_cents=0)))
    for change in (
        dict(metered_cents=True),
        dict(metered_cents=0),
        dict(buffer_cents=-1),
        dict(evidence_sha256=""),
        dict(original_sha256="0" * 64),
        dict(metered_cents=330),
    ):
        with pytest.raises(ValueError):
            ledger.reconcile(jobs, dict(abc=dict(rec, **change)))
    for state in ("queued", "unconfirmed", "failed", "running", "stopped"):
        job = dict(original, state=state)
        with pytest.raises(ValueError):
            ledger.reconcile(
                dict(abc=job), dict(abc=dict(rec, original_sha256=ledger.receipt_hash(job)))
            )


def test_botocore_timeouts_and_late_bodies():
    from concurrent.futures import ThreadPoolExecutor
    from threading import Event

    from botocore.exceptions import ConnectTimeoutError, ReadTimeoutError

    def fail(error, timeout):
        raise error(endpoint_url="https://example.invalid")

    release = Event()
    with ThreadPoolExecutor(max_workers=2) as executor:
        for error in (ConnectTimeoutError, ReadTimeoutError):
            with pytest.raises(TimeoutError):
                transport_call(executor, fail, error, 1)
        try:
            with pytest.raises(TimeoutError):
                transport_call(executor, lambda x, t: release.wait(5), {}, 0.01)
            assert transport_call(executor, lambda x, t: "next", {}, 1) == "next"
        finally:
            release.set()


def test_drain_during_startup(monkeypatch):
    from botocore.exceptions import ClientError

    calls = []
    states = iter(("Creating", "SystemUpdating", "InService", "InService", "Deleting", None))

    def detail():
        state = next(states)
        calls.append(state)
        return {"EndpointStatus": state} if state else None

    def delete():
        assert calls[-1] == "InService"
        calls.append("request")
        if calls.count("request") == 1:
            raise ClientError({"Error": {"Code": "ValidationException"}}, "DeleteEndpoint")

    monkeypatch.setattr(replica_pool, "time", SimpleNamespace(sleep=lambda s: None, time=lambda: 5))
    summary = {}
    replica_pool.retire_endpoint(detail, delete, summary)
    assert calls.count("request") == 2
    assert summary == {"aws_deleted": True, "aws_end": 5}
    summary = {}
    replica_pool.retire_endpoint(lambda: {"EndpointStatus": "Creating"}, delete, summary)
    assert summary == {"aws_deleted": False}


def test_warm_report_cannot_be_previewed_or_extend_worker_lifetime(monkeypatch):
    with pytest.MonkeyPatch.context() as paths:
        paths.syspath_prepend(str(Path(__file__).resolve().parents[1]))
        from deploy.aws.cloud import routing, views

    def data(n):
        return dict(seconds=60, orders=n * 96, p50=77, p95=90, correct=93, unsafe=2, hourly=2)

    sample = dict(
        id="qwen3-4b-balance-b16",
        operation="warm_comparison",
        synthetic=True,
        at=100,
        evidence="5" * 64,
        adapter=replica.ADAPTER,
        fixture=replica.FIXTURE,
        gaps=[0.5, 0.6],
        results=dict(aws=data(10), modal=data(20), shadeform=data(15)),
    )
    monkeypatch.setattr(routing, "catalog", lambda: [sample])
    assert routing.study() == []
    assert routing.warm_comparison() is None
    assert live.comparison(sample, now=99) is None
    assert live.comparison(sample, now=100 + 7 * 86400 + 1) is None
    report = live.comparison(sample, now=100)
    assert report["lowest_measured"] == "modal"
    assert not report["launch_enabled"] and report["synthetic_only"]
    assert [r["provider"] for r in report["options"]] == ["modal", "shadeform", "aws"]
    assert "NVIDIA L4" in views.warm_table(report)
    assert views.warm_table(None) == ""
    for change in [dict(synthetic=False), dict(gaps=[1, 9]), dict(evidence="invalid")]:
        assert live.comparison(dict(sample, **change), now=100) is None
    for change in [dict(orders=97), dict(seconds=3), dict(p95=1200), dict(unsafe=6)]:
        bad = dict(sample, results=dict(sample["results"], aws=dict(data(10), **change)))
        assert live.comparison(bad, now=100) is None


def test_training_image_needs_explicit_cuda_13_host():
    spec = dict(
        ModelName="worker",
        InitialInstanceCount=1,
        InstanceType="ml.g5.4xlarge",
        InferenceAmiVersion="al2023-ami-sagemaker-inference-gpu-4-1",
    )
    replica_pool.check_runtime([spec], "worker")
    for variants in (
        [],
        [spec, spec],
        [dict(spec, InferenceAmiVersion=None)],
        [dict(spec, ModelName="other")],
        [dict(spec, InitialInstanceCount=2)],
        [dict(spec, InstanceType="ml.g5.12xlarge")],
    ):
        with pytest.raises(ValueError):
            replica_pool.check_runtime(variants, "worker")


def test_modal_launcher_matches_serialized_runtime(monkeypatch, tmp_path):
    calls = []

    def record(cmd, **kwargs):
        calls.append((cmd, kwargs["env"]))
        return SimpleNamespace(stdout=b"Workspace: datta (test)")

    monkeypatch.setattr(replica_pool.subprocess, "run", record)
    exe, _ = replica_pool.prepare_modal(tmp_path, dict(token_id="sample", token_secret="sample"))
    assert calls[1][0][2:5] == ["--managed-python", "--python", "3.12"]
    assert calls[2][0][:2] == [exe, "-c"] and "(3, 12)" in calls[2][0][2]
    assert all("MODAL_TOKEN_SECRET" not in env for _, env in calls[:-1])
    assert "MODAL_TOKEN_SECRET" in calls[-1][1]


def test_timeout_reserves_room_for_failover_then_spends_only_time_left():
    pool = router(sample(), sample("modal"), sample("shadeform"))
    pool.clock = iter((1, 3.5, 5, 8.9, 8.95)).__next__
    limits = []

    def send(provider, key, indices, timeout):
        limits.append(timeout)
        if provider != "shadeform":
            raise TimeoutError
        return key

    pool.dispatch(
        "x",
        range(16),
        approved(send),
        scope=SCOPE,
        deadline=9,
        verify=lambda *args: True,
        attempt_s=2.5,
    )
    assert limits == [2.5, 2.5, 4]
    with pytest.raises(ValueError):
        pool.dispatch(
            "x", range(16), approved(send), scope=SCOPE, deadline=9, verify=None, attempt_s=0
        )


def test_shared_input_keeps_a_real_suffix_even_for_equal_prompts():
    assert replica.prefix_tokens([[10, 2, 3], [10, 2, 4]]) == [10, 2]
    assert replica.prefix_tokens([[10, 2], [10, 2, 3]]) == [10]
    assert replica.prefix_tokens([[10, 2], [10, 2]]) == [10]
    assert replica.prefix_tokens([[2], [3]]) == []


def test_reuse_requires_independent_hardware_and_runtime_evidence():
    profile = ("1", "NVIDIA A10G", "2.14.1+cu130", "5.26.0")
    assert replica.reuse_allowed(*profile)
    for i, unverified in enumerate([None, "NVIDIA L4", "2.14.1+cu128", "5.27.0"]):
        changed = list(profile)
        changed[i] = unverified
        assert not replica.reuse_allowed(*changed)


def test_kernel_selection_is_scoped_to_the_calibrated_batch_size():
    reference = Mock(side_effect=lambda block: (block, 20))
    candidate = Mock(side_effect=lambda block: (block, 15))
    rows = list(range(48))
    chosen = replica.choose_kernel(reference, candidate, rows)
    assert chosen(rows[:16]) == (rows[:16], 15)
    assert chosen(rows[:1]) == (rows[:1], 20)
    assert chosen(rows[:32]) == (rows[:32], 20)
    assert replica.choose_kernel(reference, candidate, rows[:47]) is reference
    assert replica.choose_kernel(reference, reference, rows) is reference


@pytest.mark.parametrize("time_ms", [0, -1, float("nan"), float("inf"), 19, 30])
def test_skip_slow_or_invalid_inference_kernels(time_ms):
    def reference(block):
        return block, 20

    def candidate(block):
        return block, time_ms

    assert replica.choose_kernel(reference, candidate, list(range(48))) is reference


def test_kernel_selection_rejects_a_changed_answer_or_latency_regression():
    def reference(block):
        return block, 20

    def changed(block):
        return (block if 46 not in block else list(reversed(block))), 4

    def slow_tail(block):
        return block, 21 if 46 in block else 5

    for candidate in (changed, slow_tail):
        assert replica.choose_kernel(reference, candidate, list(range(48))) is reference
