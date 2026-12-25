"""Release health is derived from admitted requests, never client-supplied counts."""

import json
from dataclasses import dataclass
from uuid import UUID

from pydantic import Field

from .learning_models import Contract, Digest
from .store import Conflict, now


@dataclass(frozen=True, repr=False)
class ShadowReview:
    """Only held in memory for one invocation. Never serialize the expected answer."""

    stage_id: str
    expected: str
    actor: str


class Grade(Contract):
    expected_digest: Digest
    request_id: UUID
    passed: bool = Field(strict=True)


def shadow_receipts(db, name, *, stage_id=None, request_id=None):
    """Resolve one check after a lost response or show the latest five from this stage.

    Look up the applied stage even after a rollback. Never attribute a later
    request, another model name or a live customer request to this shadow check.
    Keep these operator-only receipts out of persisted approval health snapshots.
    """
    if (stage_id is None) == (request_id is None):
        raise ValueError("Choose one stage or request")
    match = "o.stage_id=?" if stage_id is not None else "o.request_id=?"
    rows = db.execute(
        f"""
        SELECT o.request_id, o.stage_id, r.status, r.body::jsonb->>'started_at' AS started_at,
            CASE WHEN r.status='completed' AND jsonb_typeof(o.verdict::jsonb->'passed')='boolean'
                 THEN (o.verdict::jsonb->>'passed')::boolean END AS passed
        FROM rollout_observations o
        JOIN rollout_attempts a ON a.id=o.stage_id
        JOIN inference_requests r ON r.id=o.request_id
        WHERE a.name=? AND a.status='applied' AND o.lane='shadow' AND {match}
        ORDER BY o.rowid DESC LIMIT 5
        """,
        (name, stage_id if stage_id is not None else str(request_id)),
    ).fetchall()
    # The store exposes SQL booleans as 0/1. Preserve an absent verdict.
    return [
        dict(row, passed=None if row["passed"] is None else bool(row["passed"])) for row in rows
    ]


def report(db, rollout):
    # No prompts or outputs are retained. Incomplete reservations and missing
    # timings block promotion. Count failures even when no reply was returned.
    lane = "shadow" if rollout["percent"] == 0 else "candidate"
    policy = rollout["policy"]
    rows = db.execute(
        """
        WITH requests AS (
            SELECT o.lane, r.status,
                 row_number() OVER(PARTITION BY o.lane,r.status ORDER BY o.rowid) AS rank,
                 (r.body::jsonb->>'elapsed_ms')::float8 AS elapsed,
                 CASE WHEN jsonb_typeof(r.body::jsonb->'service_ms')='number'
                      THEN (r.body::jsonb->>'service_ms')::float8 END AS service,
                 (o.verdict::jsonb->>'passed')::boolean AS passed
            FROM rollout_observations o JOIN inference_requests r ON r.id=o.request_id
            WHERE o.stage_id=?
        )
        SELECT lane, count(*) AS total,
            count(*) FILTER (WHERE status='pending') AS pending,
            count(*) FILTER (WHERE status NOT IN ('completed','pending')) AS failures,
            count(*) FILTER (WHERE status='completed' AND passed IS NOT NULL) AS reviewed,
            count(*) FILTER (WHERE status='completed' AND passed) AS correct,
            count(*) FILTER (WHERE status='completed' AND rank<=? AND passed IS NULL)
                AS missing_reviews,
            count(elapsed) AS timed,
            percentile_disc(0.95) WITHIN GROUP (ORDER BY elapsed) AS p95_ms,
            count(server_ms) AS service_timed,
            percentile_disc(0.50) WITHIN GROUP (ORDER BY server_ms) AS service_p50_ms,
            percentile_disc(0.95) WITHIN GROUP (ORDER BY server_ms) AS service_p95_ms
        FROM (
            SELECT *, CASE WHEN service>=elapsed AND elapsed>=0 THEN service END AS server_ms
            FROM requests
        ) valid GROUP BY lane
        """,
        (rollout["stage_id"], policy["min_samples"]),
    ).fetchall()
    metrics = {r["lane"]: dict(r) for r in rows}
    # Older runners only timed dispatch. Never present a fast subset as the whole stage.
    for row in metrics.values():
        if row["service_timed"] != row["total"]:
            row["service_p50_ms"] = row["service_p95_ms"] = None
    reasons = blockers(policy, metrics.get(lane, {}))
    pending = (
        [
            dict(r)
            for r in db.execute(
                "SELECT o.request_id, r.body::jsonb->>'finished_at' AS finished_at "
                "FROM rollout_observations o JOIN inference_requests r ON r.id=o.request_id "
                "WHERE o.stage_id=? AND o.lane='candidate' AND r.status='completed' "
                "AND o.verdict IS NULL ORDER BY o.rowid LIMIT 20",
                (rollout["stage_id"],),
            )
        ]
        if lane == "candidate"
        else []
    )
    return dict(metrics=metrics, blockers=reasons, needs_review=pending)


def blockers(policy, sample):
    """Use the same promotion criteria for admission and read-only status checks."""
    total = sample.get("total", 0)
    reviewed = sample.get("reviewed", 0)
    reasons = []
    if total < policy["min_samples"]:
        reasons.append("More candidate requests needed")
    if sample.get("pending"):
        reasons.append("Wait for pending requests")
    if reviewed < policy["min_samples"] or sample.get("missing_reviews"):
        reasons.append("More reviewed outcomes needed")
    if reviewed and sample["correct"] / reviewed < policy["min_score"]:
        reasons.append("Reviewed quality is below the minimum")
    if total and sample["failures"] / total > policy["max_error_rate"]:
        reasons.append("Error rate exceeds the limit")
    if total and (
        sample["timed"] != total
        or sample["p95_ms"] is None
        or sample["p95_ms"] > policy["max_p95_ms"]
    ):
        reasons.append("Latency exceeds the limit or timing is incomplete")
    limit = policy.get("max_service_p95_ms")
    if total and limit is not None:
        if sample["service_p95_ms"] is None:
            reasons.append("Server timing including queue time is incomplete")
        elif sample["service_p95_ms"] > limit:
            reasons.append("Server p95 including queue time exceeds the limit")
    return reasons


def record_grade(db, stage_id, identifier, lane, passed, actor):
    row = db.execute(
        "SELECT o.verdict,r.status FROM rollout_observations o "
        "JOIN inference_requests r ON o.request_id=r.id "
        "WHERE o.request_id=? AND o.stage_id=? AND o.lane=?",
        (identifier, stage_id, lane),
    ).fetchone()
    if not row or row["status"] != "completed":
        raise Conflict("Choose a completed candidate request from this stage")
    if row["verdict"] is not None:
        existing = json.loads(row["verdict"])
        if existing["passed"] != passed or existing["actor"] != actor:
            raise Conflict("This request has already been reviewed")
        return existing
    result = dict(request_id=identifier, passed=passed, actor=actor, at=now())
    db.execute(
        "UPDATE rollout_observations SET verdict=? WHERE request_id=?",
        (json.dumps(result), identifier),
    )
    return result
