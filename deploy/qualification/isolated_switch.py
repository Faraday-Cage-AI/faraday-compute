"""Operator-only GPU loss exercise. Fixed public data and non-production claims only."""

import re
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict, replace

from deploy.aws.cloud import live, ownership
from deploy.qualification import continuation, outage, replica, traffic


def require(ok, message):
    if not ok:
        raise ValueError(message)


def device(reply, provider):
    require(
        reply.get("gpu") == traffic.DEVICES[provider]
        and reply.get("adapter") == replica.ADAPTER
        and reply.get("fixture") == replica.FIXTURE,
        "Unverified GPU process",
    )
    return process_device(reply.get("isolation", {}))


def process_device(evidence):
    """Validate the worker independently of which fixed fixture it evaluated."""
    digest = evidence.get("device_sha256", "")
    require(
        evidence.get("policy_version") == "linux-x86_64-v2"
        and evidence.get("seccomp_installed") is True
        and evidence.get("denied") is True
        and evidence.get("outbound_connect_denied") is True
        and evidence.get("provider_env") is False
        and type(evidence.get("uid")) is int
        and evidence["uid"] > 0
        and type(evidence.get("effective_capabilities")) is int
        and evidence["effective_capabilities"] == 0
        and re.fullmatch("[0-9a-f]{64}", digest),
        "Unverified GPU process",
    )
    return digest


class PrimaryPool(live.ConcurrentPool):
    """Start on AWS for this drill only. Rank the remaining GPUs by measured cost."""

    def rank(self):
        return sorted(super().rank(), key=lambda row: row.provider != "aws")


def deny_cross_scope(pool, scope, registry):
    def forbidden(*args, **kwargs):
        raise RuntimeError("Unauthorized transport")

    other = replace(scope, workspace="isolated-other")
    for foreign in (
        other,
        replace(scope, project="other"),
        replace(scope, budget="other"),
        replace(scope, checkpoint_sha256="f" * 64),
        None,
    ):
        try:
            pool.dispatch(
                "conflicting-request",
                range(16),
                forbidden,
                deadline=pool.clock() + 2,
                verify=forbidden,
                scope=foreign,
            )
        except live.NoCapacity:
            continue
        raise ValueError("Unexpected admission")

    for grant in pool.claim.grants:
        # Check each DynamoDB fence independently using the real active claim.
        for clash in (
            replace(grant, scope=other, resource_id="other-" + uuid.uuid4().hex),
            replace(grant, scope=other, device_sha256=ownership.digest(uuid.uuid4().hex)),
        ):
            try:
                registry.acquire((clash,))
            except ownership.OwnershipError:
                for key in (ownership.rental_key(grant), ownership.device_key(grant)):
                    row = registry.read(key)
                    require(
                        row
                        and row["state"]["S"] == "active"
                        and row["claim"]["S"] == pool.claim.token,
                        "Owner changed",
                    )
                continue
            raise ValueError("Conflicting GPU ownership")
    return dict(scope_denials=5, ownership_conflicts=2 * len(pool.claim.grants))


TRAFFIC_SECONDS = 60


