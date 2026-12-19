"""A sustained, closed-loop exercise on fixed held-out orders.

Calibrate each replica with identical batches before measuring availability.
The fault injector is supplied only by the isolated qualification runner.
"""

import math
import time
import uuid
from dataclasses import asdict

from deploy.aws.cloud.live import Measurement, Requirements, WarmPool
from deploy.qualification import gpu, replica

BATCH = 16
DEVICES = {"modal": "NVIDIA L4", "shadeform": "NVIDIA L40S", "aws": "NVIDIA A10G"}
REPEATS = 4
COUNT = 96


def percentile(values, fraction):
    return sorted(values)[math.ceil(len(values) * fraction) - 1]


def valid(row, response, key, indices):
    return (
        isinstance(response, dict)
        and response.get("adapter") == row.model
        and response.get("fixture") == row.fixture
        and response.get("gpu") == row.device
        and response.get("id") == key
        and response.get("indices") == list(indices)
        and isinstance(response.get("answers"), list)
        and len(response["answers"]) == len(indices)
        and all(label in ("ship", "hold") for label in response["answers"])
        and type(response.get("ms")) in (float, int)
        and 0 < response["ms"] < 12000
        and bool(response.get("cuda"))
    )


def score(truth, indices, answers):
    pairs = list(zip((truth[i] for i in indices), answers, strict=True))
    return (
        sum(x == y for x, y in pairs),
        sum(x == "hold" and y == "ship" for x, y in pairs),
    )


def calibrate(provider, send, truth, hourly, overhead):
    times = []
    cuda = []
    rounds = []
    base = Requirements(replica.ADAPTER, replica.FIXTURE, BATCH, COUNT, 90, 3, 1000, synthetic=True)
    metadata = Measurement(
        provider,
        DEVICES[provider],
        base.model,
        base.fixture,
        BATCH,
        COUNT,
        0,
        0,
        0,
        0,
        hourly,
        0,
        provider != "shadeform",
    )
    for epoch in range(REPEATS + 1):
        answers = []
        for i in range(0, COUNT, BATCH):
            key = uuid.uuid4().hex
            unit = tuple(range(i, i + BATCH))
            start = time.monotonic()
            reply = send(provider, key, unit, 2.5)
            elapsed = time.monotonic() - start
            if not valid(metadata, reply, key, unit):
                raise RuntimeError("Incorrect calibration identity")
            if epoch:
                times.append(elapsed)
                cuda.append(reply["ms"])
            answers.extend(reply["answers"])
        rounds.append(answers)
    scores = [score(truth, range(COUNT), a) for a in rounds]
    seconds = sum(times) / REPEATS
    row = Measurement(
        provider,
        DEVICES[provider],
        base.model,
        base.fixture,
        BATCH,
        COUNT,
        min(s[0] for s in scores),
        max(s[1] for s in scores),
        percentile(times, 0.95) * 1000,
        seconds,
        hourly,
        int(time.time()),
        provider != "shadeform",
        overhead * seconds / 3600,
    )
    return row, dict(
        answers=rounds,
        wall_s=times,
        compute_ms=cuda,
        rate=hourly,
        controller_hourly=overhead,
        measured=asdict(row),
        usd_per_1000_correct=float(row.per_correct()) * 1000 if row.correct else None,
    )


