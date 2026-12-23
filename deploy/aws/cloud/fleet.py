"""One reviewed synthetic recipe across independent provider controllers.

A single parent reservation covers every authorized route. Each attempt is claimed
before any provider write. A lost acknowledgement never authorizes another rental.
"""

import hashlib
import json
import os
import time
from contextlib import closing

from botocore.exceptions import ClientError

from deploy.qualification import gpu, verify

from . import capacity, ledger, lora, routing
from .access import aws

WORK = "qwen3-4b-lora-routed-v1"
FLOORS = {"aws": 95, "modal": 110, "shadeform": 125}
LIMITS = {"aws": 900, "modal": 1100, "shadeform": 960}
DEVICES = {"modal": "NVIDIA L4", "shadeform": "NVIDIA L40S"}
FINISHED = {"completed", "failed", "stopped"}
LABEL = "Qwen3-4B LoRA · train, reload and score 96 synthetic orders"


def rank(cfg, today=None):
    """Only compare matching, recently verified train + reload + inference runs."""
    study = cfg["study"]
    if (
        study["id"] != WORK
        or study["operation"] != "train"
        or study["samples"] != 96
        or type(study["deadline_s"]) is not int
        or study["deadline_s"] <= 0
        or not 90 <= study["min_correct"] <= 96
        or not 0 <= study["max_unsafe"] <= 3
        or type(cfg["qualify_all"]) is not bool
    ):
        raise ValueError("Invalid study")
    routes = []
    for item in study["options"]:
        p = item["provider"]
        if p not in FLOORS or item["worker_sha"] != os.environ["LORA_WORKER"]:
            raise ValueError("Unknown recipe")
        if item["test_sha"] != gpu.digest(gpu.split("balance")[2]) or item[
            "training_sha"
        ] != gpu.digest(gpu.split("balance")[0]):
            raise ValueError("Mismatched splits")
        if (
            LIMITS[p] > study["deadline_s"]
            or not study["min_correct"] <= item["best_correct"] <= 96
            or not 0 <= item["unsafe"] <= study["max_unsafe"]
            or not 0 < item["p95_ms"] <= study["max_p95_ms"]
        ):
            continue
        if p == "aws":
            if item["sku"] not in lora.DEVICES or item["region"] != os.environ["AWS_REGION"]:
                raise ValueError("Invalid AWS GPU")
        elif p == "modal":
            if (item["sku"], item["region"]) != ("L4", "auto"):
                raise ValueError("Invalid Modal GPU")
        elif (item["sku"], item["region"]) != ("L40S", "desmoines-usa-1"):
            raise ValueError("Invalid Shadeform GPU")
        selected = routing.select(
            dict(study, options=[item]), {p}, today=today, public_fixture=True
        )["choice"]
        if selected is None:
            continue
        upper, _ = routing.price(study, dict(item, seconds=LIMITS[p], overhead_s=180), 1, 0)
        if upper * 100 > FLOORS[p] or (p == "shadeform" and item["hourly_usd"] > 1.5):
            raise ValueError("Insufficient hold")
        routes.append(
            dict(
                provider=p,
                sku=item["sku"],
                region=item["region"],
                profile=item["id"],
                estimate_usd=selected["total_usd"],
                hourly_usd=item["hourly_usd"],
                correct=item["best_correct"],
                unsafe=item["unsafe"],
                p95_ms=item["p95_ms"],
                measured_on=item["measured_on"],
                network_isolated=item["isolated"] is True,
                hold_cents=FLOORS[p],
                runtime_s=LIMITS[p],
            )
        )
    if len({r["profile"] for r in routes}) != len(routes):
        raise ValueError("Duplicate profile")
    # A provider may receive only one rental. Pick its cheapest measured SKU.
    ordered = {}
    for r in sorted(routes, key=lambda t: (t["estimate_usd"], t["profile"])):
        ordered.setdefault(r["provider"], r)
    return list(ordered.values())


