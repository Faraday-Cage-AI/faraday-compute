"""Two concurrent synthetic workspaces with independent devices, checkpoints and scopes."""

import math
import threading
import time
from concurrent.futures import ThreadPoolExecutor

from deploy.aws.cloud import live, ownership
from deploy.qualification import (
    gpu,
    isolated_switch,
    outage,
    paired_orders,
    replica,
    shade_node,
    traffic,
)
from deploy.qualification.isolated_switch import require

SECONDS = 90
WIDTH = paired_orders.WIDTH
COUNT = paired_orders.COUNT


def original_scores(dataset, original):
    """Validate both comparison panels before reserving this worker in the registry."""
    require(
        isinstance(original, dict) and set(original) == set(paired_orders.VIEWS),
        "Missing original comparison",
    )
    scores = {}
    for view, row in original.items():
        require(
            isinstance(row, dict)
            and type(row.get("labels")) is list
            and type(row.get("batch_ms")) is list,
            "Incomplete original comparison",
        )
        scores[view] = paired_orders.recovered_orders.score(dataset, row["labels"], row["batch_ms"])
    return scores


class Workspace:
    def __init__(self, provider, resource, ready, expected, expires, registry):
        self.provider = provider
        self.panels = paired_orders.panels(provider)
        self.fixture = gpu.digest(self.panels)
        self.binding = gpu.digest([provider, self.fixture, expected])
        proof = ready["isolation"]
        device = isolated_switch.process_device(proof)
        if provider == "shadeform":
            shade_node.require_isolation(proof)
        self.identity = dict(
            binding=self.binding,
            checkpoint=expected,
            adapter=replica.ADAPTER,
            fixture=self.fixture,
            gpu=traffic.DEVICES[provider],
            isolation=proof,
        )
        require(
            all(ready[k] == v for k, v in self.identity.items()), "Unexpected GPU or checkpoint"
        )
        self.baseline = original_scores(self.panels["matched"], ready.get("original"))
        self.scope = live.Scope(
            "workspace-" + provider, "orders-" + provider, "budget-" + provider, expected
        )
        self.grant = live.Allocation(
            self.scope,
            provider,
            resource,
            ownership.digest(proof),
            expires,
            device_sha256=device,
            capacity_type="on_demand",
        )
        old = ready["historical"]
        truth = outage.identity()[1]
        require(
            len(old["batch_ms"]) == 6
            and all(live.positive(t) for t in old["batch_ms"])
            and all(x in ("hold", "ship") for x in old["labels"]),
            "Invalid control sample",
        )
        correct, unsafe = traffic.score(truth, range(96), old["labels"])
        self.control = {"correct": correct, "false_ship": unsafe}
        # This policy admits only a synthetic measurement, never an autonomous shipment.
        policy = live.Requirements(
            expected, replica.FIXTURE, WIDTH, 96, 90, 3, 2000, allocations=(self.grant,)
        )
        sample = live.DedicatedMeasurement(
            provider,
            ready["gpu"],
            expected,
            replica.FIXTURE,
            WIDTH,
            96,
            correct,
            unsafe,
            max(old["batch_ms"]),
            sum(old["batch_ms"]) / 1000,
            outage.RATES[provider],
            int(time.time()),
            True,
            allocation=self.grant,
        )
        require(policy.accepts(sample, time.time()), "Control score outside test bounds")
        self.pool = live.ConcurrentPool(policy, [sample], registry=registry, limit=4)

    def verify(self, reply, key, panel, view, positions):
        ids = [self.panels[panel][i]["id"] for i in positions]
        return (
            isinstance(reply, dict)
            and all(reply.get(k) == v for k, v in self.identity.items())
            and reply.get("id") == key
            and reply.get("inputs") == gpu.digest(ids)
            and reply.get("view") == view
            and live.positive(reply.get("ms"))
            and type(reply.get("answers")) is list
            and len(reply["answers"]) == WIDTH
            and all(x in ("ship", "hold") for x in reply["answers"])
        )

    def request(self, call, panel, view, index):
        # IDs deliberately collide across the two workspaces.
        key = gpu.digest([panel, view, index])[:32]
        first = (index * WIDTH) % COUNT
        positions = tuple(range(first, first + WIDTH))

        def send(grant, k, ix, remaining):
            require(grant == self.grant and k == key and ix == positions, "Wrong dispatch")
            q = dict(binding=self.binding, id=k, indices=list(ix), panel=panel, view=view)
            reply = call(self.provider, q, remaining)
            return live.DedicatedReply(grant, k, reply)

        def verify(row, reply, k, ix):
            return row.allocation == self.grant and self.verify(reply, k, panel, view, ix)

        start = time.monotonic()
        _, reply, route = self.pool.dispatch(
            key, positions, send, deadline=start + 12, verify=verify, scope=self.scope
        )
        end = time.monotonic()
        require(route == [self.provider], "Cross-workspace route")
        return dict(
            index=index,
            key=key,
            batch_ms=reply["ms"],
            elapsed_ms=(end - start) * 1000,
            start=start,
            end=end,
            answers=reply["answers"],
            inputs=reply["inputs"],
            binding=self.binding,
        )

    def challenge(self, peer, registry):
        def forbidden(*args):
            raise RuntimeError("Cross-workspace send")

        try:
            self.pool.dispatch(
                "peer",
                range(WIDTH),
                forbidden,
                deadline=time.monotonic() + 1,
                verify=forbidden,
                scope=peer.scope,
            )
        except live.NoCapacity:
            pass
        else:
            raise RuntimeError("Peer accepted")
        return dict(
            peer_blocked=True, **isolated_switch.deny_cross_scope(self.pool, self.scope, registry)
        )


