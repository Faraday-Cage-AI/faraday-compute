"""Inspect completed work without logging prompts or treating delivery as accuracy."""

import json
import math
import re
from decimal import Decimal
from typing import Annotated, Literal
from uuid import UUID

from pydantic import Field

from . import answer_checks as checks
from .connectors import strict_json
from .evaluator import score_answer
from .learning_models import Contract, Digest, Name
from .local_lora.orders import identity
from .order_practice import matches_rule
from .record_practice import Skill, suggest
from .store import Conflict, now

Reason = Literal[
    "delivery_error",
    "unknown",
    "slow",
    "truncated",
    "correction",
    "reported_failure",
    "new_evidence",
    "unverified_trace",
]


class Attention(Contract):
    request_id: UUID
    trace_id: UUID | None
    reasons: list[Reason] = Field(min_length=1, max_length=8)
    elapsed_ms: float | None = Field(ge=0, allow_inf_nan=False)


class CorrectionGroup(Contract):
    reason: Literal[
        "missing_answer",
        "invalid_json",
        "missing_field",
        "extra_field",
        "wrong_type",
        "wrong_number",
        "wrong_value",
        "text_mismatch",
    ]
    count: int = Field(gt=0)
    trace_id: UUID


def correction_reason(answer, expected, metric):
    """Classify the primary difference only. Never return a field name or either value."""
    if not answer.strip():
        return "missing_answer"
    if metric != "json_match":
        return "text_mismatch"
    try:
        left, right = strict_json(answer), strict_json(expected)
    except (ValueError, RecursionError, OverflowError):
        return "invalid_json"
    if left is None and right is not None:
        return "missing_answer"
    if type(left) is not type(right):
        return "wrong_type"
    if isinstance(right, dict):
        if right.keys() - left.keys():
            return "missing_field"
        if left.keys() - right.keys():
            return "extra_field"
        if any(type(left[k]) is not type(v) for k, v in right.items()):
            return "wrong_type"
        if any(type(v) in (int, float) and v != left[k] for k, v in right.items()):
            return "wrong_number"
    elif type(right) in (int, float):
        return "wrong_number"
    return "wrong_value"


class Monitor(Contract):
    endpoint: Name
    endpoint_digest: Digest
    requests: int
    pending: int
    completed: int
    failed: int
    unknown: int
    grouped: int
    batch_groups: int
    p50_ms: float | None
    p95_ms: float | None
    target_ms: int
    above_target: int
    priced: int
    estimated_token_usd: float
    token_usd_per_1000_correct: float | None
    reviewed: int
    correct: int
    reported_failures: int
    trace_coverage: int
    adaptive_supported: bool
    answer_checks: checks.AnswerCheckReport
    corrections: list[CorrectionGroup]
    practice_tasks: dict[Skill, int]
    flagged: int
    attention: list[Attention] = Field(max_length=12)
    next_review: UUID | None
    duplicate_reviews: int
    approved_trace_ids: dict[
        Literal["exact_match", "json_match"],
        Annotated[list[UUID], Field(min_length=1, max_length=100)],
    ]


