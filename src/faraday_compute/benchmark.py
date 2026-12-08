"""Bounded, closed-loop endpoint load measurements. Never release or recommend a model."""

import math
import random
import threading
import time
from collections.abc import Callable
from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, wait
from typing import Annotated

from pydantic import Field

from .learning_models import ComparisonSpec, Contract, EvaluationSuite
from .portability import HTTPCompleter, comparison_preview, measure_completion
from .portable_runtime import build_messages, content_digest


class LoadSettings(Contract):
    concurrency: Annotated[int, Field(ge=1, le=32)] = 2
    repetitions: Annotated[int, Field(ge=1, le=10)] = 3
    warmup_requests: Annotated[int, Field(ge=0, le=20)] = 1
    seed: Annotated[int, Field(ge=0, le=2**32 - 1)] = 0
    max_requests: Annotated[int, Field(ge=1, le=5000)] = 200
    dispatch_deadline_seconds: Annotated[int, Field(ge=1, le=3600)] = 300
    max_errors: Annotated[int, Field(ge=1, le=5000)] = 5


def schedule(suite: EvaluationSuite, spec: ComparisonSpec, load: LoadSettings) -> list[dict]:
    rng = random.Random(load.seed)
    batches = []
    for repetition in range(load.repetitions + 1):
        warmup = repetition == 0
        if warmup and not load.warmup_requests:
            continue
        groups = [
            (target.name, arm) for target in spec.targets for arm in ("baseline", "with_lessons")
        ]
        rng.shuffle(groups)
        indices = list(range(len(suite.cases)))
        rng.shuffle(indices)
        selected = (
            [indices[i % len(indices)] for i in range(load.warmup_requests)] if warmup else indices
        )
        for target, arm in groups:
            batches.append(
                {
                    "id": len(batches),
                    "target": target,
                    "arm": arm,
                    "phase": "warmup" if warmup else "measured",
                    "repetition": repetition,
                    "case_ids": [suite.cases[i].id for i in selected],
                }
            )
    return batches


def load_preview(
    bundle: dict, suite: EvaluationSuite, spec: ComparisonSpec, load: LoadSettings
) -> dict:
    if spec.decision_policy_digest is not None:
        raise ValueError(
            "Use a quality comparison for cost decisions; load tests cannot bind a policy"
        )
    base = comparison_preview(bundle, suite, spec, load.max_requests)
    derived = {
        "plan_digest",
        "ready",
        "block_reasons",
        "missing_credential_variables",
        "provider_requests_made",
        "limitations",
    }
    plan = {k: v for k, v in base.items() if k not in derived}
    batches = schedule(suite, spec, load)
    per_target = 2 * (load.warmup_requests + load.repetitions * len(suite.cases))
    plan.update(
        kind="endpoint_load",
        load=load.model_dump(),
        batches=batches,
        requests_planned=per_target * len(spec.targets),
        measured_requests=2 * load.repetitions * len(suite.cases) * len(spec.targets),
        warmup_requests=2 * load.warmup_requests * len(spec.targets),
    )
    for target in plan["targets"]:
        target["requests_planned"] = per_target
    blocks = [reason for reason in base["block_reasons"] if reason != "request_limit_exceeded"]
    if plan["requests_planned"] > load.max_requests:
        blocks.append("request_limit_exceeded")
    missing_revisions = [t.name for t in spec.targets if not t.model_revision]
    if missing_revisions:
        blocks.append("missing_model_revisions")
    return {
        **plan,
        "plan_digest": content_digest(plan),
        "ready": not blocks,
        "block_reasons": blocks,
        "missing_credential_variables": base["missing_credential_variables"],
        "missing_model_revisions": missing_revisions,
        "provider_requests_made": 0,
        "limitations": [
            *base["limitations"],
            "Closed-loop endpoint batches, not a fixed arrival-rate or whole-workflow test.",
            "Warmup is separate; provider caches are not cleared or independently verified.",
            "Stop controls prevent new dispatch. In-flight calls may finish and incur charges.",
            "In-flight failures can exceed the error limit by up to concurrency minus one.",
            "The dispatch deadline is not a hard wall-clock timeout for in-flight requests.",
            "Repeated cases do not increase the number of independent quality examples.",
            "Load results cannot activate a lesson set or produce a model recommendation.",
        ],
    }


def summarize_requests(rows: list[dict]) -> dict:
    attempted = [r for r in rows if r.get("result") is not None and not r["result"].get("not_sent")]
    values = [r["result"] for r in attempted]
    times = sorted(r["latency_ms"] for r in values if r["latency_ms"] is not None)
    pending = sum(r.get("result") is None for r in rows)
    return {
        "scheduled": len(rows),
        "completed": len(values),
        "pending": pending,
        "not_sent": len(rows) - len(values) - pending,
        "passed": sum(r["passed"] for r in values),
        "errors": sum(r["error"] is not None for r in values),
        "unique_cases": len({r["case_id"] for r in attempted}),
        "latency_samples": len(times),
        "latency_ms": {
            name: times[math.ceil(len(times) * fraction) - 1] if times else None
            for name, fraction in (("p50", 0.5), ("p95", 0.95))
        },
        "reported_tokens": {
            key: sum(r.get(key + "_tokens", 0) for r in values) for key in ("prompt", "completion")
        },
        "usage_complete": bool(values) and not pending and all(r["usage_reported"] for r in values),
    }