def required_seconds(route):
    return route["runtime_s"] + (0 if route["provider"] == "aws" else 45)


def forecast(routes, deadline):
    """Normal automatic routing if one provider declines before allocation.

    This read-only calculation uses benchmark eligibility, never inventory or
    deployment permission. The second window includes one scheduler interval.
    """

    def eligible(delay, unavailable=None):
        return [
            r["provider"]
            for r in routes
            if r["provider"] != unavailable and required_seconds(r) <= deadline - delay
        ]

    return dict(
        benchmark_only=True,
        deadline_s=deadline,
        order=eligible(0),
        routes=routes,
        unavailable=[
            dict(provider=p, immediate=eligible(0, p), after_120s=eligible(120, p))
            for p in sorted(FLOORS)
        ],
    )


def preview(cfg, jobs, left, now, fingerprint):
    report = dict(
        workload=WORK,
        label=LABEL,
        operation="train",
        launch_enabled=False,
        synthetic_only=True,
        choice=None,
        excluded=[],
        available_cents=max(0, left),
    )
    if not cfg:
        return dict(report, reason="No current job approval"), None
    routes = rank(cfg)
    report["capacity_forecast"] = forecast(routes, min(3600, cfg["study"]["deadline_s"]))
    if cfg["expires"] <= now:
        return dict(report, reason="No current job approval"), None
    job_id = fingerprint([WORK, cfg["serial"]])[:32]
    if job_id in jobs:
        return dict(report, reason="Already submitted"), None
    if any(j["state"] not in FINISHED for j in jobs.values()) or len(jobs) >= ledger.MAX_JOBS:
        return dict(report, reason="Reconcile earlier jobs first"), None
    admitted = {r["profile"] for r in routes}
    report["excluded"] = [
        dict(profile=opt["id"], reason="Outside the active route or benchmark limits")
        for opt in cfg["study"]["options"]
        if opt["id"] not in admitted
    ]
    if not routes or (cfg["qualify_all"] and len(routes) != len(FLOORS)):
        return dict(report, reason="Refresh the matched GPU study"), None
    hold = sum(x["hold_cents"] for x in routes)
    if hold > left:
        return dict(report, reason="Insufficient budget for the approved routes"), None
    # Only an explicit comparison can combine multiple single-provider deadlines.
    windows = len(routes) if cfg["qualify_all"] else 1
    plan = dict(
        job_id=job_id,
        workload=WORK,
        recipe=WORK,
        operation="train",
        provider=routes[0]["provider"],
        profile=routes[0]["profile"],
        region=routes[0]["region"],
        sku=routes[0]["sku"],
        hold_cents=hold,
        runtime_s=min(3600, cfg["study"]["deadline_s"] * windows),
        routes=routes,
        qualify_all=cfg["qualify_all"],
        attempts=[],
        launch_until=cfg["expires"],
        worker_sha=os.environ["LORA_WORKER"],
        image=os.environ["LORA_IMAGE"],
        min_correct=cfg["study"]["min_correct"],
        max_unsafe=cfg["study"]["max_unsafe"],
        max_p95_ms=cfg["study"]["max_p95_ms"],
    )
    expires = min(cfg["expires"], (now // 1800 + 1) * 1800)
    quote = fingerprint([plan, expires, os.environ["POLICY_SHA"]])
    return dict(
        report,
        job_id=job_id,
        choice=dict(routes[0], total_usd=routes[0]["estimate_usd"]),
        estimate_usd=round(sum(r["estimate_usd"] for r in routes), 8)
        if cfg["qualify_all"]
        else routes[0]["estimate_usd"],
        routes=routes,
        hold_cents=hold,
        qualify_all=cfg["qualify_all"],
        runtime_s=plan["runtime_s"],
        quote=quote,
        expires=expires,
        launch_enabled=True,
    ), plan


def prefix(job, provider):
    return "studio-cloud/dispatch/" + job["job_id"] + "/" + provider + "/"


def aws_child(job, route):
    return dict(
        job,
        recipe=lora.WORKLOAD,
        handle="fc-batch-" + job["job_id"],
        runtime_s=route["runtime_s"],
        capacity=[route],
        fleet_fallback=True,
    )


def start(job, route):
    p = route["provider"]
    if p == "aws":
        name = lora.spec(aws_child(job, route))
        receipt = aws("sagemaker").create_training_job(**name)
        if not receipt["TrainingJobArn"].endswith("/" + name["TrainingJobName"]):
            raise ValueError("SageMaker receipt mismatch")
    else:
        aws("stepfunctions").start_execution(
            stateMachineArn=os.environ[p.upper() + "_FLOW"], name="fc-" + job["job_id"], input="{}"
        )


def external(job, route):
    p = route["provider"]
    base = prefix(job, p)

    def fetch(name, limit):
        obj = aws("s3").get_object(Bucket=os.environ["POLICY_BUCKET"], Key=base + name)
        with closing(obj["Body"]) as stream:
            data = stream.read(limit + 1)
        if len(data) > limit or obj.get("ServerSideEncryption") not in ("AES256", "aws:kms"):
            raise ValueError("Invalid receipt")
        return data

    receipt = json.loads(fetch("state.json", 4096))
    if receipt["job_id"] != job["job_id"] or receipt["provider"] != p:
        raise ValueError("Wrong job")
    state = receipt["state"]
    if state in ("unavailable", "stopped", "failed"):
        if receipt.get("released") is not True:
            raise ValueError("Unconfirmed shutdown")
        return state, {"stage": receipt["stage"]}
    if state == "running":
        return "running", {"stage": receipt["stage"]}
    if state != "completed" or receipt["released"] is not True:
        raise ValueError("Awaiting provider")
    data = fetch("model.tar.gz", verify.MAX_BYTES)
    if hashlib.sha256(data).hexdigest() != receipt["digest"]:
        raise ValueError("Wrong archive")
    result = lora.verified_result(job, data, DEVICES[p])
    return "completed", dict(
        stage="Checkpoint verified",
        result=result,
        elapsed_s=receipt["elapsed_s"],
        compute_usd=receipt["compute_usd"],
        cost_basis=receipt["cost_basis"],
    )


def next_state(job, attempts, cancel):
    """Only a confirmed refusal before allocation can fail over automatically."""
    last = attempts[-1]["state"]
    if last in ("submitting", "unconfirmed"):
        return "unconfirmed"
    if last == "running":
        return "stopping" if cancel else "running"
    if cancel or last == "stopped":
        return "stopped"
    if last not in ("unavailable", "completed", "failed"):
        return "unconfirmed"
    if not job["qualify_all"] and last != "unavailable":
        return last
    if len(attempts) < len(job["routes"]):
        return "running"
    return "completed" if all(a["state"] == "completed" for a in attempts) else "failed"


def advance(job, stop=False):
    if job["state"] in FINISHED:
        return job
    now = int(time.time())
    cancel = stop or job.get("cancel") or now >= job["stop_at"]
    if cancel and not job.get("cancel"):
        return ledger.transition(
            job["job_id"], job, state="stopping", cancel=True, updated=now, stage="Stop requested"
        )
    attempts = [a.copy() for a in job["attempts"]]
    # Recheck persisted decisions too, including jobs written by older releases.
    if attempts and attempts[-1]["state"] in FINISHED:
        terminal = next_state(job, attempts, cancel)
        if terminal in FINISHED:
            return ledger.transition(job["job_id"], job, state=terminal, updated=now)
    launching = not attempts or attempts[-1]["state"] in FINISHED | {"unavailable"}
    if launching:
        if cancel:
            return ledger.transition(
                job["job_id"], job, state="stopped", stage="Stopped", updated=now
            )
        route = job["routes"][len(attempts)]
        p = route["provider"]
        if (
            now >= job.get("launch_until", job["stop_at"])
            or job["policy"] != os.environ["POLICY_SHA"]
            or (not attempts and now >= job["dispatch_before"])
        ):
            return ledger.transition(
                job["job_id"], job, state="failed", stage="Launch window closed", updated=now
            )
        # CodeBuild needs the runtime plus its pre-launch safety window.
        # A shorter approved worker may still fit after an earlier refusal.
        needed = required_seconds(route)
        if job["stop_at"] - now < needed:
            attempts.append(
                dict(
                    provider=p,
                    sku=route["sku"],
                    started=now,
                    state="unavailable",
                    stage="Insufficient time before shutdown",
                    allocated=False,
                )
            )
            saved = ledger.transition(
                job["job_id"],
                job,
                attempts=attempts,
                state=next_state(job, attempts, False),
                stage="Insufficient time before shutdown",
                updated=now,
            )
            return continue_if_unavailable(saved, attempts)
        attempts.append(
            dict(
                provider=p,
                sku=route["sku"],
                started=now,
                state="submitting",
                stage="Requesting capacity",
            )
        )
        # A race must not return the winner's identical claim to both callers.
        all_jobs, etag = ledger.load()
        if all_jobs[job["job_id"]] != job:
            return all_jobs[job["job_id"]]
        job = dict(job, attempts=attempts, state="submitting", updated=now, stage="Requesting " + p)
        all_jobs[job["job_id"]] = job
        ledger.save(all_jobs, etag)
        attempts = [a.copy() for a in attempts]
        state, detail = "unconfirmed", dict(stage="Check provider before retrying")
        try:
            start(job, route)
            state, detail = "running", dict(stage="Waiting for capacity")
        except ClientError as exc:
            if p == "aws" and capacity.rejected(exc):
                state, detail = "unavailable", dict(stage="AWS rejected capacity")
        except Exception:
            pass
    else:
        route = job["routes"][len(attempts) - 1]
        p = route["provider"]
        attempt = attempts[-1]
        try:
            if p == "aws":
                state, detail = lora.inspect(
                    aws_child(job, route), cancel or now - attempt["started"] >= route["runtime_s"]
                )
            else:
                state, detail = external(job, route)
        except Exception:
            if attempt["state"] == "running" and now - attempt["started"] < 120 and p != "aws":
                return job
            state, detail = "unconfirmed", dict(stage="Awaiting a verified receipt")
    if state == "stopping":
        state = "running"
    if state == "completed":
        result = detail["result"]
        if (
            result["correct"] < job["min_correct"]
            or result["false_ship"] > job["max_unsafe"]
            or result["p95_ms"] > job["max_p95_ms"]
        ):
            state, detail = "failed", dict(detail, stage="Evaluation missed the release threshold")
    if state == "unavailable":
        detail = dict(detail, allocated=False)
    attempts[-1].update(state=state, **detail)
    final = next_state(job, attempts, cancel)
    good = next((a for a in attempts if a["state"] == "completed"), None)
    change = dict(state=final, attempts=attempts, updated=now, stage=p + " · " + detail["stage"])
    if good:
        change.update(
            selected_provider=good["provider"], selected_sku=good["sku"], result=good["result"]
        )
    if final == "completed":
        change["stage"] = "Checkpoint verified"
    saved = ledger.transition(job["job_id"], job, **change)
    return continue_if_unavailable(saved, attempts)


def continue_if_unavailable(saved, attempts):
    """Advance without another poll. Each step consumes one of at most three providers."""
    if (
        attempts[-1]["state"] == "unavailable"
        and saved["state"] == "running"
        and not saved.get("cancel")
        and saved["attempts"] == attempts
        and len(attempts) < len(saved["routes"])
    ):
        return advance(saved)
    return saved