def run(name, summary, call, cuts, registry, persist, reload, progress, write):
    require(
        re.fullmatch("fc-load-[0-9]{6}-v[1-9]", name)
        and re.search(r":table/faraday-gpu-owners-qual-[a-f0-9]{12}$", registry.table),
        "Use an isolated qualification registry",
    )
    ids = {"aws": name, "modal": summary["modal_app"], "shadeform": summary["shade_id"]}
    require(set(cuts) == set(ids), "Missing provider release")
    training, truth = outage.identity()
    scope = live.Scope("isolated-test", name, "isolated-budget", replica.ADAPTER)
    grants = {}
    evidence = {"synthetic": True, "calibration": {}, "checkpoint": {}}
    measurements = []
    baseline = {}

    def infer(p, key, indices, timeout):
        reply = call(p, dict(id=key, indices=list(indices)), timeout)
        ident = device(reply, p)
        if p not in grants:
            grants[p] = live.Allocation(
                scope,
                p,
                ids[p],
                ownership.digest(reply["isolation"]),
                int(min(summary["started"] + 1335, summary["shade_start"] + 1200)),
                device_sha256=ident,
                capacity_type="on_demand",
            )
        grant = grants[p]
        require(
            ident == grant.device_sha256
            and grant.evidence_sha256 == ownership.digest(reply["isolation"]),
            "Worker changed",
        )
        return reply

    for p, rate in outage.RATES.items():
        row, samples = traffic.calibrate(p, infer, truth, rate, outage.OVERHEAD)
        # Partial cycles have different label mixes. Compare each request to
        # the very same orders on that provider, including both replay reads.
        for start in range(0, traffic.COUNT, traffic.BATCH):
            end = start + traffic.BATCH
            scores = [
                traffic.score(truth, range(start, end), labels[start:end])
                for labels in samples["answers"]
            ]
            baseline[p, start] = min(x for x, _ in scores), max(y for _, y in scores)
        # The generic public Shadeform test does not install this fence.
        # This run independently verifies every fenced child's response.
        info = asdict(row)
        info.update(isolated=True)
        measurements.append(live.DedicatedMeasurement(**info, allocation=grants[p]))
        evidence["calibration"][p] = dict(
            correct=row.correct,
            unsafe=row.unsafe,
            p95_ms=round(row.p95_ms, 3),
            usd_per_1000_correct=round(float(row.per_correct()) * 1000, 8),
            device=row.device,
        )
        progress("isolated", provider=p, correct=row.correct)

    policy = live.Requirements(
        replica.ADAPTER, replica.FIXTURE, 16, 96, 90, 3, 1000, allocations=tuple(grants.values())
    )
    require(all(policy.accepts(m, time.time()) for m in measurements), "Calibration failed")
    pool = PrimaryPool(policy, measurements, registry=registry, limit=8)
    released = []

    def release(p):
        if p not in released:
            require(
                pool.release_provider(p, lambda grant: grant == grants[p] and cuts[p]() is True),
                "Shutdown unconfirmed",
            )
            released.append(p)

    def send(grant, key, indices, remaining):
        p = grant.provider
        require(grants[p] == grant, "Scope changed")
        result = infer(p, key, indices, remaining)
        return live.DedicatedReply(grant, key, result)

    def batch(offset):
        unit = tuple(range(offset, offset + 16))
        key = uuid.uuid4().hex
        start = time.monotonic()
        row, data, order = pool.dispatch(
            key, unit, send, deadline=start + 10, attempt_s=3, verify=traffic.valid, scope=scope
        )
        correct, unsafe = traffic.score(truth, unit, data["answers"])
        minimum, maximum = baseline[row.provider, offset]
        require(correct >= minimum and unsafe <= maximum, "Batch quality regression")
        return dict(
            provider=row.provider,
            order=order,
            correct=correct,
            unsafe=unsafe,
            elapsed_ms=round((time.monotonic() - start) * 1000, 3),
        )

    def interrupt(provider, offset):
        # Stop only the disposable CUDA process. Leave its transport up to
        # deliver the failure to the dispatcher on the next real read.
        require(pool.rank()[0].provider == provider, "Unexpected primary")
        exit_reply = call(provider, {"drill": "terminate"}, 15)
        require(exit_reply.get("exit_code") == -9, "Worker exit unknown")
        replay = batch(offset)
        ranked = [r.provider for r in pool.rank()]
        require(
            ranked
            and replay["order"] == [provider, ranked[0]]
            and replay["provider"] == ranked[0]
            and pool.failures.get(provider) == "Unavailable",
            "No confirmed switch",
        )
        progress("routed", order=replay["order"])
        return replay, ranked, exit_reply["exit_code"]

    def segment(provider, parent, branch):
        grant = grants[provider]
        require(
            provider in [m.provider for m in pool.rank()] and pool.claim.includes(grant),
            "Lost claim",
        )
        cursor = continuation.STEPS if parent else 0
        part = call(
            provider,
            dict(
                drill=continuation.RECIPE,
                step=cursor,
                parent=parent["checkpoint"] if parent else None,
            ),
            50,
        )
        require(
            device(part, provider) == grant.device_sha256
            and ownership.digest(part["isolation"]) == grant.evidence_sha256,
            "Unexpected worker",
        )
        part["provider"] = provider
        outage.verify_step(part, parent, provider, int(parent is not None), training)
        step = cursor + continuation.STEPS
        label = branch + "-" + str(step)
        answers = part.get("held_out")
        require(
            isinstance(answers, list)
            and len(answers) == len(truth) == policy.samples
            and all(x in ("ship", "hold") for x in answers),
            "Missing checkpoint evaluation",
        )
        correct, unsafe = traffic.score(truth, range(policy.samples), answers)
        require(
            correct >= policy.min_correct and unsafe <= policy.max_unsafe,
            "Recovered checkpoint quality below threshold",
        )
        digest = persist(label, part)
        require(reload(label, digest) == part, "Non-durable checkpoint")
        evidence["checkpoint"][branch] = dict(
            cursor=step,
            correct=correct,
            unsafe=unsafe,
            receipt=digest,
            restored=part["restored"],
            sha256=part["checkpoint"]["sha256"],
        )
        return digest

    try:
        evidence.update(deny_cross_scope(pool, scope, registry))
        require(batch(0)["provider"] == "aws", "Primary missing")
        progress("training_primary")
        source = segment("aws", None, "aws")
        write("primary.json", evidence)
        moved, ranked, exit_code = interrupt("aws", 16)
        require(set(ranked) == {"modal", "shadeform"}, "Missing standby")
        evidence.update(first_replay=moved, ranked=ranked, exit_code=exit_code)
        write("first-switch.json", evidence)
        release("aws")
        # Two independent branches exercise both paths once. Each starts with
        # exactly the same verified, durable AWS optimizer state. No shared cursor.
        for p in ranked:
            parent = reload("aws-4", source)
            outage.verify_step(parent, None, "aws", 0, training)
            segment(p, parent, p)
            progress("resumed", provider=p)
        write("continuation.json", evidence)
        # Compare complete matched sets after restoring the serving weights.
        for p in ranked:
            row, _ = traffic.calibrate(p, infer, truth, outage.RATES[p], outage.OVERHEAD)
            prior = evidence["calibration"][p]
            require(
                row.correct >= prior["correct"] and row.unsafe <= prior["unsafe"],
                "Serving regression",
            )
            prior.update(reloaded_correct=row.correct)
        progress("sustained", clients=4)

        def traffic_loop(end):
            items = []
            while time.monotonic() < end:
                items.append(batch(16 * (len(items) % 6)))
            return items

        with ThreadPoolExecutor(max_workers=4) as ex:
            end = time.monotonic() + TRAFFIC_SECONDS
            streams = list(ex.map(traffic_loop, [end] * 4))
        samples = sum(streams, [])
        require(all(streams) and {r["provider"] for r in samples} == set(ranked), "Missing traffic")
        results = {}
        for p in ranked:
            data = [r for r in samples if r["provider"] == p]
            timed = [r["elapsed_ms"] for r in data]
            results[p] = dict(
                batches=len(data),
                orders=16 * len(data),
                correct=sum(r["correct"] for r in data),
                unsafe=sum(r["unsafe"] for r in data),
                p50_ms=traffic.percentile(timed, 0.50),
                p95_ms=traffic.percentile(timed, 0.95),
            )
        evidence["traffic"] = results
        write("requests.json", samples)
        moved, survivors, exit_code = interrupt(ranked[0], 32)
        require(survivors == ranked[1:], "Lost the remaining standby")
        evidence.update(second_replay=moved, second_exit_code=exit_code)
        release(ranked[0])
        require(batch(48)["provider"] == ranked[1], "Surviving replica not available")
        release(ranked[1])
        try:
            batch(64)
        except live.NoCapacity:
            evidence["denied_all_down"] = True
        else:
            raise RuntimeError("Stale route admitted")
    finally:
        for p in ids:
            if p not in released:
                try:
                    release(p)
                except Exception:
                    progress("pending_cleanup", provider=p)
        write("isolation.json", dict(evidence, released=released))
    require(set(released) == set(ids), "Release incomplete")
    for grant in grants.values():
        require(
            not registry.read(ownership.device_key(grant))
            and registry.read(ownership.rental_key(grant))["state"]["S"] == "released",
            "Claim still active",
        )
    return dict(evidence, released=released)
