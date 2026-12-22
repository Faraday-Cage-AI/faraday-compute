"""Two independent test controllers, real sockets, and an in-memory ownership table.

No provider credentials, hardware, customer data or external network connections.
"""

import argparse
import hashlib
import json
import threading
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack
from functools import partial
from unittest.mock import Mock

from deploy.aws.cloud import live, ownership
from deploy.qualification import blackout, socket_drill

PROVIDERS = ("aws", "modal", "shadeform")


class SharedTable:
    """Atomic conditional writes shared by independent controller clients."""

    def __init__(self):
        self.lock = threading.Lock()
        self.state = {}

    def read(self, TableName, Key, ConsistentRead):
        assert ConsistentRead
        with self.lock:
            return {"Item": self.state.get(Key["pk"]["S"])}

    def transact(self, TransactItems, **kwargs):
        with self.lock:
            next_state = dict(self.state)
            for change in TransactItems:
                if "Put" in change:
                    op = change["Put"]
                    key = op["Item"]["pk"]["S"]
                    assert op["ConditionExpression"] == "attribute_not_exists(pk)"
                    if key in next_state:
                        raise RuntimeError("Already claimed")
                    next_state[key] = op["Item"]
                else:
                    op = change.get("Update") or change["Delete"]
                    key = op["Key"]["pk"]["S"]
                    values = op["ExpressionAttributeValues"]
                    prior = next_state[key]
                    assert (
                        op["ConditionExpression"]
                        == "#state = :active AND #claim = :claim AND binding = :binding"
                    )
                    if (
                        prior["claim"] != values[":claim"]
                        or prior["binding"] != values[":binding"]
                        or prior["state"] != values[":active"]
                    ):
                        raise RuntimeError("Stale release")
                    if "Update" in change:
                        assert op["UpdateExpression"] == "SET #state = :released"
                        next_state[key] = {**prior, "state": values[":released"]}
                    else:
                        del next_state[key]
            self.state = next_state

    def registry(self):
        client = Mock()
        client.meta.region_name = "us-east-1"
        reg = ownership.Registry(
            client, "arn:aws:dynamodb:us-east-1:000000000000:table/faraday-gpu-owners"
        )
        reg.db.get_item.side_effect = self.read
        reg.db.transact_write_items.side_effect = self.transact
        return reg


def controller(workspace, order, table, namespace, start, seconds):
    scope = live.Scope(workspace, "orders", "pilot", hashlib.sha256(workspace.encode()).hexdigest())
    now = int(time.time())
    rows = []
    disabled = {}
    removed = {}
    seen = set()

    with ExitStack() as stack:
        peers = {}
        controls = {}
        for price, name in enumerate(order, 1):
            label = f"{workspace}-{name}"
            grant = live.Allocation(
                scope,
                name,
                label,
                "f" * 64,
                now + 600,
                device_sha256=hashlib.sha256(label.encode()).hexdigest(),
                capacity_type="on_demand",
            )
            rows.append(
                live.DedicatedMeasurement(
                    name,
                    "socket",
                    "echo",
                    "transport",
                    1,
                    1,
                    1,
                    0,
                    1,
                    1,
                    price,
                    now,
                    True,
                    allocation=grant,
                )
            )
            disabled[name] = threading.Event()
            removed[name] = threading.Event()
            for lane in (peers, controls):
                wire = stack.enter_context(
                    socket_drill.wire(disabled[name], removed[name], control=lane is controls)
                )
                lane[name] = grant, wire

        policy = live.Requirements(
            "echo", "transport", 1, 1, 1, 0, 10, allocations=tuple(row.allocation for row in rows)
        )
        pool = live.ConcurrentPool(policy, rows, registry=table.registry(), limit=6)

        def send(grant, key, indices, timeout):
            peer, wire = peers[grant.provider]
            if peer != grant or indices != (0,):
                raise live.BadReply("Incorrect admission")
            return live.DedicatedReply(peer, wire(key, min(0.35, timeout)), peer.scope)

        def verify(row, value, key, indices):
            if value != scope or row.allocation.scope != scope:
                raise live.BadReply("Cross-workspace response")
            # The pool serializes each provider, but different providers can reply together.
            with seen_lock:
                seen.add(key)
            return True

        def release(name, grant):
            peer, wire = controls[name]
            if peer != grant:
                raise RuntimeError("Incorrect cleanup target")
            wire("0" * 32, 0.2)
            return removed[name].is_set()

        seen_lock = threading.Lock()
        start.wait(timeout=10)
        result = blackout.run(
            pool,
            send,
            verify,
            {name: partial(release, name) for name in order},
            lambda name: disabled[name].set(),
            lambda name: disabled[name].clear(),
            seconds=seconds,
            clients=6,
            attempt_s=0.5,
            ttl=4,
            drain_s=45,
            scope=scope,
            request_namespace=namespace,
        )
        if (
            not all(event.is_set() for event in removed.values())
            or result["retried"] != 2
            or result["completed"] != len(seen)
            or [step["removed"] for step in result["phases"]] != list(order)
        ):
            raise RuntimeError("Missing scoped failover or cleanup evidence")
        return result, seen


def exercise(first, *, seconds=60):
    i = PROVIDERS.index(first)
    order = PROVIDERS[i:] + PROVIDERS[:i]
    table = SharedTable()
    namespace = uuid.uuid4()
    start = threading.Barrier(2)
    with ThreadPoolExecutor(max_workers=2) as workers:
        futures = [
            workers.submit(controller, name, sequence, table, namespace, start, seconds)
            for name, sequence in (("red", order), ("blue", order[1:] + order[:1]))
        ]
        (red, a), (blue, b) = (task.result() for task in futures)
    shared = len(a.intersection(b))
    if shared < 6:
        raise RuntimeError("Missing colliding IDs")
    if len(table.state) != 6 or any(
        not key.startswith("rental#") or item["state"] != {"S": "released"}
        for key, item in table.state.items()
    ):
        raise RuntimeError("Ownership was not released")
    return dict(
        kind="scoped_socket_fault_injection",
        first=first,
        gpu_runs=0,
        live_provider_calls=0,
        shared_request_ids=shared,
        released_rentals=len(table.state),
        workspaces={"red": red, "blue": blue},
    )


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("first", choices=PROVIDERS)
    args = parser.parse_args()
    print(json.dumps(exercise(args.first), sort_keys=True))
