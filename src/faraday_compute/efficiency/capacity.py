"""Price bounded, observed CPU replays. No live capacity, GPU or billing claims."""

from hashlib import sha256
from pathlib import Path
from typing import Literal

from pydantic import Field, model_validator

from ..learning_models import Digest, Name
from ..models import StrictModel
from .ledger import Count, Evidence, Positive, Score, Value


class Slice(Score):
    archive: Digest
    failures: Count
    p95_ms: Value

    @model_validator(mode="after")
    def counts_with_failures(self):
        if self.correct + self.unsafe + self.failures > self.requests:
            raise ValueError("Failure counted as an answer")
        return self


class Pressure(StrictModel):
    """Limits per queue and the CPU demand offered by a concurrent fit job."""

    training_vcpu: Value
    max_pending: int = Field(strict=True, ge=1, le=1024)
    max_in_flight: int = Field(strict=True, ge=1, le=1024)
    peak_pending: Count
    rejected: Count
    withdrawn: Count = 0

    @model_validator(mode="after")
    def consistent(self):
        if self.peak_pending > self.max_pending or (
            self.rejected and self.peak_pending != self.max_pending
        ):
            raise ValueError("Check queue occupancy and pre-dispatch rejections")
        return self


class Window(StrictModel):
    receipt: Digest
    traffic: Name
    schedule: Digest
    implementation: Literal["before", "direct"]
    vcpu: Positive
    target_rps: Positive
    wait_ms: Count
    calls: Count
    seconds: Positive
    ready_s: Positive
    cpu_s: Positive
    peak_mib: Positive
    throttled: Count
    p50_ms: Value
    p95_ms: Value
    p99_ms: Value
    sent_bytes: Count
    received_bytes: Count
    correct_input: Count
    correct_output: Count
    pressure: Pressure | None = None
    models: dict[Name, Slice] = Field(min_length=1, max_length=16)

    @model_validator(mode="after")
    def consistent(self):
        requests = sum(s.requests for s in self.models.values())
        correct = sum(s.correct for s in self.models.values())
        dispatched = requests
        if self.pressure:
            if self.pressure.training_vcpu > self.vcpu or (
                self.pressure.rejected + self.pressure.withdrawn
            ) > sum(s.failures for s in self.models.values()):
                raise ValueError("Check concurrent load and failed requests")
            # Rejected rows never occupy a slot. A cancelled or expired row
            # can occupy one until it is withdrawn from the waiting queue.
            admitted = requests - self.pressure.rejected
            dispatched = admitted - self.pressure.withdrawn
            if self.pressure.peak_pending > admitted or self.pressure.peak_pending == 0:
                raise ValueError("Impossible peak pending count")
        if (
            self.vcpu not in (0.25, 0.5, 1, 2, 4)
            or self.peak_mib > self.vcpu * 2048
            or self.cpu_s > self.vcpu * (self.seconds + 1)
            or self.seconds + 0.001 < requests / self.target_rps
            or self.wait_ms > 1000
            or not self.calls <= dispatched <= 32 * self.calls
            or self.sent_bytes < self.calls
            or self.received_bytes < self.calls
            or not self.p50_ms <= self.p95_ms <= self.p99_ms <= self.seconds * 1000
            or any(m.p95_ms > self.seconds * 1000 for m in self.models.values())
            or not correct <= self.correct_input <= 4096 * correct
            or not correct <= self.correct_output <= 512 * correct
        ):
            raise ValueError("Inconsistent serving window")
        return self


class Report(StrictModel):
    tenant: Name
    replay: Digest
    kind: Literal["local-linux-arm64-structured-v1"]
    windows: list[Window] = Field(min_length=1, max_length=64)

    @model_validator(mode="after")
    def matched(self):
        seen = set()
        schedules = {}
        for w in self.windows:
            key = (w.traffic, w.target_rps)
            spec = (w.schedule, {k: (v.archive, v.requests) for k, v in w.models.items()})
            if w.receipt in seen or schedules.setdefault(key, spec) != spec:
                raise ValueError("Duplicate receipt or inconsistent comparison")
            seen.add(w.receipt)
        return self


