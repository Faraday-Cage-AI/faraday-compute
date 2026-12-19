"""Exercise loss of whole, disposable allocations. No production endpoints or user inputs."""

import hashlib
import json
import math
import re
import threading
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict

from deploy.aws.cloud import live
from deploy.qualification import continuation as ck
from deploy.qualification import gpu, replica, traffic

CLIENTS = 4
DEADLINE = 10
RATES = {"aws": 2.03, "modal": 1.122048, "shadeform": 0.98}
OVERHEAD = 0.30


def identity():
    train, _, test, _ = gpu.split("balance")
    if gpu.digest(test) != replica.FIXTURE:
        raise ValueError("Unexpected test set")
    return gpu.digest(train), [x["answer"] for x in test]


def encoded(data):
    return json.dumps(data, sort_keys=True, allow_nan=False, separators=(",", ":")).encode()


def commit(client, bucket, prefix, step, obj):
    """A stale writer cannot replace the committed optimizer or advance the cursor."""
    key = prefix + f"committed/{step}.json"
    blob = encoded(obj)
    if len(blob) >= ck.LIMIT:
        raise ValueError("Oversize checkpoint")
    client.put_object(
        Bucket=bucket, Key=key, Body=blob, IfNoneMatch="*", ServerSideEncryption="AES256"
    )
    return hashlib.sha256(blob).hexdigest()


def restore(client, bucket, prefix, step, checksum):
    obj = client.get_object(Bucket=bucket, Key=prefix + f"committed/{step}.json")
    with obj["Body"] as f:
        blob = f.read(ck.LIMIT)
    if len(blob) >= ck.LIMIT or hashlib.sha256(blob).hexdigest() != checksum:
        raise ValueError("Wrong saved checkpoint")
    return json.loads(blob)


def verify_step(part, parent, provider, pos, fixture, *, recipe=ck.RECIPE):
    stride = ck.STRIDE[recipe]
    n = pos * stride
    if (
        part["provider"] != provider
        or part["gpu"] != traffic.DEVICES[provider]
        or part["adapter"] != replica.ADAPTER
        or part["fixture"] != replica.FIXTURE
        or part["restored"] != (parent["checkpoint"]["sha256"] if parent else replica.ADAPTER)
        or (parent and part["before"] != parent["after"])
        or part["after"] == part["before"]
        or not all(re.fullmatch("[a-f0-9]{64}", part[k]) for k in ("after", "before"))
        or len(part["losses"]) != stride
        or any(not math.isfinite(v) or v < 0 for v in part["losses"])
    ):
        raise ValueError("Training lineage mismatch")
    payload = ck.unpack(
        part["checkpoint"], adapter=replica.ADAPTER, fixture=fixture, step=n + stride, recipe=recipe
    )

    # This fixed Qwen3-4B recipe writes each FP32 projection followed by
    # its two Adam moments. Bind the reported update to the saved tensors.
    a, b = 8 * 2560 * 4, 8 * 1024 * 4
    if (
        len(payload) != 3 * (a + b)
        or ck.digest(payload[:a] + payload[3 * a : 3 * a + b]) != part["after"]
    ):
        raise ValueError("Checkpoint weights disagree with the reported update")


