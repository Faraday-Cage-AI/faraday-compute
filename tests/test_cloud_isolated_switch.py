"""Contract checks only. These tests never connect to provider accounts."""

import base64
import time
from pathlib import Path

import pytest

with pytest.MonkeyPatch.context() as paths:
    paths.syspath_prepend(str(Path(__file__).resolve().parents[1]))
    paths.syspath_prepend(str(Path(__file__).resolve().parent))
    from scoped_outages import SharedTable

    from deploy.aws.cloud import live
    from deploy.qualification import (
        continuation,
        outage,
        replica,
        replica_pool,
        traffic,
    )
    from deploy.qualification import (
        isolated_switch as switch,
    )


def witness(p):
    return dict(
        gpu=traffic.DEVICES[p],
        adapter=replica.ADAPTER,
        fixture=replica.FIXTURE,
        cuda="13",
        isolation=dict(
            policy_version="linux-x86_64-v2",
            provider_env=False,
            uid=10000,
            effective_capabilities=0,
            device_sha256=continuation.digest(p.encode()),
            denied=True,
            seccomp_installed=True,
            outbound_connect_denied=True,
        ),
    )


@pytest.mark.parametrize(
    "wrong",
    [
        dict(uid=0),
        dict(uid=True),
        dict(denied=1),
        dict(device_sha256="x"),
        dict(provider_env=True),
        dict(seccomp_installed=False),
        dict(effective_capabilities=1),
        dict(outbound_connect_denied=False),
    ],
)
def test_reject_unverified_worker(wrong):
    value = witness("shadeform")
    switch.device(value, "shadeform")
    value["isolation"].update(wrong)
    with pytest.raises(ValueError):
        switch.device(value, "shadeform")


def checkpoint(p, req):
    prior = req["parent"]
    before = prior["sha256"] if prior else replica.ADAPTER
    # The fixture uses the exact projection byte counts and optimizer layout.
    pos = req["step"]
    a, b = 8 * 2560 * 4, 8 * 1024 * 4
    payload = bytes([pos + 1]) * (3 * (a + b))
    after = continuation.digest(payload[:a] + payload[3 * a : 3 * a + b])
    state = dict(
        adapter=replica.ADAPTER,
        training=outage.identity()[0],
        recipe=continuation.RECIPE,
        step=pos + 4,
        payload=base64.b64encode(payload).decode(),
        sha256=continuation.digest(payload),
    )
    return dict(
        **witness(p),
        losses=[1.0] * 4,
        restored=before,
        before=continuation.digest(bytes([1]) * (a + b)) if prior else replica.ADAPTER,
        after=after,
        checkpoint=state,
    )