def phase(workspaces, call, panel, view, seconds):
    """Two clients per workspace. Start all four before measuring the shared interval."""
    clock = []
    barrier = threading.Barrier(4, action=lambda: clock.append(time.monotonic()), timeout=15)
    # Give each client an initial request. Claim subsequent indices in sequence so
    # clients finishing at different speeds cannot leave gaps at the deadline.
    cursor = {p: 2 for p in workspaces}
    lock = threading.Lock()
    abort = threading.Event()

    def stream(provider, i):
        ws = workspaces[provider]
        rows = []
        barrier.wait()
        try:
            while not abort.is_set():
                rows.append(ws.request(call, panel, view, i))
                with lock:
                    i = cursor[provider]
                    if i >= COUNT // WIDTH and time.monotonic() >= clock[0] + seconds:
                        break
                    cursor[provider] += 1
        except Exception:
            abort.set()
            raise
        return rows

    with ThreadPoolExecutor(max_workers=4) as ex:
        jobs = {p: [ex.submit(stream, p, i) for i in (0, 1)] for p in workspaces}
        return {
            p: sorted(a.result() + b.result(), key=lambda r: r["index"])
            for p, (a, b) in jobs.items()
        }


def summarize(rows, dataset, binding, panel, view):
    require(len(rows) >= COUNT // WIDTH, "Panel incomplete")
    correct = unsafe = 0
    for i, row in enumerate(rows):
        first = (i * WIDTH) % COUNT
        group = dataset[first : first + WIDTH]
        labels = row["answers"]
        require(
            row["index"] == i
            and row["binding"] == binding
            and row["key"] == gpu.digest([panel, view, i])[:32]
            and row["inputs"] == gpu.digest([r["id"] for r in group])
            and len(labels) == WIDTH
            and all(x in ("ship", "hold") for x in labels)
            and all(live.positive(row[k]) for k in ("batch_ms", "elapsed_ms"))
            and math.isclose((row["end"] - row["start"]) * 1000, row["elapsed_ms"], abs_tol=1e-4),
            "Unbound response",
        )
        c, u = traffic.score([r["answer"] for r in group], range(WIDTH), labels)
        correct += c
        unsafe += u
    ms = [r["elapsed_ms"] for r in rows]
    total = len(rows) * WIDTH
    duration = max(r["end"] for r in rows) - min(r["start"] for r in rows)
    labels = [x for r in rows[: COUNT // WIDTH] for x in r["answers"]]
    unique = paired_orders.recovered_orders.score(
        dataset, labels, [r["batch_ms"] for r in rows[: COUNT // WIDTH]]
    )
    return dict(
        orders=total,
        correct=correct,
        false_ship=unsafe,
        false_hold=total - correct - unsafe,
        seconds=duration,
        orders_per_s=total / duration,
        p50_ms=traffic.percentile(ms, 0.50),
        p95_ms=traffic.percentile(ms, 0.95),
        first_pass=unique,
    )


def run(workspaces, call, registry, progress, write):
    require(set(workspaces) == set(paired_orders.SEEDS), "Missing simultaneous peer")
    a, b = workspaces.values()
    require(
        a.grant.device_sha256 != b.grant.device_sha256
        and a.scope.workspace != b.scope.workspace
        and a.pool.claim.token != b.pool.claim.token
        and a.binding != b.binding,
        "Overlapping tenant",
    )
    checks = {a.provider: a.challenge(b, registry), b.provider: b.challenge(a, registry)}
    result = dict(
        checks=checks,
        control={p: w.control for p, w in workspaces.items()},
        baseline={p: w.baseline for p, w in workspaces.items()},
        phases={},
    )
    for panel, view, seconds in [
        ("matched", "raw", 0),
        ("matched", "balance", 0),
        ("private", "raw", SECONDS),
    ]:
        name = panel + "-" + view
        progress(name)
        records = phase(workspaces, call, panel, view, seconds)
        overlap = min(max(r["end"] for r in x) for x in records.values()) - max(
            min(r["start"] for r in x) for x in records.values()
        )
        shared = min(map(len, records.values()))
        require(overlap >= seconds - 0.1 and overlap > 0, "Missing simultaneous traffic")
        result["phases"][name] = dict(
            overlap=overlap,
            shared_ids=shared,
            results={
                p: summarize(records[p], w.panels[panel], w.binding, panel, view)
                for p, w in workspaces.items()
            },
        )
        write(name + ".json", records)
    return result
