"""Operator-only sustained partitions of both inference and provider management.

Never change shared networking. A cut affects only this exercise's transports.
The coordinator and its clock remain available. No mutations are replayed.
"""

import threading
import time
import uuid
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from functools import partial
from itertools import pairwise

from deploy.aws.cloud import leases, live


def client_gaps(segment, clients, began, ended, limit):
    """Measure silence up to the first reply, between replies and up to the end."""
    times = [[began] for _ in range(clients)]
    for idx, _, finished, _, _ in segment:
        times[idx].append(finished)
    gaps = []
    for replies in times:
        replies.append(ended)
        worst = max(b - a for a, b in pairwise(replies))
        if worst > limit:
            raise RuntimeError("Client stalled during degraded service")
        gaps.append(round(1000 * worst, 2))
    return gaps


def run(
    pool,
    send,
    verify,
    release,
    isolate,
    reconnect,
    *,
    seconds,
    clients,
    attempt_s,
    ttl,
    drain_s,
    scope=None,
    request_namespace=None,
):
    """Remove the cheapest healthy route each time and keep every caller running."""
    # Reject a mismatched tenant before installing monitors or touching any worker.
    pool.policy.authorize(scope)
    order = [r.provider for r in pool.rank()]
    if set(order) != {"aws", "modal", "shadeform"} or not 1 <= clients <= pool.limit:
        raise ValueError("Need three calibrated providers and bounded concurrency")
    if (
        not live.positive(seconds)
        or not live.positive(ttl)
        or (attempt_s is not None and not 0 < attempt_s < ttl)
    ):
        raise ValueError("Invalid blackout duration or timeout")
    clock = time.monotonic
    lock = threading.Condition()
    stop = threading.Event()
    failed_controls = Counter()
    records = {}
    outages = []
    cuts = {}
    refused = 0

    def cleanup(name, *grant):
        try:
            return release[name](*grant)
        except (TimeoutError, live.Unavailable):
            with lock:
                failed_controls[name] += 1
                lock.notify_all()
            raise

    def client(idx):
        nonlocal refused
        seq = idx
        while not stop.is_set():
            # A shared test namespace reproduces the same IDs in independent workspaces.
            key = (
                uuid.uuid4()
                if request_namespace is None
                else uuid.uuid5(request_namespace, str(seq))
            ).hex
            start = clock()
            width = pool.policy.batch_size
            offset = seq * width % pool.policy.samples
            indices = tuple((offset + j) % pool.policy.samples for j in range(width))
            try:
                row, _, attempts = pool.dispatch(
                    key,
                    indices,
                    send,
                    deadline=start + ttl,
                    verify=verify,
                    attempt_s=attempt_s,
                    scope=scope,
                )
            except live.NoCapacity:
                with lock:
                    if len(cuts) < 3 or pool.rank():
                        raise RuntimeError("Refused traffic with an eligible provider") from None
                    refused += 1
                stop.wait(0.05)
                continue
            with lock:
                if key in records or len(attempts) != len(set(attempts)):
                    raise RuntimeError("Duplicate request or repeated route")
                if row.provider in cuts and start >= cuts[row.provider]:
                    raise RuntimeError("Served through a partition")
                records[key] = (idx, start, clock(), row.provider, len(attempts))
                lock.notify_all()
            seq += clients

    started = clock()
    guard = leases.Leases(
        pool,
        {p: partial(cleanup, p) for p in order},
        idle_s=max(10, seconds + ttl),
        maximum_s=3 * (seconds + ttl) + 60,
        retry_s=min(1, seconds / 4),
        drain_s=drain_s,
    )
    with guard, ThreadPoolExecutor(max_workers=clients) as workers:
        pending = [workers.submit(client, i) for i in range(clients)]

        def healthy():
            for task in pending:
                if task.done():
                    task.result()
                    raise RuntimeError("Client stopped before drain")

        try:
            with lock:
                if not lock.wait_for(
                    lambda: {v[3] for v in records.values()} == set(order), timeout=ttl + 5
                ):
                    healthy()
                    raise RuntimeError("Traffic did not reach all three providers")
            for pos, name in enumerate(order):
                healthy()
                with lock:
                    if set(pool.failures) != set(order[:pos]):
                        raise RuntimeError("Unexpected interruption")
                    cuts[name] = clock()
                    isolate(name)
                    initial = refused
                # Require a data-plane failure and an independently failed release call.
                with lock:
                    if not lock.wait_for(
                        lambda name=name: failed_controls[name] > 0, timeout=ttl + 5
                    ):
                        healthy()
                        raise RuntimeError("No blocked management request")
                if pool.failures.get(name) not in ("TimeoutError", "Unavailable"):
                    raise RuntimeError("Incorrect withdrawal cause")
                began = clock()
                while clock() - began < seconds:
                    healthy()
                    time.sleep(min(0.1, seconds / 5))
                with lock:
                    ended = clock()
                    segment = [v for v in records.values() if v[1] >= began]
                    gaps = []
                    if pos < 2:
                        gaps = client_gaps(segment, clients, began, ended, min(ttl, seconds / 2))
                        if {v[0] for v in segment} != set(range(clients)) or refused != initial:
                            raise RuntimeError("Insufficient continuous service")
                        if {v[3] for v in segment} != set(order[pos + 1 :]):
                            raise RuntimeError("Incorrect surviving routes")
                    elif segment or refused <= initial:
                        raise RuntimeError("No proof of rejection with all routes down")
                    if guard.released or any(failed_controls[p] < 1 for p in cuts):
                        raise RuntimeError("Release acknowledged while unreachable")
                    outages.append(
                        dict(
                            removed=name,
                            seconds=round(ended - began, 3),
                            longest_gap_ms_by_client=gaps,
                            completed=len(segment),
                            refused=refused - initial,
                            served_by=dict(Counter(v[3] for v in segment)),
                        )
                    )
        finally:
            stop.set()
            for name in cuts:
                reconnect(name)
        for task in pending:
            task.result()
    if guard.released != set(order) or pool.busy or pool.active or pool.waiting:
        raise RuntimeError("Unconfirmed cleanup")
    latencies = sorted((r[2] - r[1]) * 1000 for r in records.values())
    return dict(
        clients=clients,
        phases=outages,
        wall_s=round(clock() - started, 3),
        completed=len(records),
        refused=refused,
        retried=sum(v[4] > 1 for v in records.values()),
        p95_ms=round(latencies[(95 * len(latencies) - 1) // 100], 2),
        blocked_cleanup=dict(failed_controls),
        released=sorted(guard.released),
    )
