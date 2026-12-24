"""Route idempotent inference to a bounded pool of already-running replicas.

Only the operator supplies replica identity, calibration data and transports. No
rentals or training writes occur here. The owner maintains the flight and result
ledger for this pool. A replacement needs fresh calibration before admission.
"""

import math
import re
import threading
import time
from concurrent.futures import ThreadPoolExecutor, wait
from contextvars import copy_context
from dataclasses import dataclass, field
from decimal import Decimal

from . import ownership


class NoCapacity(Exception):
    """No matching, healthy replica can admit this request within its deadline."""


class _HandedOff(Exception):
    """A read is still draining on one replica. Only the next peer may answer."""


class Unavailable(Exception):
    """A transport confirmed it cannot serve this request."""


class AllocationRemoved(Unavailable):
    """The provider confirmed the allocation gone. Even a successful late reply is stale."""


def checked_exchange(removed, send, *args):
    """Control-plane withdrawal takes precedence over a still-serving connection."""
    if removed():
        raise AllocationRemoved("Allocation is no longer active")
    result = send(*args)
    if removed():
        raise AllocationRemoved("Discarded a response from a removed GPU")
    return result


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
class Scope:
    """Construct only from the authenticated installation and approved run."""

    workspace: str
    project: str
    budget: str
    checkpoint_sha256: str

    def __post_init__(self):
        if not all(
            isinstance(v, str) and re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,127}", v)
            for v in (self.workspace, self.project, self.budget)
        ) or not re.fullmatch("[a-f0-9]{64}", self.checkpoint_sha256):
            raise ValueError("Invalid workspace binding")


@dataclass(frozen=True)
class Allocation:
    """An operator-verified, dedicated rental. Never parse this grant from a request."""

    scope: Scope
    provider: str
    resource_id: str
    evidence_sha256: str
    expires_at: int
    device_sha256: str = field(kw_only=True)
    capacity_type: str = field(kw_only=True)

    def __post_init__(self):
        if (
            type(self.scope) is not Scope
            or self.provider not in ("aws", "modal", "shadeform")
            or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._:/-]{0,511}", self.resource_id)
            or not re.fullmatch("[a-f0-9]{64}", self.evidence_sha256)
            or not re.fullmatch("[a-f0-9]{64}", self.device_sha256)
            or self.capacity_type != "on_demand"
            or type(self.expires_at) is not int
            or self.expires_at <= 0
        ):
            raise ValueError("Invalid allocation grant")


@dataclass(frozen=True, kw_only=True)
class DedicatedMeasurement(Measurement):
    # Separate type keeps historical synthetic calibration receipts byte compatible.
    allocation: Allocation