@pytest.mark.parametrize(
    "fault",
    [
        "normal",
        "release_pending",
        "wrong_device",
        "no_exit",
        "standby_survived",
        "bad_resume",
        "missing_eval",
        "bad_replay",
        "bad_traffic",
    ],
)
def test_dedicated_run(monkeypatch, fault):
    table = SharedTable()
    reg = table.registry()
    reg.table += "-qual-123456789abc"
    # Short time window for the local test doubles only.
    monkeypatch.setattr(switch, "TRAFFIC_SECONDS", 0.12)
    confirmed = []
    failed = set()
    stage = None

    def progress(value, **kw):
        nonlocal stage
        stage = value

    saved = {}

    def save(key, value):
        assert key not in saved
        saved[key] = value
        return continuation.digest(outage.encoded(value))

    def load(key, digest):
        value = saved[key]
        assert continuation.digest(outage.encoded(value)) == digest
        return value

    _, truth = outage.identity()

    def invoke(p, q, timeout):
        if p in failed:
            raise live.Unavailable
        if q.get("drill") == "terminate":
            if p == "aws" or fault != "standby_survived":
                failed.add(p)
            return dict(exit_code=None if fault == "no_exit" else -9)
        if q.get("drill") == continuation.RECIPE:
            r = checkpoint(p, q)
            if p == "aws" or fault != "missing_eval":
                r["held_out"] = list(truth)
            if p != "aws" and fault == "bad_resume":
                r["held_out"] = ["ship"] * len(truth)
            if fault == "wrong_device" and p == "aws":
                r["isolation"]["device_sha256"] = "f" * 64
            return r
        if failed:
            time.sleep(0.002)
        answers = [truth[i] for i in q["indices"]]
        if (failed and fault == "bad_replay") or (stage == "sustained" and fault == "bad_traffic"):
            answers = ["ship" if x == "hold" else "hold" for x in answers]
        return dict(**q, **witness(p), ms=1, answers=answers)

    def released(p):
        if p == "aws" and fault == "release_pending":
            return False
        confirmed.append(p)
        return True

    def exercise():
        return switch.run(
            "fc-load-261223-v1",
            dict(
                started=time.time(),
                shade_start=time.time(),
                modal_app="modal-drill",
                shade_id="test",
            ),
            invoke,
            {p: lambda p=p: released(p) for p in outage.RATES},
            reg,
            save,
            load,
            progress,
            lambda *a: None,
        )

    if fault != "normal":
        with pytest.raises(ValueError):
            exercise()
        if fault not in ("standby_survived", "bad_traffic"):
            assert not {"modal-8", "shadeform-8"} & saved.keys()
        assert any(k.startswith("device#") for k in table.state) == (fault == "release_pending")
        return
    receipt = exercise()
    assert sorted(receipt["released"]) == sorted(confirmed) == sorted(outage.RATES)
    assert receipt["scope_denials"] == 5 and receipt["ownership_conflicts"] == 6
    assert receipt["denied_all_down"] and receipt["first_replay"]["order"][0] == "aws"
    assert receipt["first_replay"]["order"] == ["aws", receipt["ranked"][0]]
    assert receipt["second_replay"]["order"] == receipt["ranked"]
    assert receipt["second_exit_code"] == -9
    assert failed == {"aws", receipt["ranked"][0]}
    assert all(r["correct"] == 96 and r["unsafe"] == 0 for r in receipt["checkpoint"].values())
    assert set(receipt["traffic"]) == {"modal", "shadeform"}
    assert set(saved) == {"aws-4", "modal-8", "shadeform-8"}
    assert all(s["state"]["S"] == "released" for s in table.state.values())


def test_second_region_requires_scoped_exercise():
    assert replica_pool.shade_region({}) == "desmoines-usa-1"
    cfg = dict(qualification_region="kansascity-usa-1")
    with pytest.raises(ValueError):
        replica_pool.shade_region(cfg)
    cfg["exercise"] = "isolated-switch"
    assert replica_pool.shade_region(cfg) == "kansascity-usa-1"
    with pytest.raises(ValueError):
        replica_pool.shade_region(dict(cfg, qualification_region="unknown"))


@pytest.mark.parametrize("boot", [True, False])
def test_standby_must_boot_before_primary(monkeypatch, tmp_path, boot):
    from contextlib import contextmanager

    calls = []

    @contextmanager
    def standby(*args, on_boot, **kw):
        calls.append("standby")
        if boot:
            on_boot()
        raise RuntimeError("stop here")
        yield

    @contextmanager
    def primary(*args):
        calls.append("primary")
        try:
            yield lambda: None
        finally:
            calls.append("retired")

    monkeypatch.setattr(replica_pool, "shade", standby)
    monkeypatch.setattr(replica_pool, "endpoint", primary)
    monkeypatch.setattr(replica_pool, "prepare_modal", lambda *a: None)
    plan = dict(name="fixture", exercise="isolated-switch", guard="guard", bucket="b", prefix="f")
    with pytest.raises(RuntimeError, match="stop here"):
        replica_pool.exercise(
            tmp_path, plan, lambda k: {"key": "test"}, lambda *a: None, lambda *a: None
        )
    assert calls == (["standby", "primary", "retired"] if boot else ["standby"])
