"""Qualification checks use synthetic receipts. No CUDA, billing or network in tests."""

import hashlib
from decimal import Decimal
from pathlib import Path

import pytest

with pytest.MonkeyPatch.context() as paths:
    paths.syspath_prepend(str(Path(__file__).resolve().parents[1]))
    from deploy.aws.cloud import routing
    from deploy.qualification import gpu_isolation as gpu

GROUP = "d" * 32
NONCES = ("a" * 32, "b" * 32)


def pair():
    return [
        dict(
            group=GROUP,
            marker=hashlib.sha256(bytes.fromhex(n)).hexdigest(),
            start=100 + i,
            end=160 + i,
            checks=61,
            device="L4",
            gpu=n * 2,
            cleared=True,
            credential_env=False,
            network="dns_unavailable",
        )
        for i, n in enumerate(NONCES)
    ]


def test_positive_requires_concurrency_and_both_challenges():
    assert gpu.verify_pair(GROUP, NONCES, pair())["overlap_s"] == 59
    with pytest.raises(ValueError):
        gpu.verify_pair(GROUP, NONCES, pair()[::-1])
    with pytest.raises(ValueError):
        gpu.verify_pair(GROUP, [NONCES[0]] * 2, pair()[:1] * 2)


@pytest.mark.parametrize(
    "change",
    [
        {"start": 160},
        {"end": float("nan")},
        {"credential_env": True},
        {"network": "reachable"},
        {"cleared": False},
        {"checks": 1},
        {"marker": "x"},
        {"gpu": NONCES[0] * 2},
        {"group": "z" * 32},
    ],
)
def test_reject_incomplete_device_evidence(change):
    rows = pair()
    rows[1].update(change)
    with pytest.raises(ValueError):
        gpu.verify_pair(GROUP, NONCES, rows)


def test_canary_does_not_clobber_an_existing_marker(tmp_path, monkeypatch):
    monkeypatch.setattr(gpu, "Path", lambda _: tmp_path)
    marker = tmp_path / ("fc-probe-" + GROUP)
    marker.write_text("original")
    with pytest.raises(FileExistsError):
        gpu.probe(GROUP, NONCES[0], 1)
    assert marker.read_text() == "original"
    marker.unlink()

    def fail(*args):
        assert marker.read_bytes() == hashlib.sha256(bytes.fromhex(NONCES[0])).digest()
        raise RuntimeError("unavailable")

    monkeypatch.setattr(gpu, "exercise", fail)
    with pytest.raises(RuntimeError, match="unavailable"):
        gpu.probe(GROUP, NONCES[0], 1)
    assert not marker.exists()


def test_offline_commitment_plan_charges_unused_hours_and_upfront_cost():
    args = dict(
        on_demand_usd_h=2, paid_hours=25, term_hours=100, upfront_usd=30, committed_usd_h=0.9
    )
    summary = routing.reservation_plan(**args)
    assert summary["break_even_fraction"] == Decimal("0.6")
    assert summary["break_even_hours"] == 60
    assert summary["on_demand_usd"] == 50
    assert summary["commitment_usd"] == 120
    assert summary["savings_usd"] == -70
    assert routing.reservation_plan(**dict(args, paid_hours=100))["savings_usd"] == 80
    for change in [
        dict(paid_hours=101),
        dict(term_hours=0),
        dict(on_demand_usd_h=False),
        dict(upfront_usd=-1),
        dict(paid_hours=float("nan")),
    ]:
        with pytest.raises(ValueError):
            routing.reservation_plan(**dict(args, **change))
