"""Private, single-workspace execution. Only a release can define a paid recipe."""

import hashlib
import json
import math
import os
import re
import time
from contextlib import closing
from functools import cache

from botocore.exceptions import ClientError

from . import fleet, ledger, lora, portable, providers, routing
from .access import aws

ID = r"[a-zA-Z0-9_.-]{1,96}"
TERMINAL = {"failed", "completed", "stopped"}
PUBLIC = (
    "job_id",
    "operation",
    "workload",
    "profile",
    "provider",
    "region",
    "sku",
    "hold_cents",
    "created",
    "stop_at",
    "state",
    "updated",
)
ACTIONS = {
    "list_jobs": (),
    "preview_job": ("workload",),
    "submit_job": ("workload", "quote"),
    "get_job": ("job_id",),
    "stop_job": ("job_id",),
}


def fingerprint(data):
    return hashlib.sha256(
        json.dumps(data, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()
    ).hexdigest()


@cache
def policy():
    digest = os.environ["POLICY_SHA"]
    if not digest:
        return {"limit_cents": 0, "tickets": {}, "providers": []}
    response = aws("s3").get_object(
        Bucket=os.environ["POLICY_BUCKET"], Key=f"studio-cloud/policies/{digest}.json"
    )
    with closing(response["Body"]) as stream:
        raw = stream.read(131073)
    if len(raw) > 131072 or hashlib.sha256(raw).hexdigest() != digest:
        raise ValueError("Invalid release")
    data = json.loads(raw)
    if (
        data["synthetic_only"] is not True
        or type(data["limit_cents"]) is not int
        or data["limit_cents"] < 0
        or not isinstance(data["tickets"], dict)
    ):
        raise ValueError("Invalid policy")
    return data


def valid(action, args):
    if not isinstance(action, str) or action not in ACTIONS or not isinstance(args, dict):
        return False
    patterns = {"workload": ID, "quote": "[a-f0-9]{64}", "job_id": "[a-f0-9]{32}"}
    return set(args) == set(ACTIONS[action]) and all(
        isinstance(value, str) and re.fullmatch(patterns[key], value) for key, value in args.items()
    )


def public(job):
    result = {key: job[key] for key in PUBLIC}
    for field in (
        "stage",
        "cancel",
        "selected_sku",
        "billable_seconds",
        "compute_usd",
        "result",
        "capacity",
        "attempts",
        "routes",
        "qualify_all",
        "capacity_failover",
        "selected_provider",
        "reconciliation",
    ):
        if field in job:
            result[field] = job[field]
    return result


def request_stop(job, now):
    """Persist a stop before contacting the provider, even if a poll wins the first CAS."""
    for _ in range(3):
        if job["state"] in TERMINAL or job.get("cancel"):
            return job
        if job["state"] == "queued":
            job = ledger.transition(
                job["job_id"], job, state="stopped", stage="Cancelled before launch", updated=now
            )
        else:
            job = ledger.transition(
                job["job_id"],
                job,
                cancel=True,
                state="stopping",
                updated=now,
                stage="Stop requested",
            )
    if job["state"] not in TERMINAL and not job.get("cancel"):
        raise ledger.Conflict
    return job


def inspect(job, stop=False):
    now = int(time.time())
    if stop or now >= job["stop_at"] or job["state"] == "stopping":
        job = request_stop(job, now)
    if job["state"] in TERMINAL:
        return public(job)
    if job.get("capacity_failover") is True:
        return public(portable.advance(job, policy()))
    if job.get("recipe") == fleet.WORK:
        if stop:
            return public(job)
        return public(fleet.advance(job))
    if job["state"] == "queued":
        if now >= job["dispatch_before"]:
            job = ledger.transition(
                job["job_id"], job, state="stopped", stage="Cancelled before launch", updated=now
            )
        return public(job)
    if not job.get("handle"):
        # Never retry a create on the strength of a lost acknowledgment.
        return dict(public(job), state="unconfirmed" if now - job["created"] > 30 else job["state"])
    updates = {}
    cancel = job.get("cancel") is True or job["state"] == "stopping"
    try:
        if job.get("recipe") == lora.WORKLOAD:
            state, updates = lora.inspect(job, cancel)
        else:
            state = providers.inspect(job, stop=cancel)
    except Exception:
        state = "unconfirmed"
    if cancel and state not in TERMINAL:
        if state == "unconfirmed":
            updates["stage"] = "Stop pending · provider unavailable"
        else:
            state = "stopping"
            updates["stage"] = "Awaiting provider shutdown"
    changed = state != job["state"] or any(job.get(k) != v for k, v in updates.items())
    if cancel and state in TERMINAL and "stage" not in updates:
        updates["stage"] = "Provider confirmed " + state
        changed = True
    if changed:
        job = ledger.transition(job["job_id"], job, state=state, updated=now, **updates)
    return public(job)


def bind(work, item, binding):
    """Validate the budget envelope independently of the expected-cost ranking."""
    seconds = binding["runtime_s"]
    hold = binding["hold_cents"]
    if (
        binding["operation"] != work["operation"]
        or binding["evidence"] != fingerprint(item)
        or type(seconds) is not int
        or not 60 <= seconds <= 3600
        or type(hold) is not int
        or hold <= 0
        or not re.fullmatch(ID, item["id"])
    ):
        raise ValueError("Recipe mismatch")
    if item["seconds"] + item["overhead_s"] > seconds:
        raise ValueError("Short allocation")
    if work["operation"] == "train" and (
        seconds > work["deadline_s"]
        or not work["min_correct"] <= item["best_correct"] <= work["samples"]
    ):
        raise ValueError("Below training floor")
    # Minimum reserve includes a shutdown allowance and any longer observed
    # non-serving interval. This is an admission limit, not a provider invoice.
    upper = dict(item, seconds=seconds, overhead_s=max(180, item["overhead_s"]))
    bound, _ = routing.price(work, upper, 1, 0)
    if hold < math.ceil(bound * 100):
        raise ValueError("Insufficient reservation")


def preview(workload, jobs, now):
    if workload == fleet.WORK:
        cfg = policy()
        return fleet.preview(
            cfg.get("fleet"), jobs, cfg["limit_cents"] - ledger.committed(jobs), now, fingerprint
        )
    matches = [w for w in routing.study() if w["id"] == workload]
    if len(matches) != 1:
        return {"error": "Unknown workload"}, None
    work = matches[0]
    config = policy()
    left = config["limit_cents"] - ledger.committed(jobs)
    ticket = config["tickets"].get(workload)
    report = dict(
        workload=workload,
        operation=work["operation"],
        label=work["label"],
        available_cents=max(0, left),
        launch_enabled=False,
        synthetic_only=True,
        excluded=[],
        choice=None,
    )
    # Keep historical evidence available even when the workspace is unfunded.
    # Estimates can never authorize a launch.
    report["estimate"] = routing.select(work, {"aws"})["choice"]
    if any(
        j["state"] in ("unconfirmed", "submitting", "stopping")
        or (j.get("cancel") and j["state"] not in TERMINAL)
        for j in jobs.values()
    ):
        return dict(report, reason="Reconcile the pending submission first"), None
    if sum(j["state"] not in TERMINAL for j in jobs.values()) >= 2:
        return dict(report, reason="Two jobs are already active"), None
    if left <= 0:
        return dict(report, reason="No GPU budget assigned"), None
    if not ticket or type(ticket["expires"]) is not int or ticket["expires"] <= now:
        return dict(report, reason="No current job approval"), None
    if not re.fullmatch(ID, ticket["serial"]):
        raise ValueError("Invalid serial")
    job_id = fingerprint([workload, ticket["serial"]])[:32]
    if job_id in jobs:
        return dict(report, reason="Already submitted", job=public(jobs[job_id])), None
    if len(jobs) >= ledger.MAX_JOBS:
        return dict(report, reason="Reconcile the ledger"), None
    options = {}
    runtime = {}
    cache = {}
    for item in work["options"]:
        if not isinstance(item, dict) or not isinstance(item.get("id"), str):
            report["excluded"].append(dict(profile="Unknown profile", reason="Incomplete evidence"))
            continue
        key = item["id"]
        if key in options:
            raise ValueError("Duplicate profile")
        options[key] = item
        binding = ticket["profiles"].get(key)
        rejection = "Missing approved worker"
        if binding and item.get("provider") in config["providers"]:
            rejection = "Evidence, worker or budget mismatch"
            try:
                bind(work, item, binding)
                if binding["hold_cents"] > left:
                    rejection = "Over available budget"
                elif excluded := routing.select(dict(work, options=[item]), {item["provider"]})[
                    "rejected"
                ]:
                    # Eliminate mismatched measurements before checking live capacity.
                    rejection = excluded[0]["reason"]
                else:
                    rejection = "Provider check failed"
                    details = providers.preflight(
                        item, dict(binding, job_id=job_id, expires=ticket["expires"]), cache
                    )
                    runtime[key] = dict(
                        details,
                        image=binding["image"],
                        runtime_s=binding["runtime_s"],
                        hold_cents=binding["hold_cents"],
                    )
                    continue
            except Exception:
                pass
        report["excluded"].append(dict(profile=key, reason=rejection))
    eligible = dict(work, options=[options[k] for k in runtime])
    selection = routing.select(eligible, {"aws", "modal", "shadeform"})
    report["excluded"].extend(
        dict(profile=r["id"], reason=r["reason"]) for r in selection["rejected"]
    )
    choice = selection["choice"]
    if not choice:
        return dict(report, reason="No qualified provider within budget"), None
    profile = choice["profile"]
    spec = runtime[profile]
    plan = dict(
        job_id=job_id,
        workload=workload,
        operation=work["operation"],
        profile=profile,
        provider=choice["provider"],
        sku=choice["sku"],
        region=choice["region"],
        **spec,
    )
    if type(ticket.get("capacity_failover", False)) is not bool:
        raise ValueError("Invalid routing mode")
    if ticket.get("capacity_failover"):
        plan = portable.prepare(work, ticket, options, runtime, left, job_id)
        if not plan:
            return dict(report, reason="Insufficient budget for the approved routes"), None
        spec = plan
        report.update(routes=plan["routes"], capacity_failover=True, qualify_all=False)
    if plan.get("recipe") == lora.WORKLOAD:
        plan["capacity"] = lora.capacity(plan, options, runtime, work)
        report["capacity"] = plan["capacity"]
    expires = min(ticket["expires"], (now // 300 + 1) * 300)
    quote = fingerprint([plan, work, ticket, expires, os.environ["POLICY_SHA"]])
    return dict(
        report,
        choice=choice,
        quote=quote,
        expires=expires,
        hold_cents=spec["hold_cents"],
        runtime_s=spec["runtime_s"],
        launch_enabled=True,
        job_id=job_id,
    ), plan


def submit(args, jobs, etag, now):
    # Retries, including after a release, can retrieve their original receipt.
    for job in jobs.values():
        if job["quote"] == args["quote"] and job["workload"] == args["workload"]:
            return {"job": public(job), "replayed": True}
    result, plan = preview(args["workload"], jobs, now)
    if plan is None or args["quote"] != result["quote"] or time.time() >= result["expires"]:
        return {"error": "Quote changed or expired. Preview again."}
    job_id = plan["job_id"]
    job = dict(
        plan,
        quote=args["quote"],
        created=now,
        updated=now,
        state="submitting",
        handle=providers.name(plan) if plan["provider"] == "aws" else None,
        stop_at=now + plan["runtime_s"],
    )
    if plan.get("recipe") == fleet.WORK or plan.get("capacity_failover"):
        job.update(
            state="queued", policy=os.environ["POLICY_SHA"], dispatch_before=result["expires"]
        )
    if plan.get("recipe") == lora.WORKLOAD:
        job.update(
            state="queued", dispatch_before=result["expires"], policy=os.environ["POLICY_SHA"]
        )
    # Persist the ticket and full hold together before contacting the provider.
    jobs[job_id] = job
    ledger.save(jobs, etag)
    saved = dispatch(job) if job["state"] == "queued" else start(job)
    return {"job": public(saved), "replayed": False}


def dispatch(job):
    """The request and scheduled recovery compete for the same single-use claim."""
    jobs, etag = ledger.load()
    key = job["job_id"]
    if jobs[key] != job or job["state"] != "queued":
        return jobs[key]
    now = int(time.time())
    if job["policy"] != os.environ["POLICY_SHA"] or now >= job["dispatch_before"]:
        return ledger.transition(key, job, state="stopped", stage="Approval expired", updated=now)
    if job.get("capacity_failover"):
        return portable.advance(job, policy())
    if job.get("recipe") == fleet.WORK:
        return fleet.advance(job)
    claimed = dict(job, state="submitting", updated=now)
    jobs[key] = claimed
    try:
        ledger.save(jobs, etag)
    except ledger.Conflict:
        return ledger.load()[0][key]
    return start(claimed)


def start(job):
    # A lost response is reconciled by the stable SageMaker job name. Never create twice.
    changes = {"state": "unconfirmed"}
    try:
        handle = providers.start(job)
    except ClientError as exc:
        code = exc.response.get("Error", {}).get("Code")
        if job.get("recipe") and code in (
            "AccessDeniedException",
            "ValidationException",
            "ResourceLimitExceeded",
        ):
            changes = dict(state="failed", stage="AWS rejected launch · " + code)
    except Exception:
        pass
    else:
        changes = dict(state="submitted", handle=handle)
    saved = ledger.transition(job["job_id"], job, updated=int(time.time()), **changes)
    # Stop may have won while a create was in flight. Keep its intent and attach only
    # the handle from this original, single-use claim so the next sweep can stop it.
    if (
        saved.get("cancel")
        and not saved.get("handle")
        and saved["state"] not in TERMINAL
        and changes.get("handle")
        and saved["quote"] == job["quote"]
    ):
        saved = ledger.transition(
            job["job_id"],
            saved,
            handle=changes["handle"],
            state="stopping",
            updated=int(time.time()),
        )
    return saved


def sweep(jobs, etag, now):
    """Monitor existing jobs before attempting a separately preapproved ticket."""
    active = [j for j in jobs.values() if j["state"] not in TERMINAL]
    if active:
        for job in sorted(active, key=lambda j: j["stop_at"])[:2]:
            if job["state"] == "queued":
                dispatch(job)
            else:
                inspect(job)
        return dict(active=len(active))
    config = policy()
    if config["limit_cents"] <= ledger.committed(jobs):
        return dict(active=0)
    candidates = [
        k
        for k, t in config["tickets"].items()
        if t.get("auto_submit") is True
        and t["expires"] > now
        and fingerprint([k, t["serial"]])[:32] not in jobs
    ]
    if not candidates:
        return dict(active=0)
    # Give each approved workload a turn even if the previous one lacks capacity.
    workload = sorted(candidates)[(now // 120) % len(candidates)]
    result, _ = preview(workload, jobs, now)
    if result.get("launch_enabled") is not True:
        return dict(active=0, waiting=True)
    return submit(dict(workload=workload, quote=result["quote"]), jobs, etag, int(time.time()))


def run(action, args):
    jobs, etag = ledger.load()
    now = int(time.time())
    if action == "sweep":
        return sweep(jobs, etag, now)
    if action == "list_jobs":
        config = policy()
        held = ledger.committed(jobs)
        remaining = max(0, config["limit_cents"] - held)
        approved = []
        if config.get("fleet") and preview(fleet.WORK, jobs, now)[0].get("launch_enabled"):
            approved.append(fleet.WORK)
        for work in routing.study():
            ticket = config["tickets"].get(work["id"])
            if (
                ticket
                and ticket["expires"] > now
                and fingerprint([work["id"], ticket["serial"]])[:32] not in jobs
                and remaining
            ):
                approved.append(work["id"])
        return dict(
            limit_cents=config["limit_cents"],
            held_cents=held,
            available_cents=remaining,
            previewable=approved,
            fleet_review=fleet.WORK if config.get("fleet") else None,
            synthetic_only=True,
            jobs=[public(j) for j in sorted(jobs.values(), key=lambda j: -j["created"])],
        )
    if action == "preview_job":
        return preview(args["workload"], jobs, now)[0]
    if action == "submit_job":
        return submit(args, jobs, etag, now)
    job = jobs.get(args["job_id"])
    if not job:
        return {"error": "Job not found"}
    return {"job": inspect(job, action == "stop_job")}


def handler(event, context):
    try:
        action = event["action"]
        args = event["arguments"]
        if set(event) != {"action", "arguments"} or not (
            (action == "sweep" and args == {}) or valid(action, args)
        ):
            return {"error": "Invalid request"}
        return run(action, args)
    except ledger.Conflict:
        return {"error": "Workspace changed. Check jobs before retrying."}
    except Exception:
        # Do not log credentials, provider HTTP bodies or user data.
        print(json.dumps({"event": "execution_unavailable"}))
        return {"error": "Unavailable. Check jobs before retrying."}
