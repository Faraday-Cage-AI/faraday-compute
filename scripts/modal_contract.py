"""Import the cloud release with the real SDK. Never deploy, authenticate or spawn."""

import hashlib
import json
import os
import runpy
import sys
import time
from pathlib import Path
from types import SimpleNamespace


def main():
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
    from deploy.qualification.modal_job import receive

    # Exercise the same import path as the unpacked, network-isolated worker.
    sys.path.insert(0, str(Path("deploy/qualification").resolve()))
    try:
        job = runpy.run_path("deploy/qualification/order_fit_modal.py", run_name="order_contract")
        assert callable(job["evaluate"].remote_gen)
        assert job["LIMIT"] == 750
        argv = sys.argv
        try:
            sys.argv = ["order_fit_modal.py", "--continue-orders"]
            continuation = runpy.run_path(
                "deploy/qualification/order_fit_modal.py", run_name="order_continuation"
            )
            assert continuation["LIMIT"] == 420
            assert callable(continuation["evaluate"].remote_gen)
            sys.argv = ["order_fit_modal.py", "--check-merged"]
            merged = runpy.run_path(
                "deploy/qualification/order_fit_modal.py", run_name="order_merged"
            )
            assert merged["LIMIT"] == 180 and merged["WORKER"] == "order_serving_check.py"
            assert callable(merged["evaluate"].remote_gen)
        finally:
            sys.argv = argv
    finally:
        sys.path.pop(0)
    digest = hashlib.sha256(b"checkpoint").digest()
    assert receive(iter([digest, b"check", b"point"])) == b"checkpoint"
    for parts in ([digest, b"check"], [digest, b"point", b"check"], [digest, b"x" * 262145]):
        try:
            receive(iter(parts))
        except ValueError:
            continue
        raise AssertionError("Damaged transfer accepted")
    runpy.run_path("deploy/modal/probe.py", run_name="probe_contract")
    now = int(time.time())
    cfg = dict(
        job_id="e" * 32,
        profile="synthetic",
        operation="inference",
        sku="A10G",
        region="us-east",
        timeout=180,
        expires=now + 300,
        image="ghcr.io/example/check@sha256:" + "a" * 64,
    )
    os.environ["FARADAY_BATCH"] = json.dumps(cfg)
    worker = runpy.run_path("deploy/modal/batch.py", run_name="batch_contract")
    handle = worker["handle"]
    assert handle({"action": "health"}) == dict(service="faraday-batch", **cfg)
    attempted = []

    class Claims(dict):
        def put(self, k, v, *, skip_if_exists):
            assert skip_if_exists
            if k in self:
                return False
            self[k] = v
            return True

    def record(deadline):
        attempted.append(deadline)
        return SimpleNamespace(object_id="fc-example")

    handle.__globals__.update(calls=Claims(), execute=SimpleNamespace(spawn=record))
    request = dict(
        action="start",
        deadline=now + 160,
        **{k: cfg[k] for k in ("job_id", "profile", "operation", "image", "timeout")},
    )
    for update in (
        dict(job_id="a" * 32),
        dict(image="latest"),
        dict(deadline=now - 1),
        dict(timeout=181),
        dict(profile="different"),
    ):
        try:
            handle(dict(request, **update))
        except ValueError:
            continue
        raise AssertionError("Unexpected dispatch")
    assert not attempted
    assert handle(request) == handle(request) == {"id": "fc-example"}
    assert attempted == [now + 160]


if __name__ == "__main__":
    main()