def run(send, train, destroy, persist, reload, progress, *, seconds=45):
    if not 30 <= seconds <= 90:
        raise ValueError("Invalid exercise duration")
    fixture, truth = identity()
    evidence = dict(calibration={}, phases=[], training=fixture, seconds=seconds, clients=CLIENTS)
    policy = live.Requirements(
        replica.ADAPTER, replica.FIXTURE, 16, 96, 90, 3, 1000, synthetic=True
    )
    rows = []
    for provider, hourly in RATES.items():
        row, data = traffic.calibrate(provider, send, truth, hourly, OVERHEAD)
        rows.append(row)
        evidence["calibration"][provider] = data
        progress("calibration", provider=provider, correct=row.correct, p95=row.p95_ms)
    pool = live.ConcurrentPool(policy, rows, limit=CLIENTS)
    ranking = [row.provider for row in pool.rank()]
    if len(ranking) != 3:
        raise ValueError("Three verified replicas required")
    evidence["ranking"] = ranking
    clock = time.monotonic
    start = clock()
    previous = None
    for pos, victim in enumerate(ranking):
        # An earlier provider must be confirmed gone before advancing the only writer.
        if pool.rank()[0].provider != victim:
            raise ValueError("Unexpected failover")
        cursor = pos * ck.STEPS
        progress("training", provider=victim, step_number=cursor)
        parent = reload(cursor, previous) if previous else None
        t = clock()
        part = train(
            victim,
            dict(drill=ck.RECIPE, step=cursor, parent=parent["checkpoint"] if parent else None),
        )
        part.update(provider=victim)
        verify_step(part, parent, victim, pos, fixture)
        previous = persist(cursor + ck.STEPS, part)
        if reload(cursor + ck.STEPS, previous) != part:
            raise ValueError("Checkpoint not durable")
        phase = dict(
            provider=victim,
            committed=previous,
            step=cursor + ck.STEPS,
            training_s=clock() - t,
            train_start_s=t - start,
            requests=[],
            restored=part["restored"],
            output=part["checkpoint"]["sha256"],
        )
        evidence["phases"].append(phase)
        progress("concurrent", provider=victim, clients=CLIENTS, step_number=cursor + ck.STEPS)
        phase.update(began=clock() - start)
        stop = threading.Event()
        ready = threading.Barrier(CLIENTS)
        lock = threading.Lock()

        def user(index, ready=ready, stop=stop, pos=pos, lock=lock, phase=phase):
            ready.wait(timeout=3)
            seq = index
            while not stop.is_set():
                offset = (seq * traffic.BATCH) % traffic.COUNT
                indices = tuple(range(offset, offset + traffic.BATCH))
                key = uuid.uuid4().hex
                begun = clock()
                rec = dict(id=key, seq=seq, client=index, at=begun - start, calls=[])

                def exchange(name, request_id, batch, remaining, rec=rec):
                    attempt = dict(provider=name, at=clock() - start)
                    rec["calls"].append(attempt)
                    try:
                        return send(name, request_id, batch, min(remaining, 3))
                    except (live.Unavailable, TimeoutError) as exc:
                        attempt["failure"] = type(exc).__name__
                        raise
                    finally:
                        attempt["end"] = clock() - start

                try:
                    row, answer, _ = pool.dispatch(
                        key,
                        indices,
                        exchange,
                        deadline=begun + DEADLINE,
                        verify=traffic.valid,
                        attempt_s=3,
                    )
                    rec.update(provider=row.provider, reply=answer)
                except live.NoCapacity:
                    if pos != 2 or pool.rank():
                        raise
                    rec.update(provider=None)
                    stop.set()
                rec["end"] = clock() - start
                with lock:
                    phase["requests"].append(rec)
                seq += CLIENTS

        with ThreadPoolExecutor(max_workers=CLIENTS) as clients:
            jobs = [clients.submit(user, i) for i in range(CLIENTS)]
            try:
                while clock() - start - phase["began"] < seconds:
                    for j in jobs:
                        if j.done():
                            j.result()
                            raise RuntimeError("Load stopped early")
                    if pool.failures.keys() != set(ranking[:pos]):
                        raise RuntimeError("Unexpected failure before injection")
                    time.sleep(0.1)
                progress("withdrawing", provider=victim, requests=len(phase["requests"]))
                phase["cut"] = clock() - start
                # Invoke the real provider control plane while callers continue using the route.
                # Either a transport error or verified resource removal invalidates the lease.
                phase["confirmed"] = destroy(victim)
                phase["removed"] = clock() - start
                deadline = clock() + 18
                while victim not in pool.failures and clock() < deadline:
                    time.sleep(0.05)
                if victim not in pool.failures or phase["confirmed"] is not True:
                    raise RuntimeError("No confirmed route loss")
                if pos < 2:
                    time.sleep(1)
            finally:
                stop.set()
            for j in jobs:
                j.result()
        phase["drained"] = clock() - start
        progress(
            "drained",
            provider=victim,
            requests=len(phase["requests"]),
            failures=dict(pool.failures),
        )
    evidence["failures"] = pool.failures
    return evidence


