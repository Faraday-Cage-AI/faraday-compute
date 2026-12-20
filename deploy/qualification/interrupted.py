"""Controlled lease loss during active training on the disposable replicas.

Only the coordinator can commit. A worker has no write access to the journal.
Revoking a lease invalidates even a successfully returned but uncommitted update.
"""

import math
import threading
import time
from concurrent.futures import ThreadPoolExecutor

from deploy.aws.cloud import live
from deploy.qualification import continuation as ck
from deploy.qualification import outage, traffic

STRIDE = ck.STRIDE[ck.EPOCH]


def routes(prices):
    if set(prices) != set(outage.RATES) or not all(live.positive(x) for x in prices.values()):
        raise ValueError("Expected three eligible training prices")
    return sorted(prices, key=lambda p: (prices[p], p))


def interrupt(train, destroy, provider, query):
    """Revoke the current writer before removing the rental. Do not commit a late reply."""
    started = threading.Event()

    def invoke():
        started.set()
        return train(provider, query)

    begin = time.monotonic()
    with ThreadPoolExecutor(max_workers=1) as pool:
        work = pool.submit(invoke)
        if not started.wait(3):
            raise RuntimeError("Missing training call")
        time.sleep(0.5)
        if work.done():
            work.result()
            raise RuntimeError("Training already finished before withdrawal")
        revoke = time.monotonic()
        if destroy(provider) is not True:
            raise RuntimeError("Do not replay until provider confirms removal")
        removed = time.monotonic()
        try:
            work.result(timeout=52)
        except (live.Unavailable, TimeoutError) as exc:
            if not work.done():
                raise RuntimeError("Unresolved training attempt") from exc
            outcome = type(exc).__name__
        else:
            outcome = "DiscardedAfterRevocation"
    return dict(
        provider=provider,
        step=query["step"],
        parent=query["parent"]["sha256"],
        inflight_s=revoke - begin,
        confirmed_s=removed - revoke,
        settled_s=time.monotonic() - revoke,
        outcome=outcome,
        released=True,
    )


def run(train, destroy, persist, reload, prices, progress, write):
    fixture, _ = outage.identity()
    ranking = routes(prices)
    record = dict(prices=prices, ranking=ranking, training=fixture, commits=[], interruptions=[])
    previous = None
    failed = set()
    clock = time.monotonic
    start = clock()
    for epoch in range(ck.SEGMENTS):
        cursor = epoch * STRIDE
        parent = reload(cursor, previous) if previous else None
        request = dict(drill=ck.EPOCH, step=cursor, parent=parent["checkpoint"] if parent else None)
        if epoch:
            owner = record["commits"][-1]["provider"]
            progress("interrupt", provider=owner, after_steps=cursor)
            loss = interrupt(train, destroy, owner, request)
            loss["at_s"] = clock() - start
            record["interruptions"].append(loss)
            failed.add(owner)
            write("loss-progress.json", record)
            # Restore solely from the immutable parent, never a lost worker's reply.
            parent = reload(cursor, previous)
            request["parent"] = parent["checkpoint"]
        provider = next(p for p in ranking if p not in failed)
        progress("optimizer", provider=provider, at_step=cursor)
        now = clock()
        part = train(provider, request)
        part.update(provider=provider)
        outage.verify_step(part, parent, provider, epoch, fixture, recipe=ck.EPOCH)
        previous = persist(cursor + STRIDE, part)
        if reload(cursor + STRIDE, previous) != part:
            raise ValueError("Could not verify committed update")
        record["commits"].append(
            dict(
                step=cursor + STRIDE,
                provider=provider,
                sha=previous,
                began=now - start,
                end=clock() - start,
            )
        )
        write("loss-progress.json", record)
    return record


def verify(data, reload):
    fixture, truth = outage.identity()
    ranking = routes(data["prices"])
    if (
        data["ranking"] != ranking
        or len(data["commits"]) != 3
        or len(data["interruptions"]) != 2
        or data["training"] != fixture
    ):
        raise ValueError("Incomplete training drill")
    parent = None
    steps = []
    end = 0
    for i, entry in enumerate(data["commits"]):
        provider = ranking[i]
        cursor = i * STRIDE
        if (
            entry["step"] != cursor + STRIDE
            or entry["provider"] != provider
            or not end <= entry["began"] < entry["end"]
        ):
            raise ValueError("Unverified provider or checkpoint order")
        if i:
            loss = data["interruptions"][i - 1]
            if (
                loss["provider"] != ranking[i - 1]
                or loss["released"] is not True
                or loss["step"] != cursor
                or loss["parent"] != parent["checkpoint"]["sha256"]
                or loss["outcome"]
                not in (
                    "Unavailable",
                    "AllocationRemoved",
                    "TimeoutError",
                    "DiscardedAfterRevocation",
                )
                or not 0.45 <= loss["inflight_s"] < 5
                or not 0 < loss["confirmed_s"] <= loss["settled_s"]
                or not end < loss["at_s"] <= entry["began"]
                or loss["at_s"] - end < loss["inflight_s"] + loss["settled_s"]
            ):
                raise ValueError("Unconfirmed prior writer")
        part = reload(entry["step"], entry["sha"])
        outage.verify_step(part, parent, provider, i, fixture, recipe=ck.EPOCH)
        if not math.isfinite(entry["end"]):
            raise ValueError("Invalid time")
        end = entry["end"]
        steps.append(
            dict(
                step=entry["step"],
                provider=provider,
                optimizer=part["checkpoint"]["sha256"],
                parent=part["restored"],
                mean_loss=sum(part["losses"]) / STRIDE,
                seconds=end - entry["began"],
            )
        )
        parent = part
    labels = parent["held_out"]
    if len(labels) != len(truth) or any(x not in ("ship", "hold") for x in labels):
        raise ValueError("Invalid held-out predictions")
    correct, unsafe = traffic.score(truth, range(len(truth)), labels)
    return dict(
        commits=steps,
        correct=correct,
        unsafe=unsafe,
        samples=len(truth),
        total_s=end,
        interruptions=data["interruptions"],
    )
