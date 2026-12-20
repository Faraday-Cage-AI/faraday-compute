"""Credential-free transport drill, without models, GPU allocations or provider APIs."""

import argparse
import json
import socket
import threading
import time
from contextlib import ExitStack, contextmanager

from deploy.aws.cloud import live
from deploy.qualification import blackout


@contextmanager
def wire(cut, removed, *, control):
    """Use a separate socket for each lane. Drop all replies on disconnected links."""
    client, worker = socket.socketpair()

    def answer():
        with worker, worker.makefile("rb") as stream:
            for message in stream:
                if not control:
                    time.sleep(0.03)
                if cut.is_set():
                    continue
                if control:
                    removed.set()
                elif removed.is_set():
                    raise RuntimeError("Worker already retired")
                worker.sendall(message)

    def request(key, timeout):
        if len(key) != 32:
            raise ValueError("Expected unique correlation ID")
        data = key.encode("ascii") + b"\n"
        client.settimeout(timeout)
        client.sendall(data)
        result = bytearray()
        until = time.monotonic() + timeout
        while len(result) < len(data):
            left = until - time.monotonic()
            if left <= 0:
                raise TimeoutError
            client.settimeout(left)
            chunk = client.recv(len(data) - len(result))
            if not chunk:
                raise live.Unavailable
            result.extend(chunk)
        if result != data:
            raise RuntimeError("Unexpected reply")
        return key

    t = threading.Thread(target=answer, daemon=True)
    t.start()
    try:
        yield request
    finally:
        client.close()
        t.join(2)
        if t.is_alive():
            raise RuntimeError("Did not drain wire")


def exercise(first, seconds, clients=6):
    order = ["aws", "modal", "shadeform"]
    i = order.index(first)
    order = order[i:] + order[:i]
    disabled = {name: threading.Event() for name in order}
    removed = {name: threading.Event() for name in order}
    rows = [
        live.Measurement(
            name, "socket", "echo", "transport", 1, 1, 1, 0, 1, 1, i + 1, int(time.time()), True
        )
        for i, name in enumerate(order)
    ]
    pool = live.ConcurrentPool(
        live.Requirements("echo", "transport", 1, 1, 1, 0, 10, synthetic=True), rows, limit=clients
    )
    with ExitStack() as stack:
        data, control = {}, {}
        for name in order:
            for lane in (data, control):
                lane[name] = stack.enter_context(
                    wire(disabled[name], removed[name], control=lane is control)
                )

        def release(name):
            control[name]("0" * 32, 0.15)
            return removed[name].is_set()

        result = blackout.run(
            pool,
            lambda name, key, batch, timeout: data[name](key, min(0.22, timeout)),
            lambda row, reply, key, batch: reply == key,
            {name: lambda name=name: release(name) for name in order},
            lambda name: disabled[name].set(),
            lambda name: disabled[name].clear(),
            seconds=seconds,
            clients=clients,
            attempt_s=0.3,
            ttl=3,
            drain_s=40,
        )
        if not all(e.is_set() for e in removed.values()) or result["retried"] != 2:
            raise RuntimeError("Missing release or failover evidence")
        return dict(
            kind="socket_fault_injection", gpu_runs=0, live_provider_calls=0, first=first, **result
        )


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("provider", choices=["aws", "modal", "shadeform"])
    parser.add_argument("--seconds", type=int, default=60, choices=range(30, 121))
    a = parser.parse_args()
    print(json.dumps(exercise(a.provider, a.seconds), sort_keys=True))
