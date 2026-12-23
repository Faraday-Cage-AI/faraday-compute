"""Opt-in failover for a synthetic, digest-pinned single-batch ticket.

The signed preview covers the full ordered list, all holds, and one absolute
deadline. A provider never receives another provider's credentials or handle.
"""

import hashlib
import json
import os
import re
import time

from botocore.exceptions import ClientError

from . import capacity, ledger, providers, routing

TERMINAL = {"completed", "failed", "stopped"}


def prepare(work, ticket, options, runtime, left, job_id):
    # Historical inference studies may omit a deadline. Use the longest
    # individually approved worker lifetime unless the release pins a window.
    deadline = ticket.get(
        "deadline_s", work.get("deadline_s", max(r["runtime_s"] for r in runtime.values()))
    )
    if "deadline_s" in work and deadline > work["deadline_s"]:
        raise ValueError("Cannot extend an approved workload deadline")
    if type(deadline) is not int or not 60 <= deadline <= 3600:
        raise ValueError("Invalid failover window")
    ordered = []
    private = {}
    candidates = [o for o in work["options"] if o["id"] in runtime]
    while candidates:
        best = routing.select(dict(work, options=candidates), {"aws", "modal", "shadeform"})[
            "choice"
        ]
        if not best:
            break
        key = best["profile"]
        item, spec = options[key], runtime[key]
        if spec.get("recipe") or spec["runtime_s"] > deadline:
            raise ValueError("Use a matching batch worker and deadline")
        # Same immutable image and baked-in fixture, even across registries.
        if not re.fullmatch(providers.IMAGE, spec["image"]):
            raise ValueError("Pin the batch worker")
        ordered.append(
            dict(
                profile=key,
                provider=item["provider"],
                sku=item["sku"],
                region=item["region"],
                hold_cents=spec["hold_cents"],
                runtime_s=spec["runtime_s"],
                estimate_usd=best["total_usd"],
                hourly_usd=item["hourly_usd"],
                samples=work["samples"],
                correct=best.get("correct", best.get("best_correct")),
                measured_on=item["measured_on"],
                p95_ms=item.get("p95_ms"),
                unsafe=item.get("unsafe"),
                network_isolated=item["isolated"] is True,
            )
        )
        private[key] = dict(spec)
        candidates = [c for c in candidates if c["provider"] != item["provider"]]
    if not ordered or len({s["image"].split("@")[-1] for s in private.values()}) != 1:
        raise ValueError("Worker digests differ")
    held = sum(r["hold_cents"] for r in ordered)
    if held > left:
        return None
    first = ordered[0]
    return dict(
        job_id=job_id,
        workload=work["id"],
        operation=work["operation"],
        provider=first["provider"],
        profile=first["profile"],
        sku=first["sku"],
        region=first["region"],
        hold_cents=held,
        runtime_s=deadline,
        routes=ordered,
        workers=private,
        qualify_all=False,
        capacity_failover=True,
        attempts=[],
        launch_until=ticket["expires"],
    )


def _claim(job, route, now):
    jobs, etag = ledger.load()
    if jobs[job["job_id"]] != job:
        return None
    # One conditional write per attempt, including the very first. Never start
    # a provider just because a concurrent claimant wrote the same state.
    attempt = dict(
        provider=route["provider"],
        profile=route["profile"],
        sku=route["sku"],
        started=now,
        stage="Requesting capacity",
        state="submitting",
    )
    updated = dict(
        job,
        attempts=[*job["attempts"], attempt],
        state="submitting",
        updated=now,
        stage=attempt["stage"],
        handle=None,
        **{k: route[k] for k in ("profile", "sku", "provider", "region")},
    )
    jobs[job["job_id"]] = updated
    ledger.save(jobs, etag)
    return updated


def _worker(job, route):
    return dict(job, **job["workers"][route["profile"]]) | dict(
        stop_at=min(job["stop_at"], job["attempts"][-1]["started"] + route["runtime_s"])
    )


def _record(job, state, stage, now, handle=None):
    attempts = job["attempts"][:-1] + [dict(job["attempts"][-1], stage=stage, state=state)]
    if state == "unavailable":
        attempts[-1].update(allocated=False)
    status = "running" if state == "unavailable" else state
    if state == "unavailable" and len(attempts) == len(job["routes"]):
        status, stage = "failed", "All approved routes unavailable"
    if job.get("cancel") and state in TERMINAL | {"unavailable"}:
        status = "stopped"
    changes = dict(attempts=attempts, updated=now, state=status, stage=stage, handle=handle)
    if status == "completed":
        changes.update(selected_provider=job["provider"], selected_sku=job["sku"])
    saved = ledger.transition(job["job_id"], job, **changes)
    if (
        handle
        and not saved.get("handle")
        and saved["quote"] == job["quote"]
        and len(saved["attempts"]) == len(job["attempts"])
        and saved["attempts"][-1]["profile"] == job["profile"]
        and saved["state"] not in TERMINAL
    ):
        # A poll or cancellation raced a create. Attach its one returned
        # handle to this exact attempt without losing a stop decision.
        return ledger.transition(
            job["job_id"],
            saved,
            handle=handle,
            state="stopping" if saved.get("cancel") else saved["state"],
            updated=now,
        )
    return saved


