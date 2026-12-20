"""Measure local admission, settlement and budget reads on disposable synthetic receipts.

Run with uv run python scripts/benchmark_budget.py. No HTTP or model calls.
"""

import json
import statistics
import tempfile
from decimal import Decimal
from pathlib import Path
from random import Random
from time import perf_counter
from uuid import UUID, uuid4

from faraday_compute import workspace_budget
from faraday_compute.config import Settings
from faraday_compute.inference import InferenceService
from faraday_compute.inference_budget import InferenceBudget
from faraday_compute.inference_credentials import InferenceCredentialSpec
from faraday_compute.inference_models import ChatRequest, InferenceEndpoint


def setup(service, n):
    workspace_budget.save(
        service.store,
        workspace_budget.Change(
            expected_revision=0,
            limit_usd="100000",
            storage_reserve_usd="0",
            reset_day=1,
            projects=[dict(project="pilot", limit_usd="20000")],
        ),
        "fixture",
    )
    service.budgets.create(
        InferenceBudget(
            name="pilot-budget",
            project="pilot",
            max_usd="10000",
            reserve_per_request_usd=".01",
            max_concurrency=4,
            approval_ref="synthetic receipts",
        )
    )
    endpoint = InferenceEndpoint(
        name="current",
        budget="pilot-budget",
        provider="custom",
        model="synthetic",
        base_url="http://127.0.0.1:9999/v1",
        model_revision="fixture",
        api_key_env="BUDGET_FIXTURE",
        data_policy_ref="Synthetic only",
        limits={"max_requests": 10000, "max_concurrency": 8},
    )
    registered = service.register(endpoint)
    for i in range((n + 8999) // 9000):
        service.register(endpoint.model_copy(update={"name": f"earlier-{i}"}))
    client = service.credentials.issue(
        InferenceCredentialSpec(
            request_id=uuid4(),
            name="workload",
            project="pilot",
            models=[
                dict(
                    endpoint=endpoint.name,
                    digest=registered["digest"],
                    budget_digest=registered["budget"]["digest"],
                )
            ],
            approval_ref="Synthetic receipts",
            max_usd="10000",
            max_requests=10000,
            requests_per_minute=500,
        ),
        "local",
    )["id"]
    return endpoint, client


def seed(store, n):
    """Same shared budget across previous endpoints. Leave every fourth receipt on hold."""
    rng = Random(19)
    ids = [str(UUID(int=rng.getrandbits(128))) for _ in range(n)]
    ts = workspace_budget.utc_now().isoformat()
    body = json.dumps({"padding": "x" * 675})
    with store.connection() as db:
        db.execute("BEGIN IMMEDIATE")
        db.executemany(
            "INSERT INTO inference_requests VALUES (?,?,'completed',?)",
            ((rid, f"earlier-{i // 9000}", body) for i, rid in enumerate(ids)),
        )
        db.executemany(
            "INSERT INTO inference_budget_reservations "
            "(request_id,budget,reserved_micro,held_micro,charge_micro) "
            "VALUES (?, 'pilot-budget',10000,?,?)",
            ((rid, 0 if i % 4 else 10000, 800 if i % 4 else None) for i, rid in enumerate(ids)),
        )
        db.executemany(
            "INSERT INTO inference_budget_events (request_id,budget,at,action,detail) "
            "VALUES(?,'pilot-budget',?,'charge_reconciled','{}')",
            ((rid, ts) for i, rid in enumerate(ids) if i % 4),
        )


def describe(samples):
    return {
        "p50_ms": round(statistics.median(samples), 3),
        "p95_ms": round(statistics.quantiles(samples, n=20, method="inclusive")[18], 3),
    }


def measure(service, n):
    endpoint, client = setup(service, n)
    seed(service.store, n)
    request = ChatRequest(model=endpoint.name, messages=[dict(role="user", content="test")])
    admit, settle, read = [], [], []
    for k in range(25):
        rid = str(uuid4())
        t0 = perf_counter()
        service._reserve(endpoint, rid, 128, application=client, request=request)
        t1 = perf_counter()
        service._settle(rid, Decimal(".00045"), status="completed")
        t2 = perf_counter()
        info = workspace_budget.read(service.store)
        t3 = perf_counter()
        if k >= 4:
            admit.append((t1 - t0) * 1000)
            settle.append((t2 - t1) * 1000)
            read.append((t3 - t2) * 1000)
        holds = (n + 3) // 4
        assert Decimal(info["held_usd"]) == Decimal(holds + k + 1) / 100
        assert Decimal(info["recorded_usd"]) == Decimal(n - holds) * 8 / 10000
    shared = service.budgets.get("pilot-budget")
    assert shared["held_usd"] == info["held_usd"]
    assert shared["recorded_charges_usd"] == info["recorded_usd"]
    assert service.credentials.get(client)["used"] == 25
    return dict(
        history=n,
        samples=len(admit),
        admission=describe(admit),
        settlement=describe(settle),
        balance=describe(read),
    )


if __name__ == "__main__":
    for n in (0, 1000, 10000, 50000):
        with tempfile.TemporaryDirectory() as temp:
            config = Settings(data_dir=Path(temp), token=uuid4().hex, context="test-cluster")
            service = InferenceService(config)
            try:
                print(json.dumps(measure(service, n)), flush=True)
            finally:
                service.close()