def installed(path: Path | None, digest: str, evidence: Evidence | None) -> Report | None:
    if not path or not evidence:
        return None
    with path.open("rb") as f:
        raw = f.read(512 * 1024 + 1)
    if len(raw) > 512 * 1024 or sha256(raw).hexdigest() != digest:
        raise ValueError("Capacity report changed")
    report = Report.model_validate_json(raw)
    if report.tenant != evidence.tenant:
        return None
    allowed = {(s.model, s.archive) for s in (*evidence.candidates, *evidence.functions)}
    if report.replay != evidence.receipts or any(
        (k, v.archive) not in allowed for w in report.windows for k, v in w.models.items()
    ):
        raise ValueError("Unknown replay or checkpoint")
    return report


class Scenario(StrictModel):
    reference_input: Positive = 0.10
    reference_output: Positive = 0.50
    reserve_hour: Value = 0.25
    p95_ms: Positive = 50
    # Share of the paid hour carrying the measured arrival pattern, including its quiet periods.
    duty: float = Field(default=1, strict=True, allow_inf_nan=False, ge=0.001, le=1)


def price(w: Window, s: Scenario):
    correct = sum(m.correct for m in w.models.values())
    requests = sum(m.requests for m in w.models.values())
    # Plan for two fully paid replicas, with one able to handle the observed rate.
    # N. Virginia Arm Fargate, 2 GB per vCPU. One public ALB, up to ten rules,
    # four IPv4 addresses and an allowance for metrics and storage.
    compute = 2 * w.vcpu * 3600 * (0.0000089944 + 2 * 0.0000009889)
    fixed = compute + 0.0225 + 4 * 0.005 + 0.01 + s.reserve_hour
    repeats = 3600 * s.duty / w.seconds

    def transfer(repeats: float) -> float:
        # Estimate transfer from approximate HTTP sizes plus a 20% allowance.
        # Assume 10 calls per TLS connection, up to 24 open even in quiet periods.
        lcu = max(
            24 / 3000,
            w.calls * repeats / 3600 / 10 / 25,
            1.2 * (w.sent_bytes + w.received_bytes) * repeats / 1e9,
        )
        return 0.008 * lcu + 0.09 * 1.2 * w.received_bytes * repeats / 1e9

    network = transfer(repeats)
    cost = fixed + network
    # Short, uncached list prices on minified inputs and unwrapped outputs.
    # Never charge for an error or a wrong answer.
    reference = (w.correct_input * s.reference_input + w.correct_output * s.reference_output) / 1e6
    revenue = 0.5 * reference * repeats
    limit = 0.30 * revenue
    # Re-price whole minutes using the same connection floor and fixed costs.
    # This measures utilization only. A fast or profitable error still fails.
    margin_minutes = None
    for minutes in range(1, 61):
        copies = 3600 * (minutes / 60) / w.seconds
        if fixed + transfer(copies) <= 0.30 * (0.5 * reference * copies):
            margin_minutes = minutes
            break
    worst = max(w.p95_ms, *(m.p95_ms for m in w.models.values()))
    return {
        **w.model_dump(exclude_none=True),
        "failures": sum(m.failures for m in w.models.values()),
        "unsafe": sum(m.unsafe for m in w.models.values()),
        "requests": requests,
        "correct": correct,
        "effective_rps": requests * repeats / 3600,
        "compute_hour": compute,
        "network_hour": network,
        "cost_hour": cost,
        "revenue_hour": revenue,
        "margin": 1 - cost / revenue if revenue else None,
        "margin_minutes": margin_minutes,
        "max_reserve_hour": limit - (cost - s.reserve_hour),
        "cost_per_1000_correct": cost * 1000 / (correct * repeats) if correct else None,
        "cost_per_million_tokens": cost * 1e6 / ((w.correct_input + w.correct_output) * repeats)
        if correct
        else None,
        "worst_p95_ms": worst,
        "passes": cost <= limit and correct == requests and worst <= s.p95_ms,
    }


def estimate(report: Report | None, scenario: Scenario):
    if report is None:
        return {"available": False}
    return {
        "available": True,
        "scope": report.kind,
        "pricing": "us-east-1-arm-projection",
        "scenario": scenario.model_dump(),
        "windows": [price(w, scenario) for w in report.windows],
    }