def _review(db, traces, cfg, request_id, at, tally=None, *, previous=False):
    """Only this host's original capture can supply a signal for this receipt."""
    policy = cfg.get("trace")
    if not policy or not traces:
        return None
    row = db.execute(
        """SELECT t.* FROM traces t
        JOIN trace_events e ON e.trace_id=t.id AND e.action='captured'
        WHERE t.project=? AND t.trace_id=? AND e.actor='host-inference'
        AND t.status NOT IN ('expired','revoked','rejected') AND t.expires_at>?""",
        (policy["project"], request_id, at),
    ).fetchone()
    if not row:
        return None
    record = traces._record(row, db=db)
    body = record["body"]
    if (
        record.get("comparison")
        or body.get("source_kind") != "inference"
        or body.get("release") != cfg["name"]
        or body.get("model") != cfg["model_revision"]
        or body.get("request_id") != request_id
        or body.get("trace_id") != request_id
        or any(body.get(k) != policy.get(k) for k in ("workflow", "project", "evidence_kind"))
    ):
        return None

    consent = body.get("consent") or {}
    fields = consent.get("fields", [])
    rights = consent.get("policy", {}).get("allowed_uses", [])
    review = record["review"] or {}
    signals = []
    if "outcomes" in fields:
        snapshot = traces.outcomes.snapshot(db, record)
        replaced = {r["supersedes"] for r in snapshot["items"]}
        if any(
            r["id"] not in replaced and r["body"]["value"] == "failure" for r in snapshot["items"]
        ):
            signals.append("reported_failure")
        if review and snapshot["references"] != review.get("outcome_references", []):
            signals.append("new_evidence")

    score = None
    answer = (body.get("content") or {}).get("output")
    if (
        record["status"] == "approved"
        and review.get("decision") == "approve"
        and review["digest"] == record["digest"]
        and body["outcome"] == "completed"
        and not record["redactions"]
        and "evaluation" in rights
        and "output" in fields
        and answer is not None
        and "new_evidence" not in signals
    ):
        score = score_answer(answer, review["expected"], review["metric"])
        if not score:
            signals.append("correction")
    pending = (
        record["status"] == "pending"
        and "input" in fields
        and "output" in fields
        and "evaluation" in rights
        and not record["redactions"]
        and answer is not None
        and (body.get("content") or {}).get("input") is not None
    )
    if (
        tally is not None
        and record["status"] in {"approved", "pending"}
        and body["outcome"] == "completed"
        and not record["redactions"]
        and "evaluation" in rights
        and "output" in fields
        and answer is not None
    ):
        prompt = None
        if (
            tally.rule.mode in ("order_release", "numeric")
            and "input" in fields
            and "input" in ((policy.get("consent") or {}).get("fields", []))
        ):
            prompt = body["content"].get("input")
        tally.observe(
            request_id, record["id"], answer, score, pending, previous=previous, prompt=prompt
        )
    candidate = None
    if (
        score is not None
        and "training" in rights
        and "input" in fields
        and body["content"].get("input") is not None
    ):
        # Also collapse the same worksheet with reordered fields. No reusable hash in reports.
        prompt = body["content"]["input"]
        key = identity(prompt)
        skill = None
        if not previous and score is False:
            if review["metric"] == "json_match":
                skill = suggest(prompt, review["expected"])
            elif review["metric"] == "exact_match" and matches_rule(prompt, review["expected"]):
                skill = "order_release"
        candidate = key, review["metric"], skill
    reason = (
        correction_reason(answer, review["expected"], review["metric"])
        if score is False and not previous
        else None
    )
    return record["id"], signals, score, candidate, pending, reason


def _percentile(times, q):
    return times[math.ceil(q * len(times)) - 1] if times else None


