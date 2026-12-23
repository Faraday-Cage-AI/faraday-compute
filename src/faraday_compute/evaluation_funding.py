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


def _location(profile):
    # A replacement can reorder approved GPUs and carry a new charge ledger.
    # Compare every other field, including future placement and security fields.
    data = profile.model_dump(mode="json")
    for field in ("name", "approval_ref", "max_reserved_usd"):
        data.pop(field)
    data["compute"].pop("price_ref", None)
    data["compute"]["aws"].pop("instance_types")
    return data


def same_retry_location(original, profile):
    """Compare a separately quoted retry without transferring any funding."""
    before, after = _location(original), _location(profile)
    for config in (before, after):
        config["compute"].pop("full_hourly_usd")
    return before == after


def check_rotation(journal, db, parent, profile, pin):
    original = journal.saved_profile(db, parent)
    before, after = original.compute.aws, profile.compute.aws
    if (
        not pin
        or pin != parent["profile_digest"]
        or original.name == profile.name
        or original.customer_cloud
        or profile.customer_cloud
        or not before
        or not after
        or not set(before.instance_types).issubset(after.instance_types)
        or _location(original) != _location(profile)
    ):
        raise Conflict("Review the original profile and matching AWS deployment before funding")


def consumed(db, parent, child):
    """The admitted evaluation keeps its allocation after the preview expires."""
    grant = child.get("evaluation_funding") or {}
    row = _last(db, parent["id"])
    return bool(
        grant.get("source_profile_sha256") == parent["profile_digest"]
        and grant.get("approval_sha256")
        and row
        and row["action"] == USED
        and json.loads(row["detail"])
        == {"evaluation_id": child["id"], "approval_sha256": grant["approval_sha256"]}
    )


def _terms(parent, profile, capacity, seconds, expires, previous, source_pin=None):
    from .managed_serving import capacity_test_digest

    test = capacity_test_digest(parent)
    destination = sha(encode(profile.model_dump(mode="json")))
    aws = profile.compute.aws
    if (
        not test
        or not aws
        or profile.customer_cloud
        or not profile.serve_saved
        or parent["profile_digest"] != (source_pin or destination)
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
    if source_pin and committed != limit:
        raise Conflict("A replacement profile must use entirely separate evaluation funds")
    terms = {
        "tenant": profile.tenant,
        "profile": profile.name,
        "project": profile.project,
        "run_id": parent["id"],
        "parent_sha256": parent["digest"],
        "profile_sha256": destination,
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
    if source_pin:
        terms.update(
            source_profile=parent["profile"],
            source_profile_sha256=source_pin,
            instances=aws.instance_types,
        )
    return {**terms, "approval_sha256": sha(encode(terms))}


def fund(journal, profile, identifier, seconds, expires, approval=None, *, source_pin=None):
    """The operator reviews a short-lived ceiling. Only admission creates a hold."""
    from .managed_serving import active_session

    with journal.store.connection() as db:
        db.execute("BEGIN IMMEDIATE" if approval is not None else "BEGIN")
        if not int(time.time()) < expires <= int(time.time()) + 3600:
            raise ValueError("Choose an expiry in the next hour")
        journal.profile(db, profile, register=False)
        parent = journal.get(identifier, db)
        if source_pin is not None:
            check_rotation(journal, db, parent, profile, source_pin)
        capacity = journal.capacity(db, profile)
        last = _last(db, identifier)
        if last and last["action"] == APPROVED:
            old = json.loads(last["detail"])
            if matching(
                db, profile, parent, capacity, old["serving_seconds"], Decimal(old["hold_usd"])
            ):
                raise Conflict("Funding for this checkpoint is already pending")
        terms = _terms(
            parent, profile, capacity, seconds, expires, last["seq"] if last else 0, source_pin
        )
        if capacity["history_full"] or capacity["active_runs"] or active_session(db, parent):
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
            parent,
            profile,
            capacity,
            seconds,
            terms["expires_at"],
            terms["previous_event"],
            terms.get("source_profile_sha256"),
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