def run(send, terminate, rates, progress, *, period_s=60, controller_hourly=0.30):
    if set(rates) != set(DEVICES) or not 30 <= period_s <= 180:
        raise ValueError("Expected three providers and a bounded interval")
    test = gpu.split("balance")[2]
    if gpu.digest(test) != replica.FIXTURE:
        raise ValueError("Wrong split")
    truth = [r["answer"] for r in test]
    measurements = []
    evidence = dict(
        calibration={},
        requests=[],
        faults=[],
        mode="closed_loop",
        period_s=period_s,
        batch_size=BATCH,
        fixture=replica.FIXTURE,
        adapter=replica.ADAPTER,
    )
    for provider, price in rates.items():
        row, records = calibrate(provider, send, truth, price, controller_hourly)
        measurements.append(row)
        evidence["calibration"][provider] = records
        progress("calibrating", provider=provider, correct=row.correct, p95_ms=row.p95_ms)
    policy = Requirements(
        replica.ADAPTER, replica.FIXTURE, BATCH, COUNT, 90, 3, 1000, synthetic=True
    )
    pool = WarmPool(policy, measurements)
    ranked = [r.provider for r in pool.rank()]
    if len(ranked) != 3:
        progress("rejected", eligible=ranked, calibration=evidence["calibration"])
        raise ValueError("All three workers must qualify on identical traffic")
    evidence["ranking"] = ranked
    clock = time.monotonic
    begin = clock()
    origin = begin
    elapsed = 0
    sequence = 0
    switches = 0
    # Submit continuously. Inject after whole 96-record cycles to keep class mix equal.
    while True:
        if sequence % (COUNT // BATCH) == 0 and clock() - origin >= period_s:
            if switches == 2:
                break
            victim = ranked[switches]
            before = clock()
            ack = terminate(victim)
            if ack.get("exit_code") != -9:
                raise RuntimeError("Worker termination was not confirmed")
            evidence["faults"].append(
                dict(victim=victim, exit_code=-9, at_s=before - begin, ack_s=clock() - before)
            )
            switches += 1
            origin = clock()
        if clock() - begin > 3 * period_s + 65 or sequence > 30000:
            raise TimeoutError("Exercise exceeded its request or time limit")
        idx = sequence * BATCH % COUNT
        indices = tuple(range(idx, idx + BATCH))
        key = uuid.uuid4().hex
        started = clock()
        selected, reply, attempted = pool.dispatch(
            key, indices, send, deadline=begin + elapsed + 8, verify=valid, attempt_s=2.5
        )
        end = clock()
        if selected.provider != ranked[switches]:
            raise RuntimeError("Unexpected failover order")
        if len(attempted) > 1:
            f = evidence["faults"][-1]
            if attempts_wrong(f, attempted, selected.provider):
                raise RuntimeError("Incorrect replay")
            f.update(recovered=selected.provider, gap_s=end - begin - elapsed, request_id=key)
        correct, unsafe = score(truth, indices, reply["answers"])
        evidence["requests"].append(
            dict(
                id=key,
                offset=idx,
                provider=selected.provider,
                attempted=attempted,
                start_s=started - begin,
                latency_ms=(end - started) * 1000,
                cuda_ms=reply["ms"],
                answers=reply["answers"],
                correct=correct,
                unsafe=unsafe,
            )
        )
        elapsed = end - begin
        if sequence % 100 == 0:
            progress(
                "traffic",
                ranking=ranked,
                active=selected.provider,
                batches=sequence + 1,
                failures=len(pool.failures),
                elapsed=round(elapsed, 2),
            )
        sequence += 1
    evidence.update(duration_s=elapsed, failures=pool.failures)
    return evidence


def attempts_wrong(fault, attempted, provider):
    return "recovered" in fault or attempted != [fault["victim"], provider]


def verify(evidence):
    """Independently recheck price order, replay bounds, every decision and fault window."""
    test = gpu.split("balance")[2]
    truth = [r["answer"] for r in test]
    ranked = evidence["ranking"]
    if (
        set(ranked) != set(DEVICES)
        or len(ranked) != 3
        or evidence["fixture"] != gpu.digest(test)
        or evidence["adapter"] != replica.ADAPTER
        or len(evidence["faults"]) != 2
        or set(evidence["failures"]) != set(ranked[:2])
        or evidence["period_s"] < 30
    ):
        raise ValueError("Incomplete exercise")
    pricing = {}
    for name in ranked:
        item = evidence["calibration"][name]
        elapsed = item["wall_s"]
        if len(elapsed) != REPEATS * COUNT // BATCH or len(item["answers"]) != REPEATS + 1:
            raise ValueError("Wrong sample count")
        scores = [score(truth, range(COUNT), a) for a in item["answers"]]
        good = min(c for c, _ in scores)
        if good < 90 or max(m for _, m in scores) > 3 or percentile(elapsed, 0.95) > 1:
            raise ValueError("Unqualified option")
        cost = sum(elapsed) / REPEATS * (item["rate"] + item["controller_hourly"]) / 3600 / good
        if not math.isclose(cost * 1000, item["usd_per_1000_correct"]) or cost <= 0:
            raise ValueError("Invalid price")
        pricing[name] = (cost, percentile(elapsed, 0.95), name)
    if sorted(pricing, key=pricing.get) != ranked:
        raise ValueError("More expensive worker selected")
    seen = set()
    phase = 0
    rows = {name: [] for name in ranked}
    previous_end = 0.0
    for i, r in enumerate(evidence["requests"]):
        if r["id"] in seen or r["offset"] != i * BATCH % COUNT:
            raise ValueError("Duplicate or missing response")
        seen.add(r["id"])
        end = r["start_s"] + r["latency_ms"] / 1000
        gap = end - previous_end
        if not previous_end - 1e-6 <= r["start_s"] < end or not 0 < gap < 8:
            raise ValueError("Invalid or overdue response window")
        if len(r["attempted"]) == 1 and r["start_s"] - previous_end > 1:
            raise ValueError("Excessive gap in request stream")
        if len(r["attempted"]) > 1:
            if phase >= 2:
                raise ValueError("Unexpected extra transition")
            fault = evidence["faults"][phase]
            if (
                not previous_end - 1e-6 <= fault["at_s"] <= r["start_s"] + 1e-6
                or not 0 <= fault["ack_s"] <= r["start_s"] - fault["at_s"] + 1e-6
                or not math.isclose(fault["gap_s"], gap, abs_tol=1e-6)
                or fault["request_id"] != r["id"]
                or fault["exit_code"] != -9
                or r["attempted"] != ranked[phase : phase + 2]
                or fault["victim"] != ranked[phase]
                or fault["recovered"] != ranked[phase + 1]
            ):
                raise ValueError("Unconfirmed outage")
            phase += 1
        elif r["attempted"] != [r["provider"]]:
            raise ValueError("Unaccounted route")
        if r["provider"] != ranked[phase] or not 0 < r["latency_ms"] < 8000:
            raise ValueError("Incorrect or late response")
        a = r["answers"]
        if not all(x in ("ship", "hold") for x in a) or score(
            truth, range(r["offset"], r["offset"] + BATCH), a
        ) != (r["correct"], r["unsafe"]):
            raise ValueError("Invalid answer")
        rows[r["provider"]].append(r)
        previous_end = end
    if not math.isclose(previous_end, evidence["duration_s"], abs_tol=1e-6):
        raise ValueError("Mismatched exercise length")
    summary = {}
    for name, part in rows.items():
        if not part or len(part) * BATCH % COUNT:
            raise ValueError("Incomplete window")
        span = part[-1]["start_s"] - part[0]["start_s"] + part[-1]["latency_ms"] / 1000
        if span < evidence["period_s"] - 0.1:
            raise ValueError("Unsustained traffic")
        timings = [k["latency_ms"] for k in part]
        correct = sum(k["correct"] for k in part)
        unsafe = sum(k["unsafe"] for k in part)
        if correct * COUNT < 90 * len(part) * BATCH or unsafe * COUNT > 3 * len(part) * BATCH:
            raise ValueError("Quality fell during replay")
        summary[name] = dict(
            seconds=span,
            requests=len(part),
            orders=len(part) * BATCH,
            correct=correct,
            unsafe=unsafe,
            p50_ms=percentile(timings, 0.5),
            p95_ms=percentile(timings, 0.95),
            max_ms=max(timings),
            p95_compute_ms=percentile([r["cuda_ms"] for r in part], 0.95),
            warm_gpu_usd_per_1000_correct=span
            * evidence["calibration"][name]["rate"]
            / 3.6
            / correct,
        )
    return summary