@dataclass(frozen=True)
class DedicatedReply:
    """The trusted transport attaches its actual peer identity, never an echoed model field."""

    allocation: Allocation
    request_id: str
    value: object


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
    allocations: tuple[Allocation, ...] = ()

    def __post_init__(self):
        grants = self.allocations
        if (
            type(self.synthetic) is not bool
            or type(grants) is not tuple
            or not all(type(g) is Allocation for g in grants)
            or (grants and self.synthetic)
            or len({g.provider for g in grants}) != len(grants)
            or len({g.device_sha256 for g in grants}) != len(grants)
            or len({g.scope for g in grants}) > 1
        ):
            raise ValueError("Use one workspace and one dedicated allocation per provider")

    def owns(self, row):
        if self.synthetic:
            return type(row) is Measurement
        return (
            type(row) is DedicatedMeasurement
            and type(row.allocation) is Allocation
            and row.allocation in self.allocations
            and row.allocation.provider == row.provider
        )

    def authorize(self, scope):
        if self.synthetic:
            allowed = scope is None
        else:
            allowed = (
                self.allocations and type(scope) is Scope and scope == self.allocations[0].scope
            )
        if not allowed:
            raise NoCapacity("No eligible workspace allocation")

    def accepts(self, row, now):
        return (
            self.owns(row)
            and (self.synthetic or now < row.allocation.expires_at)
            and bool(self.model and self.fixture and row.device)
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

    def __init__(
        self, policy, measurements, *, wall=time.time, clock=time.monotonic, registry=None
    ):
        self.policy = policy
        self.wall = wall
        self.clock = clock
        # Serialize a single stream without blocking withdrawal during network I/O.
        self.lock = threading.Lock()
        self.ready = threading.Condition()
        self.rows = {r.provider: r for r in measurements}
        if len(self.rows) != len(measurements):
            raise ValueError("Ambiguous replica identity")
        if any(not policy.owns(r) for r in self.rows.values()):
            raise ValueError("Unapproved pool membership")
        self.failures = {}
        self.draining = {}
        # Only dedicated, multi-peer reads with time for a backup use this
        # executor. At most one exchange can be in flight per allocation.
        self._reads = ThreadPoolExecutor(max_workers=max(1, len(self.rows)))
        self.claim = None
        if not policy.synthetic:
            if type(registry) is not ownership.Registry:
                raise NoCapacity("A shared GPU ownership registry is required")
            try:
                self.claim = registry.acquire(tuple(r.allocation for r in self.rows.values()))
            except ownership.OwnershipError:
                raise NoCapacity("GPU ownership unavailable") from None
            if type(self.claim) is not ownership.Claim or self.claim.grants != tuple(
                r.allocation for r in self.rows.values()
            ):
                raise NoCapacity("GPU ownership unconfirmed")

    def release_provider(self, provider, stop):
        """Fence new sends first. Never unlock on elapsed time or a stop acknowledgment."""
        with self.ready:
            row = self.rows[provider]
            self._withdraw(provider, "Released")
        if self.policy.synthetic:
            return stop() is True
        grant = row.allocation
        if not self.claim.includes(grant):
            raise ownership.OwnershipError("Unknown GPU owner")
        if stop(grant) is not True:
            return False
        self.claim.confirm_release(grant)
        return True

    def recalibrate(self, row):
        """Accept a newer operator measurement for the same rental. Never grant a new lease."""
        with self.ready:
            prior = self.rows.get(row.provider)
            if (
                not prior
                or row.provider in self.failures
                or not self.policy.owns(row)
                or (not self.policy.synthetic and not self.claim.includes(row.allocation))
                or (row.device, row.model, row.fixture, row.samples, row.batch_size)
                != (prior.device, prior.model, prior.fixture, prior.samples, prior.batch_size)
                or type(row.measured_at) is not int
                or not prior.measured_at < row.measured_at <= self.wall()
            ):
                raise ValueError("Stale or unrelated calibration")
            if not self.policy.accepts(row, self.wall()):
                self.failures[row.provider] = "Calibration"
            else:
                self.rows = {**self.rows, row.provider: row}
            self.ready.notify_all()
            return [r.provider for r in self.rank()]

    def _drained(self, row, deadline, future):
        # The backup owns the response. A late reply can only return a healthy
        # transport to the pool, never fulfill another read or reverse withdrawal.
        with self.ready:
            provider = row.provider
            try:
                future.result()
                if self.clock() >= deadline:
                    self._withdraw(provider, "Deadline")
            except BadReply:
                self._withdraw(provider, "Integrity")
            except (Unavailable, TimeoutError) as error:
                self._withdraw(provider, type(error).__name__)
            except Exception:
                self._withdraw(provider, "Unconfirmed")
            finally:
                del self.draining[provider]
                self.ready.notify_all()

    def _attempt(self, row, send, key, indices, remaining, count, attempt_s, deadline):
        limit = remaining if count <= 1 or attempt_s is None else min(remaining, attempt_s)
        if count <= 1 or self.policy.synthetic:
            return self._exchange(row, send, key, indices, limit)
        # Give two normal reads headroom. Never turn an earlier backup
        # dispatch into a shorter, destructive timeout on the first wire.
        floor = 2 * self.policy.max_p95_ms / 1000
        handoff = max(floor, remaining / count)
        if remaining < 2 * floor or handoff >= limit:
            return self._exchange(row, send, key, indices, limit)

        def read():
            # A release or a deadline can win while the executor schedules us.
            with self.ready:
                left = min(limit, deadline - self.clock())
                if (
                    left <= 0
                    or row.provider in self.failures
                    or not self.policy.accepts(self.rows[row.provider], self.wall())
                ):
                    raise Unavailable("Replica no longer eligible")
            return self._exchange(row, send, key, indices, left)

        future = self._reads.submit(copy_context().run, read)
        if wait([future], timeout=handoff).done:
            return future.result()
        with self.ready:
            self.draining[row.provider] = key
            future.add_done_callback(lambda f: self._drained(row, deadline, f))
        raise _HandedOff

    def _exchange(self, row, send, request_id, indices, remaining):
        if self.policy.synthetic:
            return send(row.provider, request_id, indices, remaining)
        if not self.claim.includes(row.allocation):
            raise BadReply(row.provider)
        remaining = min(remaining, row.allocation.expires_at - self.wall())
        if remaining <= 0:
            raise Unavailable("Allocation expired")
        result = send(row.allocation, request_id, indices, remaining)
        if (
            type(result) is not DedicatedReply
            or type(result.allocation) is not Allocation
            or type(result.request_id) is not str
            or result.allocation != row.allocation
            or result.request_id != request_id
        ):
            raise BadReply(row.provider)
        return result.value

    def _withdraw(self, provider, reason):
        with self.ready:
            self.failures.setdefault(provider, reason)
            self.ready.notify_all()

    def rank(self):
        with self.ready:
            now = self.wall()
            return sorted(
                (
                    r
                    for key, r in self.rows.items()
                    if key not in self.failures
                    and key not in self.draining
                    and self.policy.accepts(r, now)
                ),
                key=lambda r: (r.per_correct(), r.p95_ms, r.provider),
            )

    def dispatch(self, request_id, indices, send, *, deadline, verify, attempt_s=None, scope=None):
        """Replay a pure read once per distinct provider with the original logical ID."""
        self.policy.authorize(scope)
        if attempt_s is not None and not positive(attempt_s):
            raise ValueError("Invalid attempt limit")
        if (
            type(request_id) is not str
            or not request_id
            or len(indices) != self.policy.batch_size
            or not positive(deadline)
        ):
            raise ValueError("Invalid request")
        if not self.lock.acquire(blocking=False):
            raise NoCapacity("Backpressure")
        try:
            with self.ready:
                if request_id in self.draining.values():
                    raise NoCapacity("Duplicate request")
            indices = tuple(indices)
            attempted = []
            ranked = self.rank()
            for pos, row in enumerate(ranked):
                remaining = deadline - self.clock()
                if remaining <= 0:
                    break
                with self.ready:
                    row = self.rows[row.provider]
                    if row.provider in self.failures or not self.policy.accepts(row, self.wall()):
                        continue
                    attempted.append(row.provider)
                try:
                    answer = self._attempt(
                        row,
                        send,
                        request_id,
                        indices,
                        remaining,
                        len(ranked) - pos,
                        attempt_s,
                        deadline,
                    )
                except _HandedOff:
                    continue
                except BadReply:
                    self._withdraw(row.provider, "Integrity")
                    raise
                except (Unavailable, TimeoutError) as error:
                    self._withdraw(row.provider, type(error).__name__)
                    continue
                if self.clock() >= deadline:
                    self._withdraw(row.provider, "Deadline")
                    break
                if not verify(row, answer, request_id, indices):
                    self._withdraw(row.provider, "Integrity")
                    raise BadReply(row.provider)
                with self.ready:
                    if row.provider in self.failures:
                        continue
                    if not self.policy.accepts(self.rows[row.provider], self.wall()):
                        self._withdraw(row.provider, "Expired")
                        continue
                    if self.clock() >= deadline:
                        self._withdraw(row.provider, "Deadline")
                        break
                    return row, answer, attempted
            raise NoCapacity("No eligible worker before deadline")
        finally:
            self.lock.release()


def comparison(record, *, now=None):
    """Rank an operator-pinned, independently checked run for reporting only."""
    now = time.time() if now is None else now
    devices = {"aws": "NVIDIA A10G", "modal": "NVIDIA L4", "shadeform": "NVIDIA L40S"}
    if (
        record["id"] != "qwen3-4b-balance-b16"
        or record["operation"] != "warm_comparison"
        or record["synthetic"] is not True
        or not all(
            re.fullmatch("[a-f0-9]{64}", record[k]) for k in ("adapter", "fixture", "evidence")
        )
        or set(record["results"]) != devices.keys()
        or len(record["gaps"]) != 2
        or not all(positive(v) and v < 8 for v in record["gaps"])
    ):
        return None
    # This report has a seven-day display life. It cannot enroll a live worker.
    policy = Requirements(
        record["adapter"],
        record["fixture"],
        16,
        96,
        90,
        3,
        1000,
        synthetic=True,
        max_age_s=7 * 86400,
    )
    rows = []
    for name, item in record["results"].items():
        seconds = item["seconds"]
        orders = item["orders"]
        if (
            not positive(seconds)
            or seconds < 59.9
            or type(orders) is not int
            or orders <= 0
            or orders % policy.samples
            or not positive(item["p50"])
            or item["p50"] > item["p95"]
        ):
            return None
        duration = seconds * policy.samples / orders
        rows.append(
            Measurement(
                name,
                devices[name],
                policy.model,
                policy.fixture,
                16,
                96,
                item["correct"],
                item["unsafe"],
                item["p95"],
                duration,
                item["hourly"],
                record["at"],
                name != "shadeform",
                duration * 0.30 / 3600,
            )
        )
    ranked = WarmPool(policy, rows, wall=lambda: now).rank()
    if len(ranked) != len(devices):
        return None
    options = [
        dict(
            provider=r.provider,
            gpu=r.device,
            correct=r.correct,
            unsafe=r.unsafe,
            samples=r.samples,
            p50_ms=record["results"][r.provider]["p50"],
            p95_ms=r.p95_ms,
            orders=record["results"][r.provider]["orders"],
            usd_per_1000_correct=round(float(r.per_correct()) * 1000, 8),
        )
        for r in ranked
    ]
    report = dict(
        workload=record["id"],
        measured_at=record["at"],
        evidence_sha256=record["evidence"],
        batch_size=16,
        synthetic_only=True,
        launch_enabled=False,
        basis="Warm inference and controller. Excludes startup, standby, storage and transfer.",
        lowest_measured=options[0]["provider"],
        options=options,
        recovery_seconds=record["gaps"],
    )
    if "loss" in record:
        test = loss_receipt(record["loss"], now)
        if test:
            report["allocation_loss"] = test
    return report


def loss_receipt(data, now):
    """Expose only operator-pinned evidence from a closed, independently replayed drill."""
    try:
        if (
            data["closed"] is not True
            or type(data["at"]) is not int
            or not 0 <= now - data["at"] <= 7 * 86400
            or not re.fullmatch("[a-f0-9]{64}", data["sha"])
            or sorted(data["order"]) != ["aws", "modal", "shadeform"]
            or type(data["batches"]) is not int
            or not 1 <= data["batches"] <= 100000
            or type(data["denied"]) is not int
            or not 1 <= data["denied"] <= 4
            or len(data["retry_ms"]) != 2
            or not all(positive(x) and x < 10000 for x in data["retry_ms"])
            or data["steps"] != [4, 8, 12]
            or type(data["clients"]) is not int
            or data["clients"] != 4
            or type(data["correct"]) is not int
            or type(data["unsafe"]) is not int
            or not 0 <= data["unsafe"] <= data["batches"] * 16 - data["correct"]
            or data["correct"] < 0
        ):
            return None
        return dict(
            measured_at=data["at"],
            evidence_sha256=data["sha"],
            all_released=True,
            synthetic_only=True,
            clients=4,
            batch_size=16,
            complete_batches=data["batches"],
            correct=data["correct"],
            false_releases=data["unsafe"],
            rejected_after_last_removal=data["denied"],
            removal_order=data["order"],
            interrupted_request_ms=data["retry_ms"],
            checkpoint_steps=data["steps"],
            training_scope="Qwen3 4B, final attention value projection, rank 8 LoRA",
        )
    except (KeyError, ValueError, TypeError, OverflowError):
        return None


class ConcurrentPool(WarmPool):
    """Bounded FIFO admission. Only one exchange can own each replica's transport.

    The caller owns durable request IDs. Keep a key reserved across all fallback
    attempts. Slow or failed replicas cannot stall unrelated healthy transports.
    """

    def __init__(self, policy, measurements, *, limit=16, **kwargs):
        if type(limit) is not int or not 1 <= limit <= 1024:
            raise ValueError("Invalid queue bound")
        super().__init__(policy, measurements, **kwargs)
        self.limit = limit
        self.active = set()
        self.busy = set()
        self.waiting = []
        self.last_used = dict.fromkeys(self.rows, self.clock())
        self.expires_at = math.inf
        self.idle_s = math.inf

    def expire_locked(self, now):
        """Fence both admission and replies even when the cleanup thread is delayed."""
        for name in self.rows:
            if name in self.failures:
                continue
            if now >= self.expires_at or (
                not self.policy.synthetic and self.wall() >= self.rows[name].allocation.expires_at
            ):
                self.failures[name] = "Expired"
            elif (
                name not in self.busy
                and name not in self.draining
                and now >= self.last_used[name] + self.idle_s
            ):
                self.failures[name] = "Idle"
            else:
                continue
            self.ready.notify_all()

    def _lease(self, key, deadline, attempted):
        with self.ready:
            self.waiting.append(key)
            try:
                while True:
                    now = self.clock()
                    self.expire_locked(now)
                    remaining = min(deadline, self.expires_at) - now
                    rows = [r for r in self.rank() if r.provider not in attempted]
                    if not rows or remaining <= 0:
                        raise NoCapacity("No worker before deadline")
                    if self.waiting[0] == key:
                        for row in rows:
                            if row.provider not in self.busy:
                                self.busy.add(row.provider)
                                return row, remaining, len(rows)
                    if not self.ready.wait(remaining):
                        raise NoCapacity("Admission timeout")
            finally:
                self.waiting.remove(key)
                self.ready.notify_all()

    def dispatch(self, request_id, indices, send, *, deadline, verify, attempt_s=None, scope=None):
        self.policy.authorize(scope)
        indices = tuple(indices)
        if (
            not isinstance(request_id, str)
            or not request_id
            or not positive(deadline)
            or len(indices) != self.policy.batch_size
            or (attempt_s is not None and not positive(attempt_s))
        ):
            raise ValueError("Invalid request")
        with self.ready:
            if (
                request_id in self.active
                or request_id in self.draining.values()
                or len(self.active) >= self.limit
            ):
                raise NoCapacity("Duplicate or queue full")
            self.active.add(request_id)
        attempted = []
        try:
            while True:
                row, remaining, count = self._lease(request_id, deadline, attempted)
                provider = row.provider
                attempted.append(provider)
                failure = "Unconfirmed"
                try:
                    try:
                        answer = self._attempt(
                            row,
                            send,
                            request_id,
                            indices,
                            remaining,
                            count,
                            attempt_s,
                            min(deadline, self.expires_at),
                        )
                    except _HandedOff:
                        failure = None
                        continue
                    except BadReply:
                        failure = "Integrity"
                        raise
                    except (Unavailable, TimeoutError) as exc:
                        failure = type(exc).__name__
                        continue
                    if self.clock() >= deadline:
                        failure = "Deadline"
                        raise NoCapacity("Late response")
                    if not verify(row, answer, request_id, indices):
                        failure = "Integrity"
                        raise BadReply(provider)
                    with self.ready:
                        now = self.clock()
                        self.expire_locked(now)
                        if provider in self.failures:
                            # Withdrawal and result acceptance serialize on the same lock.
                            continue
                        if not self.policy.accepts(self.rows[provider], self.wall()):
                            failure = "Expired"
                            continue
                        if now >= deadline:
                            failure = "Deadline"
                            raise NoCapacity("Late verification")
                        failure = None
                        return row, answer, attempted
                finally:
                    with self.ready:
                        if failure:
                            self.failures.setdefault(provider, failure)
                        self.last_used[provider] = self.clock()
                        self.busy.remove(provider)
                        self.ready.notify_all()
        finally:
            with self.ready:
                self.active.remove(request_id)
