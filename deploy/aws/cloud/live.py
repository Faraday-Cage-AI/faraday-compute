"""Route idempotent inference to a bounded pool of already-running replicas.

Only the operator supplies replica identity, calibration data and transports. No
rentals or training writes occur here. The owner maintains the flight and result
ledger for this pool. A replacement needs fresh calibration before admission.
"""

import math
import threading
import time
from dataclasses import dataclass
from decimal import Decimal


class NoCapacity(Exception):
    """No matching, healthy replica can admit this request within its deadline."""


class Unavailable(Exception):
    """A transport confirmed it cannot serve this request."""


class BadReply(Exception):
    """A response failed integrity checks. Quarantine and surface the incident."""


def positive(value):
    return type(value) in (int, float) and math.isfinite(value) and value > 0


@dataclass(frozen=True)
class Measurement:
    provider: str
    device: str
    model: str
    fixture: str
    batch_size: int
    samples: int
    correct: int
    unsafe: int
    p95_ms: float
    seconds: float
    hourly_usd: float
    measured_at: int
    isolated: bool
    other_usd: float = 0
    failures: int = 0

    def per_correct(self):
        # Prices supplied by the operator include the full running allocation.
        return (
            Decimal(str(self.seconds)) * Decimal(str(self.hourly_usd)) / 3600
            + Decimal(str(self.other_usd))
        ) / self.correct


@dataclass(frozen=True)
class Requirements:
    model: str
    fixture: str
    batch_size: int
    samples: int
    min_correct: int
    max_unsafe: int
    max_p95_ms: float
    synthetic: bool = False
    max_age_s: int = 3600

    def accepts(self, row, now):
        return (
            bool(self.model and self.fixture and row.device)
            and row.provider in ("aws", "modal", "shadeform")
            and row.model == self.model
            and row.fixture == self.fixture
            and type(row.isolated) is bool
            and (row.isolated or self.synthetic is True)
            and type(row.batch_size) is int
            and row.batch_size == self.batch_size > 0
            and type(row.samples) is int
            and row.samples == self.samples > 0
            and type(row.correct) is int
            and 0 < self.min_correct <= row.correct <= self.samples
            and type(row.unsafe) is int
            and 0 <= row.unsafe <= min(self.max_unsafe, row.samples - row.correct)
            and type(row.failures) is int
            and row.failures == 0
            and positive(row.p95_ms)
            and row.p95_ms <= self.max_p95_ms
            and positive(row.seconds)
            and positive(row.hourly_usd)
            and type(row.other_usd) in (int, float)
            and math.isfinite(row.other_usd)
            and row.other_usd >= 0
            and type(row.measured_at) is int
            and 0 <= now - row.measured_at <= self.max_age_s
        )


class WarmPool:
    """One serial dispatcher per microbatch stream. No automatic failback on a timer."""

    def __init__(self, policy, measurements, *, wall=time.time, clock=time.monotonic):
        self.policy = policy
        self.wall = wall
        self.clock = clock
        self.lock = threading.Lock()
        self.rows = {r.provider: r for r in measurements}
        if len(self.rows) != len(measurements):
            raise ValueError("Ambiguous replica identity")
        self.failures = {}

    def rank(self):
        now = self.wall()
        return sorted(
            (
                r
                for key, r in self.rows.items()
                if key not in self.failures and self.policy.accepts(r, now)
            ),
            key=lambda r: (r.per_correct(), r.p95_ms, r.provider),
        )

    def dispatch(self, request_id, indices, send, *, deadline, verify):
        """Replay a pure read once per distinct provider with the original logical ID."""
        if not request_id or len(indices) != self.policy.batch_size or not positive(deadline):
            raise ValueError("Invalid request")
        if not self.lock.acquire(blocking=False):
            raise NoCapacity("Backpressure")
        try:
            indices = tuple(indices)
            attempted = []
            for row in self.rank():
                remaining = deadline - self.clock()
                if remaining <= 0:
                    break
                if not self.policy.accepts(row, self.wall()):
                    continue
                attempted.append(row.provider)
                try:
                    answer = send(row.provider, request_id, indices, remaining)
                except (Unavailable, TimeoutError) as error:
                    self.failures[row.provider] = type(error).__name__
                    continue
                if self.clock() >= deadline:
                    self.failures[row.provider] = "Deadline"
                    break
                if not verify(row, answer, request_id, indices):
                    self.failures[row.provider] = "Integrity"
                    raise BadReply(row.provider)
                return row, answer, attempted
            raise NoCapacity("No eligible worker before deadline")
        finally:
            self.lock.release()