def inspect_endpoint(service, traces, name, limit, target_ms, *, preview=None):
    """Use the last N admissions for one endpoint, newest first, in a single snapshot."""
    with service.store.connection() as db:
        db.execute("BEGIN")
        row = db.execute("SELECT * FROM inference_endpoints WHERE name=?", (name,)).fetchone()
        if row is None:
            raise KeyError(name)
        profile = service._describe(db, row)
        cfg = profile["config"]
        if cfg["name"] != name:
            raise Conflict("Endpoint identity changed")
        budget = profile["budget"]
        adaptive = bool(
            re.fullmatch(r"managed-[a-f0-9]{32}", name)
            and cfg["model"] == name
            and (cfg.get("aws") or {}).get("service") == "sagemaker"
            and cfg["limits"]["max_concurrency"] > 1
            and (not budget or budget["config"]["max_concurrency"] > 1)
        )
        current = checks.settings(db, profile)
        if preview is not None:
            approval = checks.verify(service.traces.settings.tenant, profile, current, preview)
            current = checks.AnswerCheckSettings(revision=current.revision, rule=preview.rule)
        at = now()
        rows = db.execute(
            """SELECT * FROM inference_requests WHERE endpoint=?
            ORDER BY rowid DESC LIMIT ?""",
            (name, limit if current.rule.mode == "off" else limit * 2),
        ).fetchall()
        tally = checks.Tally(current.rule, min(len(rows), limit), max(len(rows) - limit, 0))
        reviewed = correct = failures = coverage = 0
        pending = failed = unknown = completed = grouped = slow = priced = 0
        token_cost = Decimal(0)
        groups = set()
        times = []
        issues = []
        candidates = {}
        corrections = {}
        next_review = None
        for index, row in enumerate(rows):
            r = json.loads(row["body"])
            if (
                r["id"] != row["id"]
                or r["endpoint"] != name
                or r["status"] != row["status"]
                or r["endpoint_digest"] != profile["digest"]
            ):
                raise Conflict("Check the endpoint receipts")
            if index >= limit:
                if r["status"] == "completed":
                    try:
                        _review(db, traces, cfg, row["id"], at, tally, previous=True)
                    except (Conflict, ValueError, TypeError, KeyError, RecursionError):
                        # Unverified history is excluded from coverage in either window.
                        pass
                continue
            if r.get("batch_id"):
                grouped += 1
                groups.add(r["batch_id"])
            status = r["status"]
            if status == "pending":
                pending += 1
                continue
            flags = []
            elapsed = r.get("elapsed_ms")
            if status == "completed":
                completed += 1
                if elapsed is not None:
                    times.append(elapsed)
                    if elapsed > target_ms:
                        slow += 1
                        flags.append("slow")
                if r.get("finish_reason") in ("length", "max_tokens"):
                    flags.append("truncated")
            elif status == "unknown":
                unknown += 1
                flags.append("unknown")
            else:
                failed += 1
                flags.append("delivery_error")
            if r.get("estimated_token_cost_usd") is not None:
                token_cost += Decimal(str(r["estimated_token_cost_usd"]))
                priced += 1
            trace_id = None
            try:
                review = _review(
                    db, traces, cfg, row["id"], at, tally if status == "completed" else None
                )
            except (Conflict, ValueError, TypeError, KeyError, RecursionError):
                flags.append("unverified_trace")
                review = None
            if review:
                coverage += 1
                trace_id, signals, score, candidate, reviewable, reason = review
                if status == "completed" and reviewable and next_review is None:
                    next_review = trace_id
                flags.extend(signals)
                failures += int("reported_failure" in signals)
                if status == "completed" and score is not None:
                    reviewed += 1
                    correct += int(score)
                    if reason:
                        corrections.setdefault(reason, []).append(trace_id)
                    if candidate is not None:
                        key, metric, skill = candidate
                        candidates.setdefault(key, []).append((trace_id, metric, skill))
            if flags:
                issues.append(
                    Attention(
                        request_id=row["id"], trace_id=trace_id, reasons=flags, elapsed_ms=elapsed
                    )
                )
        report = checks.AnswerCheckReport(
            endpoint=name,
            endpoint_digest=profile["digest"],
            scope=checks.scope(cfg),
            settings=current,
            results=tally.report(),
        )
        if preview is not None:
            return checks.AnswerCheckPreview(report=report, approval_digest=approval)
        # Never choose between conflicting labels, nor split one input across partitions.
        approved = {}
        tasks = {}
        for entries in candidates.values():
            if len(entries) == 1:
                trace_id, metric, skill = entries[0]
                if skill:
                    tasks[skill] = tasks.get(skill, 0) + 1
                bucket = approved.setdefault(metric, [])
                if len(bucket) < 100:
                    bucket.append(trace_id)
        times.sort()
        # Never divide partial spend by a cherry-picked subset of outcomes.
        cost = (
            float(token_cost * 1000 / correct)
            if correct and priced == reviewed == tally.current.requests
            else None
        )
        issues.sort(key=lambda v: v.reasons == ["slow"])
        return Monitor(
            endpoint=name,
            endpoint_digest=profile["digest"],
            requests=tally.current.requests,
            pending=pending,
            completed=completed,
            failed=failed,
            unknown=unknown,
            grouped=grouped,
            batch_groups=len(groups),
            p50_ms=_percentile(times, 0.5),
            p95_ms=_percentile(times, 0.95),
            target_ms=target_ms,
            above_target=slow,
            priced=priced,
            estimated_token_usd=float(token_cost),
            token_usd_per_1000_correct=cost,
            reviewed=reviewed,
            correct=correct,
            reported_failures=failures,
            trace_coverage=coverage,
            adaptive_supported=adaptive,
            answer_checks=report,
            practice_tasks=tasks,
            corrections=[
                CorrectionGroup(reason=reason, count=len(ids), trace_id=ids[0])
                for reason, ids in sorted(corrections.items(), key=lambda v: -len(v[1]))
            ],
            flagged=len(issues),
            attention=issues[:12],
            next_review=next_review,
            duplicate_reviews=sum(len(ids) for ids in candidates.values() if len(ids) > 1),
            approved_trace_ids=approved,
        )