def verify(data, reload):
    fixture, truth = identity()
    if (
        data["training"] != fixture
        or data["clients"] != CLIENTS
        or not 30 <= data["seconds"] <= 90
        or len(data["phases"]) != 3
        or set(data["failures"]) != set(RATES)
    ):
        raise ValueError("Incomplete exercise")
    policy = live.Requirements(
        replica.ADAPTER, replica.FIXTURE, 16, 96, 90, 3, 1000, synthetic=True
    )
    rows = {}
    for provider, rate in RATES.items():
        sample = data["calibration"][provider]
        times = sample["wall_s"]
        scores = [traffic.score(truth, range(96), a) for a in sample["answers"]]
        if (
            len(times) != traffic.REPEATS * 6
            or len(scores) != traffic.REPEATS + 1
            or not all(live.positive(x) for x in times)
        ):
            raise ValueError("Missing calibration")
        duration = sum(times) / traffic.REPEATS
        row = live.Measurement(
            provider,
            traffic.DEVICES[provider],
            replica.ADAPTER,
            replica.FIXTURE,
            16,
            96,
            min(v[0] for v in scores),
            max(v[1] for v in scores),
            traffic.percentile(times, 0.95) * 1000,
            duration,
            rate,
            sample["measured"]["measured_at"],
            provider != "shadeform",
            duration * OVERHEAD / 3600,
        )
        if not policy.accepts(row, row.measured_at) or asdict(row) != sample["measured"]:
            raise ValueError("Invalid benchmark")
        rows[provider] = row
    ranking = sorted(rows, key=lambda p: (rows[p].per_correct(), rows[p].p95_ms, p))
    if ranking != data["ranking"]:
        raise ValueError("Cost ranking mismatch")
    seen = set()
    prior = None
    end = 0
    result = []
    for i, phase in enumerate(data["phases"]):
        provider = ranking[i]
        step = (i + 1) * ck.STEPS
        if (
            phase["provider"] != provider
            or phase["confirmed"] is not True
            or phase["step"] != step
            or not end <= phase["train_start_s"] < phase["began"] < phase["cut"]
            or not phase["cut"] <= phase["removed"] <= phase["drained"]
            or phase["cut"] - phase["began"] < data["seconds"]
        ):
            raise ValueError("Invalid phase")
        part = reload(step, phase["committed"])
        verify_step(part, prior, provider, i, fixture)
        if phase["restored"] != part["restored"] or phase["output"] != part["checkpoint"]["sha256"]:
            raise ValueError("Invalid training receipt")
        prior = part
        end = phase["drained"]
        clients = [[] for _ in range(CLIENTS)]
        intervals = {p: [] for p in ranking[i:]}
        completed = []
        rejected = 0
        recovered = []
        errors = []
        correct = unsafe = 0
        for r in sorted(phase["requests"], key=lambda r: r["at"]):
            if (
                not re.fullmatch("[0-9a-f]{32}", r["id"])
                or r["id"] in seen
                or not phase["began"] <= r["at"] < r["end"] <= end
                or r["end"] - r["at"] >= DEADLINE
                or not 0 <= r["client"] < CLIENTS
            ):
                raise ValueError("Duplicate or late request")
            seen.add(r["id"])
            series = clients[r["client"]]
            if r["seq"] != r["client"] + len(series) * CLIENTS or (
                series and not 0 <= r["at"] - series[-1]["end"] < 1
            ):
                raise ValueError("Missing or discontinuous client stream")
            series.append(r)
            offset = r["seq"] * 16 % 96
            indices = range(offset, offset + 16)
            last = r["at"]
            attempts = r["calls"]
            for j, a in enumerate(attempts):
                if not last <= a["at"] < a["end"] <= r["end"] or a["provider"] not in intervals:
                    raise ValueError("Overlapping attempts or retired route")
                last = a["end"]
                intervals[a["provider"]].append((a["at"], a["end"]))
                if "failure" in a:
                    if (
                        a["provider"] != provider
                        or j != 0
                        or last < phase["cut"]
                        or a["failure"] != data["failures"][provider]
                    ):
                        raise ValueError("Unexpected loss")
                    errors.append(a["failure"])
                elif j != len(attempts) - 1 or r["provider"] != a["provider"]:
                    raise ValueError("Ambiguous completion")
            if r["provider"] is None:
                if i != 2 or r["end"] < phase["cut"] or "reply" in r:
                    raise ValueError("Unserved request with surviving capacity")
                rejected += 1
                continue
            if (
                not attempts
                or "failure" in attempts[-1]
                or not traffic.valid(rows[r["provider"]], r["reply"], r["id"], indices)
            ):
                raise ValueError("Unverified response")
            if len(attempts) > 1:
                if r["provider"] == provider:
                    raise ValueError("Reused failed replica")
                recovered.append(r["end"] - r["at"])
            c, u = traffic.score(truth, indices, r["reply"]["answers"])
            correct += c
            unsafe += u
            completed.append((r["end"] - r["at"]) * 1000)
        if (
            len(errors) != 1
            or len(recovered) != (i < 2)
            or bool(rejected) != (i == 2)
            or not all(
                series
                and series[0]["at"] - phase["began"] < 1
                and series[-1]["end"] >= phase["cut"]
                for series in clients
            )
        ):
            raise ValueError("Unverified failure or concurrency")
        for active in intervals.values():
            active.sort()
            if not active or any(b[0] < a[1] for a, b in zip(active, active[1:], strict=False)):
                raise ValueError("Missing or overlapping GPU leases")
        if max(v[0][0] for v in intervals.values()) >= min(v[0][1] for v in intervals.values()):
            raise ValueError("No simultaneous RPCs")
        result.append(
            dict(
                removed=provider,
                step=step,
                completed=len(completed),
                rejected=rejected,
                correct=correct,
                unsafe=unsafe,
                p50_ms=traffic.percentile(completed, 0.5),
                p95_ms=traffic.percentile(completed, 0.95),
                retry_s=recovered,
                error=errors[0],
                time_to_absence_s=phase["removed"] - phase["cut"],
            )
        )
    return result
