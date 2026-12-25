"""Qualify two refits through real application credentials on a disposable installation.

The operator owns the short-lived device leases, transports and artifact prefix.
This entry point never purchases capacity or promotes a checkpoint.
"""

import base64
import hashlib
import json
import math
import threading
import uuid
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack

from . import (
    gpu,
    isolated_switch,
    raw_worker,
    replica,
    shade_node,
    traffic,
    verify,
)
from . import (
    raw_cases as raw,
)
from . import (
    raw_studio as studio,
)
from .raw_studio import check


def verify_worker(p, space, spec, r):
    proof = r["isolation"]
    device = isolated_switch.process_device(proof)
    if p == "shadeform":
        shade_node.require_isolation(proof)
    check(
        r["gpu"] == traffic.DEVICES[p]
        and r["original"] == replica.ADAPTER
        and r["steps"] == raw_worker.STEPS
        and r["reloaded"] is True,
        "Unverified refit",
    )
    expected = gpu.digest(spec)
    check(
        spec["scope"] == gpu.digest(space)
        and r["manifest"] == expected
        and r["binding"] == gpu.digest([spec["scope"], expected, r["sha"]]),
        "Workspace manifest mismatch",
    )
    check(
        set(r["baseline"]) == set(studio.VIEWS)
        and all(
            len(rows) == raw.TEST_COUNT and set(rows) <= {"ship", "hold"}
            for rows in r["baseline"].values()
        ),
        "Incomplete baseline",
    )
    return device


def qualify(api, settings, *, ws, cases, ready, call, write, progress, revision):
    """Call with one authenticated, dedicated transport per workspace and a private writer."""
    pnames = raw.PROVIDERS
    check(
        set(ws) == set(ready) == set(cases) == set(pnames) and len(set(ws.values())) == 2,
        "Workspace mapping",
    )
    specs = {p: raw.payload(cases[p], ws[p]) for p in pnames}
    devices = {verify_worker(p, ws[p], specs[p], ready[p]) for p in pnames}
    check(
        len(devices) == 2 and len({r["sha"] for r in ready.values()}) == 2,
        "Shared device or checkpoint",
    )
    tokens = {p: [[], []] for p in pnames}

    def store(name, data):
        write(name, json.dumps(data, allow_nan=False).encode())

    def exchange(p, q):
        raw_worker.validate_query(q, ready[p])
        r = call(p, q)
        check(all(r[k] == v for k, v in q.items()), "Mismatched GPU response")
        return r

    def persist(p):
        r = ready[p]
        check(0 < r["parts"] < 40, "chunk count")
        body = bytearray()
        for i in range(r["parts"]):
            chunk = base64.b64decode(
                exchange(p, dict(binding=r["binding"], part=i))["body"], validate=True
            )
            check(0 < len(chunk) <= raw_worker.PART, "chunk")
            body.extend(chunk)
        check(hashlib.sha256(body).hexdigest() == r["sha"], "checkpoint")
        config = json.loads(r["config"])
        check(
            all(config.get(k) == v for k, v in verify.ADAPTER.items())
            and sorted(config.get("target_modules", [])) == ["q_proj", "v_proj"],
            "config",
        )
        write("checkpoint-" + p + "/adapter_model.safetensors", bytes(body))
        write("checkpoint-" + p + "/adapter_config.json", r["config"].encode())
        return len(body)

    def predict(p, view, idx):
        q = dict(binding=ready[p]["binding"], id=uuid.uuid4().hex, view=view, indices=idx)
        r = exchange(p, q)
        check(r["inputs"] == gpu.digest([specs[p]["test"][i][view] for i in idx]), "test binding")
        check(
            math.isfinite(r["ms"])
            and r["ms"] > 0
            and all(type(n) is int and n > 0 for n in r["tokens"]),
            "timing",
        )
        tokens[p][view].extend(r["tokens"])
        return r["answers"], r["tokens"], r["ms"]

    groups = {}
    lanes = {}

    bundle = {"auth": {}, "usage": {}, "timing": {}, "checkpoints": {}, "version": revision}
    peers = {"modal": "shadeform", "shadeform": "modal"}
    with ThreadPoolExecutor(max_workers=2) as pair:
        progress("checkpoints")
        with ExitStack() as routes:
            for p, size in zip(pnames, pair.map(persist, pnames), strict=True):
                bundle["checkpoints"][p] = dict(
                    size=size, sha=ready[p]["sha"], space=gpu.digest(ws[p])
                )
                group = groups[p] = studio.Group(
                    cases[p]["test"], lambda v, idx, p=p: predict(p, v, idx)
                )
                url, env = routes.enter_context(studio.gateway(group))
                lanes[p] = studio.StudioLane(api, settings, ws[p], p, ready[p]["sha"], url, env)
            progress("auth")
            for p in pnames:
                bundle["auth"][p] = lanes[p].challenge(lanes[peers[p]], cases[p]["test"][0]["raw"])
            store("admission.json", bundle)
            for v, view in enumerate(studio.VIEWS):
                progress(view + "-traffic")
                barrier = threading.Barrier(2, timeout=10)

                def one(p, view=view, v=v, barrier=barrier):
                    def update(mode, i):
                        progress(view + "-traffic", provider=p, processed=i)

                    barrier.wait()
                    run = studio.exercise(lanes[p], groups[p], v, progress=update, pace=0.57)
                    run["tokens"] = tokens[p][v]
                    check(len(run["tokens"]) == raw.TEST_COUNT, "usage")
                    store(p + "-" + view + ".json", run)
                    return run

                runs = list(pair.map(one, pnames))
                seconds = min(m["end"] for m in runs) - max(m["start"] for m in runs)
                check(
                    seconds >= 70 and all(len(r["rows"]) == raw.TEST_COUNT for r in runs), "overlap"
                )
                bundle["timing"][view] = seconds
            progress("receipts")
            for p in pnames:
                bundle["usage"][p] = lanes[p].verify(
                    raw.TEST_COUNT * 2, lanes[peers[p]], studio.request_id(0, 0)
                )
    store("result.json", bundle)
    return bundle