def run_load(
    bundle: dict,
    suite: EvaluationSuite,
    spec: ComparisonSpec,
    load: LoadSettings,
    *,
    approved_plan: str,
    completer: Callable | None = None,
    stop: threading.Event | None = None,
    event: Callable[[str, dict], None] | None = None,
) -> dict:
    preview = load_preview(bundle, suite, spec, load)
    if approved_plan != preview["plan_digest"]:
        raise ValueError("Review benchmark --dry-run and supply its exact --approved-plan digest")
    blocks = [
        r
        for r in preview["block_reasons"]
        if not (r == "missing_credentials" and completer is not None)
    ]
    if blocks:
        raise ValueError("Load test is blocked: " + ", ".join(blocks))
    complete = completer if completer is not None else HTTPCompleter(spec)
    stop = stop if stop is not None else threading.Event()
    emit = event if event is not None else lambda *_: None
    start = time.monotonic()
    deadline = start + load.dispatch_deadline_seconds
    report = {
        "kind": "endpoint_load",
        "schema_version": 1,
        "plan": preview,
        "transport": "fixture" if completer is not None else "http",
        "status": "incomplete",
        "activation_eligible": False,
        "batches": [],
        "requests": [],
        "elapsed_seconds": 0,
    }
    emit("started", report)
    targets = {target.name: target for target in spec.targets}
    cases = {case.id: case for case in suite.cases}
    reason = None
    error_count = 0

    def stop_reason():
        if stop.is_set():
            return "cancelled"
        if time.monotonic() >= deadline:
            return "deadline_reached"
        if error_count >= load.max_errors:
            return "error_limit"
        return None

    def attempt(batch, case_id):
        if stop.is_set() or time.monotonic() >= deadline:
            return {"not_sent": True}
        case = cases[case_id]
        messages = build_messages(
            bundle,
            suite.workflow,
            case.scope,
            case.input,
            suite.system_prompt,
            suite.reference_context,
            use_lessons=batch["arm"] == "with_lessons",
        )
        return measure_completion(complete, targets[batch["target"]], messages, case)

    with ThreadPoolExecutor(max_workers=load.concurrency) as pool:
        for batch in preview["batches"]:
            reason = reason or stop_reason()
            if reason:
                break
            batch_start = time.monotonic()
            pending, rows, next_case = {}, [], 0
            while pending or next_case < len(batch["case_ids"]):
                reason = reason or stop_reason()
                while (
                    not reason
                    and len(pending) < load.concurrency
                    and next_case < len(batch["case_ids"])
                ):
                    row = {
                        "sequence": len(report["requests"]),
                        "batch_id": batch["id"],
                        "target": batch["target"],
                        "arm": batch["arm"],
                        "phase": batch["phase"],
                        "repetition": batch["repetition"],
                        "case_id": batch["case_ids"][next_case],
                        "result": None,
                    }
                    # Persist the reservation before submitting. A crash leaves unknown outcome.
                    emit("scheduled", row)
                    report["requests"].append(row)
                    rows.append(row)
                    pending[pool.submit(attempt, batch, row["case_id"])] = row
                    next_case += 1
                    reason = reason or stop_reason()
                if not pending:
                    break
                done, _ = wait(pending, timeout=0.05, return_when=FIRST_COMPLETED)
                for future in done:
                    row = pending.pop(future)
                    try:
                        result = future.result()
                    except Exception as exc:
                        # Retain no arbitrary exception text. Stop on unexpected runner failures.
                        result = {
                            "passed": False,
                            "error": type(exc).__name__,
                            "latency_ms": None,
                            "usage_reported": False,
                        }
                        reason = "runner_error"
                    row["result"] = result
                    error_count += result.get("error") is not None
                    emit("result", row)
                reason = reason or stop_reason()
            elapsed = max(time.monotonic() - batch_start, 1e-9)
            summary = summarize_requests(rows)
            measurement = {
                **batch,
                "summary": summary,
                "elapsed_seconds": round(elapsed, 6),
                "completed_per_second": summary["completed"] / elapsed,
                "accepted_per_second": summary["passed"] / elapsed,
                "complete": summary["completed"] == len(batch["case_ids"]),
            }
            report["batches"].append(measurement)
            emit("batch", measurement)
    report.update(
        status=reason or "completed",
        elapsed_seconds=round(time.monotonic() - start, 6),
        summary=summarize_requests(report["requests"]),
    )
    report["measured"] = summarize_requests(
        [r for r in report["requests"] if r["phase"] == "measured"]
    )
    report["warmup"] = summarize_requests([r for r in report["requests"] if r["phase"] == "warmup"])
    emit("finished", report)
    return report
