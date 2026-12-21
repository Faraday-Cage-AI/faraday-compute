"""Read-only checks inside a dedicated synthetic Studio operator, before cutover."""

import concurrent.futures
import http.client
import json
import math
import secrets
import statistics
import sys
import time
from contextlib import closing
from types import SimpleNamespace

CATALOG = "/v1/managed-runs/catalog"
WORKER = "/v1/environments/worker"
REQUESTS = "/v1/inference/requests"
CLIENTS = 6
CYCLES = 10


class Rejected(Exception):
    """Only the check name may leave the host."""


def require(condition, check):
    if not condition:
        raise Rejected(check)


def configuration():
    from faraday_compute.compute_policy import cloud_only
    from faraday_compute.config import Settings
    from faraday_compute.managed_models import ManagedProfile
    from faraday_compute.managed_sagemaker import SageMakerBackend
    from faraday_compute.source_data import encode, sha

    settings = Settings.from_env()
    require(
        cloud_only()
        and settings.database_url
        and settings.managed_profile
        and len(settings.token) >= 32,
        "operator configuration",
    )
    profile = ManagedProfile.model_validate_json(settings.managed_profile.read_bytes())
    require(
        profile.tenant == settings.tenant
        and profile.compute.backend == "aws-sagemaker"
        and profile.compute.aws.synthetic_only
        and profile.max_active_runs == 1,
        "synthetic profile",
    )
    # Verify the real workload identity and storage without requiring provisioning.
    SageMakerBackend(SimpleNamespace(profile=profile, settings=settings)).verify_workload_access()
    return settings.token, sha(encode(profile.model_dump(mode="json")))


def fetch(client, route, token, *, authorized=True):
    headers = {"Authorization": "Bearer " + token} if token else {}
    start = time.perf_counter()
    client.request("GET", route, headers=headers)
    with client.getresponse() as response:
        # HTTPConnection never follows redirects. Never print a response or an exception.
        require(response.status == (200 if authorized else 401), "authorization")
        limit = 1024 * 1024 if authorized else 4096
        body = response.read(limit + 1)
        require(len(body) <= limit, "response limit")
        return json.loads(body) if authorized else None, (time.perf_counter() - start) * 1000


def connect():
    return http.client.HTTPConnection("127.0.0.1", 8080, timeout=6)


def snapshot(data, digest):
    require(
        data.get("available") is True
        and data.get("synthetic_only") is True
        and data.get("customer_uploads") is False
        and data.get("execution") == "aws-sagemaker"
        and data["compute"]["profile_sha256"] == digest
        and data["compute"]["device"] == "gpu",
        "live profile",
    )
    compute = data["compute_allowance"]
    inference = data["inference_allowance"]
    require(compute["active_runs"] == 0 and compute["max_active_runs"] == 1, "idle operator")
    require(inference and inference["enabled"] is True, "inference budget")
    return compute, inference, data["compute_holds"]


def exercise(token, digest):
    with closing(connect()) as client:
        before = snapshot(fetch(client, CATALOG, token)[0], digest)
    bad = secrets.token_hex(32)
    require(bad != token, "invalid credential fixture")
    checks = (
        (CATALOG, "authorized"),
        (CATALOG, "anonymous"),
        (CATALOG, "invalid"),
        ("/v1/session", "anonymous"),
        (WORKER, "authorized"),
        (REQUESTS, "invalid"),
    )

    def worker(offset):
        timings = []
        with closing(connect()) as client:
            for pos in range(CYCLES * len(checks)):
                route, mode = checks[(pos + offset) % len(checks)]
                credential = {"invalid": bad, "anonymous": None, "authorized": token}[mode]
                data, elapsed = fetch(client, route, credential, authorized=mode == "authorized")
                if mode == "authorized":
                    if route == CATALOG:
                        require(snapshot(data, digest) == before, "budget drift")
                    else:
                        require(
                            data.get("running") is True
                            and data.get("accepting") is True
                            and not data["active"]
                            and not data["queued"],
                            "worker readiness",
                        )
                    timings.append(elapsed)
                time.sleep(0.5)
        return timings

    start = time.monotonic()
    with concurrent.futures.ThreadPoolExecutor(CLIENTS) as pool:
        latencies = sorted(ms for samples in pool.map(worker, range(CLIENTS)) for ms in samples)
    with closing(connect()) as client:
        require(snapshot(fetch(client, CATALOG, token)[0], digest) == before, "budget drift")
    return {
        "clients": CLIENTS,
        "measured_seconds": round(time.monotonic() - start, 2),
        "authorized": len(latencies),
        "rejected": CLIENTS * CYCLES * len(checks) - len(latencies),
        "p50_authorized_ms": round(statistics.median(latencies), 2),
        "p95_authorized_ms": round(latencies[math.ceil(0.95 * len(latencies)) - 1], 2),
        "control_plane_checked": True,
        "gpu_workload_tested": False,
    }


def main():
    try:
        token, digest = configuration()
        result = exercise(token, digest)
    except Exception:
        sys.exit("Studio canary failed. Check the workload identity, API and allowances privately.")
    print(json.dumps(result, sort_keys=True))


if __name__ == "__main__":
    main()
