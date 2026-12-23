"""An operator can fund one private recheck without editing the saved compute profile."""

import json
import time
from decimal import Decimal

from .inference_budget import micro
from .managed_compute_budget import MIN_STAGE_SECONDS, stage_amounts
from .source_data import encode, sha
from .store import Conflict

APPROVED = "evaluation_funding_approved"
USED = "evaluation_funding_used"


def _last(db, identifier):
    return db.execute(
        "SELECT seq,action,detail FROM managed_events WHERE run_id=? "
        "AND action IN (?,?) ORDER BY seq DESC LIMIT 1",
        (identifier, APPROVED, USED),
    ).fetchone()


def _terms(parent, profile, capacity, seconds, expires, previous):
    from .managed_serving import capacity_test_digest

    test = capacity_test_digest(parent)
    aws = profile.compute.aws
    if (
        not test
        or not aws
        or profile.customer_cloud
        or not profile.serve_saved
        or parent["profile_digest"] != sha(encode(profile.model_dump(mode="json")))
        or not MIN_STAGE_SECONDS <= seconds <= aws.max_serving_seconds
    ):
        raise Conflict("Choose the original synthetic checkpoint and its AWS compute profile")
    amount = stage_amounts(
        0,
        seconds,
        rate=profile.compute.full_hourly_usd,
        overhead=profile.compute.per_run_overhead_usd,
        cleanup=aws.cleanup_seconds,
        serving_only=True,
    )["serving"]
    committed = Decimal(capacity["recorded_charges_usd"]) + Decimal(capacity["held_usd"])
    limit = Decimal(capacity["limit_usd"])
    if not committed <= limit < committed + amount <= 1_000_000:
        raise Conflict(
            "Only an uncovered evaluation on a profile within its current cap is eligible"
        )
    terms = {
        "tenant": profile.tenant,
        "profile": profile.name,
        "project": profile.project,
        "run_id": parent["id"],
        "parent_sha256": parent["digest"],
        "profile_sha256": parent["profile_digest"],
        "checkpoint_sha256": parent["result"]["artifact"]["model_sha256"],
        "test_sha256": test,
        "serving_seconds": seconds,
        "serving_requests": 0,
        "cleanup_seconds": aws.cleanup_seconds,
        "hold_usd": format(amount, ".6f"),
        "available_usd": capacity["available_usd"],
        "held_usd": capacity["held_usd"],
        "recorded_usd": capacity["recorded_charges_usd"],
        "profile_limit_usd": capacity["limit_usd"],
        "additional_usd": format(committed + amount - limit, ".6f"),
        "evaluation_limit_usd": format(committed + amount, ".6f"),
        "expires_at": expires,
        "previous_event": previous,
    }
    return {**terms, "approval_sha256": sha(encode(terms))}


def fund(journal, profile, identifier, seconds, expires, approval=None):
    """The operator reviews a short-lived ceiling. Only admission creates a hold."""
    with journal.store.connection() as db:
        db.execute("BEGIN IMMEDIATE" if approval is not None else "BEGIN")
        if not int(time.time()) < expires <= int(time.time()) + 3600:
            raise ValueError("Choose an expiry in the next hour")
        journal.profile(db, profile, register=False)
        parent = journal.get(identifier, db)
        capacity = journal.capacity(db, profile)
        last = _last(db, identifier)
        if last and last["action"] == APPROVED:
            old = json.loads(last["detail"])
            if matching(
                db, profile, parent, capacity, old["serving_seconds"], Decimal(old["hold_usd"])
            ):
                raise Conflict("Funding for this checkpoint is already pending")
        terms = _terms(parent, profile, capacity, seconds, expires, last["seq"] if last else 0)
        if capacity["history_full"] or capacity["active_runs"]:
            raise Conflict("Check the run history and wait for active work to finish")
        journal.check_monthly(db, profile, Decimal(terms["hold_usd"]))
        if approval is not None:
            if terms["approval_sha256"] != approval:
                raise Conflict("Funding changed. Review the current terms again")
            journal.event(db, identifier, APPROVED, "local-operator", terms)
        return {**terms, "approved": approval is not None, "reserved": False}


def matching(db, profile, parent, capacity, seconds, amount):
    """Resolve from the journal, never from client-supplied limits or identifiers."""
    row = _last(db, parent["id"])
    if not row or row["action"] != APPROVED:
        return None
    terms = json.loads(row["detail"])
    if time.time() >= terms["expires_at"] or terms["serving_seconds"] != seconds:
        return None
    try:
        current = _terms(
            parent, profile, capacity, seconds, terms["expires_at"], terms["previous_event"]
        )
    except Conflict:
        return None
    if current != terms or Decimal(current["hold_usd"]) != amount:
        return None
    return current


def effective_limit(journal, db, profile, committed):
    """Count only the part of an approved increase still in use by that evaluation."""
    base = micro(profile.max_reserved_usd)
    if committed <= base:
        return base
    # The parent has an audit event. The child has the immutable allocation
    # and a single serving hold, which a correction can replace with a charge.
    covered = 0
    for row in db.execute(
        """SELECT id FROM managed_runs WHERE tenant=? AND profile=?
           AND CASE WHEN json_valid(body)
                    THEN json_type(body,'$.evaluation_funding')='object' END""",
        (journal.tenant, profile.name),
    ):
        child = journal.get(row["id"], db)
        (stage,) = child["compute"]
        if (
            stage["stage"] != "serving"
            or child["serving_from"]["evaluation_only"] != "checkpoint"
            or child["request"]["serving_requests"]
        ):
            raise Conflict("Unexpected evaluation funding record")
        amount = Decimal(stage["recorded_charge_usd"] or stage["held_usd"])
        covered += micro(min(Decimal(child["evaluation_funding"]["additional_usd"]), amount))
    # No part of a supplement becomes available to unrelated jobs.
    return min(committed, base + covered)