def _preflight(job, route, policy):
    ticket = policy["tickets"][job["workload"]]
    key = route["profile"]
    if (
        policy["synthetic_only"] is not True
        or route["provider"] not in policy["providers"]
        or ticket.get("capacity_failover") is not True
        or ticket["expires"] != job["launch_until"]
    ):
        return False
    (work,) = [w for w in routing.study() if w["id"] == job["workload"]]
    (item,) = [i for i in work["options"] if i["id"] == key]
    binding = ticket["profiles"][key]
    digest = hashlib.sha256(
        json.dumps(item, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()
    ).hexdigest()
    if (
        binding["evidence"] != digest
        or work["operation"] != job["operation"]
        or binding["operation"] != job["operation"]
        or any(binding[k] != job["workers"][key][k] for k in ("image", "runtime_s", "hold_cents"))
        or any(item[k] != route[k] for k in ("provider", "region", "sku"))
        or routing.select(dict(work, options=[item]), {route["provider"]})["choice"] is None
    ):
        return False
    # Recheck price and availability for the selected alternative immediately
    # before the write. No create has been attempted during preflight.
    details = providers.preflight(
        item, dict(binding, job_id=job["job_id"], expires=ticket["expires"]), {}
    )
    return all(job["workers"][key].get(k) == v for k, v in details.items())


def advance(job, policy):
    """Claim a single eligible worker or observe the existing one. Never retry a create."""
    key = job["job_id"]
    while job["state"] not in TERMINAL:
        now = int(time.time())
        cancel = job.get("cancel") or job["state"] == "stopping" or now >= job["stop_at"]
        attempts = job["attempts"]
        launching = not attempts or attempts[-1]["state"] == "unavailable"
        if not launching:
            route = job["routes"][len(attempts) - 1]
            handle = job.get("handle")
            if not handle and route["provider"] == "aws":
                handle = providers.name(job)
            if not handle:
                return _record(job, "unconfirmed", "Check provider before retrying", now)
            worker = dict(_worker(job, route), handle=handle)
            must_stop = bool(cancel or now >= worker["stop_at"])
            try:
                status = providers.inspect(worker, stop=must_stop)
            except Exception:
                status = "unconfirmed"
            if must_stop and status not in TERMINAL:
                status = "stopping"
            stage = {
                "submitted": "Waiting for capacity",
                "unavailable": "AWS confirmed no capacity",
                "running": "Running",
                "unconfirmed": "Check provider before retrying",
                "stopping": "Stopping",
                "completed": "Batch finished",
                "stopped": "Stopped",
                "failed": "Worker failed",
            }[status]
            saved = _record(job, status, stage, now, handle)
            if (
                status != "unavailable"
                or saved.get("cancel")
                or saved["attempts"][-1]["state"] != "unavailable"
            ):
                return saved
            job = saved
            continue
        if cancel:
            return ledger.transition(key, job, state="stopped", stage="Stopped", updated=now)
        if (
            now >= job["launch_until"]
            or (not attempts and now >= job["dispatch_before"])
            or job["policy"] != os.environ["POLICY_SHA"]
            or len(attempts) >= len(job["routes"])
        ):
            return ledger.transition(
                key, job, state="failed", stage="Approval expired", updated=now
            )
        route = job["routes"][len(attempts)]
        try:
            ok = _preflight(job, route, policy)
        except Exception:
            ok = False
        now = int(time.time())
        if (
            now >= job["launch_until"]
            or now >= job["stop_at"]
            or (not attempts and now >= job["dispatch_before"])
        ):
            return ledger.transition(
                key, job, state="failed", stage="Approval expired", updated=now
            )
        claimed = _claim(job, route, now)
        if claimed is None:
            return ledger.load()[0][key]
        job = claimed
        if not ok or now + route["runtime_s"] > job["stop_at"]:
            job = _record(job, "unavailable", "No matching worker, rate or time window", now)
            continue
        try:
            handle = providers.start(_worker(job, route))
        except ClientError as exc:
            if route["provider"] == "aws" and capacity.rejected(exc):
                job = _record(job, "unavailable", "AWS rejected capacity", now)
                continue
        except Exception:
            pass
        else:
            return _record(job, "running", "Waiting for capacity", now, handle)
        return _record(job, "unconfirmed", "Check provider before retrying", now)
    return job
