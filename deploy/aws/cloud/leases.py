"""Expire warm workers even with no new traffic. Provider hard limits still apply."""

import math
import threading

from . import live


class ReleasePending(RuntimeError):
    """Do not admit a replacement or refund a hold until the provider confirms release."""


class Leases:
    """Own exactly one non-reusable pool and the release callbacks for its allocations.

    Each callback must be idempotent, bound to the original allocation ID and return
    literal True only after checking absence. Never grant a retry a new lease.
    """

    def __init__(self, pool, release, *, idle_s, maximum_s, retry_s=2, drain_s=120):
        if (
            not isinstance(pool, live.ConcurrentPool)
            or not pool.rows
            or set(pool.rows) != set(release)
            or not all(callable(fn) for fn in release.values())
            or not all(live.positive(n) for n in (idle_s, maximum_s, retry_s, drain_s))
            or idle_s > maximum_s
        ):
            raise ValueError("Invalid warm allocation limits")
        self.pool = pool
        self.release = dict(release)
        self.idle = idle_s
        start = pool.clock()
        self.deadline = start + maximum_s
        # Adding a duration can round the absolute deadline up. Keep the
        # monitor, admission and transport on the same bounded deadline.
        if self.deadline - start > maximum_s:
            self.deadline = math.nextafter(self.deadline, -math.inf)
        self.retry = retry_s
        self.drain = drain_s
        self.released = set()
        self.workers = []
        self.done = threading.Event()

    def retire(self, name, reason="Withdrawn"):
        with self.pool.ready:
            if name not in self.release:
                raise ValueError("Unknown provider")
            self._retire_locked(name, reason)

    def _monitor(self, name):
        pool = self.pool
        with pool.ready:
            while name not in pool.failures:
                now = pool.clock()
                pool.expire_locked(now)
                if name in pool.failures:
                    break
                until = self.deadline
                row = pool.rows[name]
                wall = pool.wall()
                if not pool.policy.accepts(row, wall):
                    self._retire_locked(name, "Calibration")
                    break
                # A GPU that cannot serve should not keep billing until the idle
                # timer. A successful recalibration wakes this loop and extends
                # only the measurement window, never the allocation's lifetime.
                valid_until = row.measured_at + pool.policy.max_age_s
                until = min(until, now + max(0.01, valid_until - wall))
                if not pool.policy.synthetic:
                    until = min(until, now + row.allocation.expires_at - wall)
                if name not in pool.busy and name not in pool.draining:
                    until = min(until, pool.last_used[name] + self.idle)
                pool.ready.wait(until - now)
        # A provider outage must not prevent cleanup or inference on any peer.
        delay = self.retry
        while not self.done.is_set():
            try:
                if pool.release_provider(name, self.release[name]):
                    with pool.ready:
                        self.released.add(name)
                        pool.ready.notify_all()
                    return
            except Exception:
                # Never log provider responses or infer release from an exception.
                pass
            self.done.wait(delay)
            delay = min(30, delay * 2)

    def _retire_locked(self, name, reason):
        self.pool.failures.setdefault(name, reason)
        self.pool.ready.notify_all()

    def __enter__(self):
        with self.pool.ready:
            if self.workers or self.pool.expires_at != float("inf") or self.pool.active:
                raise RuntimeError("Cannot reuse active or retired workers")
            self.pool.expires_at = self.deadline
            self.pool.idle_s = self.idle
        for name in self.release:
            worker = threading.Thread(target=self._monitor, args=(name,), daemon=True)
            worker.start()
            self.workers.append(worker)
        return self

    def __exit__(self, *args):
        for name in self.release:
            self.retire(name, "Closed")
        with self.pool.ready:
            if not self.pool.ready.wait_for(
                lambda: len(self.released) == len(self.release), self.drain
            ):
                self.done.set()
                raise ReleasePending("Check allocation status before another launch")
