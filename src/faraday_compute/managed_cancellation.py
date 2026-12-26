"""Review one unstarted stage of an explicitly canceled SageMaker run.

A local stop is not a payer receipt. Even with a complete pre-dispatch
history, recording zero requires separate evidence and a bound approval.
"""

import json
import re
from collections import defaultdict
from decimal import Decimal

from .compute_holds import check_hold
from .db import DatabaseError
from .inference_budget import dollars, micro
from .managed_charge_review import read_ledger
from .managed_sagemaker_contracts import resource_name
from .managed_store import ManagedStore
from .source_data import encode, sha
from .store import Conflict, Store


def canceled(run):
    result = run["result"]
    return (
        run["phase"] == "stopped"
        and run["stop_requested"] is True
        and result.get("cleanup_complete") is True
        and result.get("reason") == "Stopped by request"
        and result.get("final_phase") == "stopped"
    )


def histories(db, identifiers):
    """Two bounded reads for the whole review page. Never return raw events to Studio."""
    ids = tuple(dict.fromkeys(identifiers))
    histories = defaultdict(list)
    operations = defaultdict(list)
    if ids:
        marks = ",".join("?" for _ in ids)
        for row in db.execute(
            f"SELECT run_id, name FROM managed_operations WHERE run_id IN ({marks}) ORDER BY name",
            ids,
        ):
            operations[row["run_id"]].append(row["name"])
        for row in db.execute(
            f"SELECT run_id, action, detail FROM managed_events WHERE run_id IN ({marks}) "
            "ORDER BY seq",
            ids,
        ):
            histories[row["run_id"]].append((row["action"], row["detail"]))
    return {key: (operations[key], histories[key]) for key in ids}


def _before_dispatch(run, stage, history):
    """Require a continuous submission → explicit stop → cleanup history.

    A job intent commits before provider dispatch. A lost reply, rejection,
    or any other operation on this stage is outside this review.
    """
    operations, events = history
    if (
        not canceled(run)
        or stage not in {"training", "serving"}
        or type(run["revision"]) is not int
    ):
        return False
    result = run["result"]
    if any(
        key.startswith(("candidate_", "serving_"))
        or key
        in {"endpoint", "lease_expires_at", "evaluation", "capacity_retry", "upload_recovery"}
        for key in result
    ):
        return False
    if stage == "training" and (
        "serving_from" in run
        or any(
            k in result
            for k in (
                "training_operations",
                "training_usage",
                "training_archive",
                "training_metrics",
                "artifact",
                "training",
                "provider_status",
            )
        )
    ):
        return False
    if any(stage == "training" or not name.startswith("training/") for name in operations):
        return False
    actions = []
    latest = None
    for action, raw in events:
        detail = json.loads(raw)
        if action in {
            "operation_intent",
            "operation_observed",
            "operation_rejected",
            "operation_retry_intent",
        }:
            if (
                stage == "training"
                or detail["run_id"] != run["id"]
                or detail["name"] not in operations
            ):
                return False
            continue
        if action == "charge_reconciled" and detail["stage"] == (
            "serving" if stage == "training" else "training"
        ):
            continue
        if action == "submitted":
            if actions:
                return False
        elif (
            not actions
            or type(detail["revision"]) is not int
            or detail["revision"] != len(actions) + 1
        ):
            return False
        if not re.fullmatch("[0-9a-f]{64}", detail["digest"]):
            return False
        actions.append(action)
        latest = detail["digest"]
    if len(actions) != run["revision"] or "stop_requested" not in actions:
        return False
    if latest != run["digest"] or actions[0] != "submitted":
        return False
    stop = actions.index("stop_requested")
    # An AWS stop can require multiple attempts. Accept only cleanup
    # retries after the explicit stop, never a return to dispatch.
    retries = actions[stop + 1 : -2]
    if actions[-2:] != ["stopping", "stopped"] or retries != ["stopping", "attention"] * (
        len(retries) // 2
    ):
        return False
    # The training phase can be entered before any provider dispatch. Do
    # not accept a gap, an operator recovery or any path through candidate.
    before = actions[:stop]
    if before in (["submitted"], ["submitted", "staging"]):
        return not operations
    return (
        len(before) >= 3
        and before[:2] == ["submitted", "staging"]
        and all(a == "training" for a in before[2:])
    )


def unstarted(run, stage, history):
    try:
        return _before_dispatch(run, stage, history)
    except (KeyError, TypeError, ValueError, AttributeError):
        return False


def _review(journal, db, identifier, stage, evidence, connected):
    run, _ = journal._row(db, identifier)
    profile = journal.saved_profile(db, run)
    if (
        profile.compute.backend != "aws-sagemaker"
        or (profile.customer_cloud and not connected)
        or (
            connected
            and (
                connected.compute.backend != profile.compute.backend
                or connected.customer_cloud != profile.customer_cloud
                or connected.compute.aws.account_id != profile.compute.aws.account_id
                or connected.compute.aws.region != profile.compute.aws.region
            )
        )
        or db.execute("SELECT 1 FROM run_orders WHERE id=?", (identifier,)).fetchone()
    ):
        raise Conflict("Review on the original SageMaker operator")
    hold = db.execute(
        "SELECT * FROM managed_compute_holds WHERE run_id=? AND stage=?", (identifier, stage)
    ).fetchone()
    if not hold or not hold["held_micro"]:
        raise Conflict("No outstanding reservation for this stage")
    check_hold(hold)
    history = histories(db, [identifier])[identifier]
    if not unstarted(run, stage, history) or hold["held_micro"] != micro(
        Decimal(run["request"][f"max_{stage}_usd"])
    ):
        raise Conflict("Cannot confirm a stop before dispatch. Keep the hold for provider review.")
    aws = profile.compute.aws
    summary = {
        "tenant": journal.tenant,
        "profile": profile.name,
        "project": profile.project,
        "run_id": identifier,
        "stage": stage,
        "account_suffix": aws.account_id[-4:],
        "region": aws.region,
        "expected_resource_name": resource_name(
            aws, identifier, "training" if stage == "training" else "candidate"
        ),
        "submitted_at": run["created_at"],
        "cleanup_at": run["updated_at"],
        "held_usd": dollars(hold["held_micro"]),
        "expected_revision": hold["revision"],
        "evidence_ref": evidence,
        "ledger_changed": False,
    }
    if evidence:
        summary["approval_sha256"] = sha(
            encode(["confirm-unused-v1", journal.store.schema, run["digest"], history, summary])
        )
    return summary


def review_cancellation(
    settings, identifier, stage, *, connected=None, evidence=None, approval=None
):
    """An empty payer search never authorizes a release."""
    if stage not in {"training", "serving"} or not re.fullmatch("[0-9a-f]{32}", identifier):
        raise Conflict("Choose one stage of a managed run")
    if evidence is not None and not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._:/-]{0,159}", evidence):
        raise Conflict("Use a private reference to the verified final no-charge record")
    if approval is None:
        with read_ledger(settings) as (journal, db):
            plan = _review(journal, db, identifier, stage, evidence, connected)
            return {
                **plan,
                "status": "review_required",
                "next_step": (
                    "Verify no dispatch and no charge for this stage in the provider records. "
                    "Missing usage alone is insufficient. Repeat with --evidence-ref to review."
                    if not evidence
                    else "Only after verifying no charge, repeat with --confirm-no-charge "
                    "and this approval_sha256. This will record zero and release this hold."
                ),
            }
    if not evidence or not re.fullmatch("[0-9a-f]{64}", approval):
        raise Conflict("Review the provider evidence before confirming no charge")
    try:
        journal = ManagedStore(Store(settings), settings.tenant, backfill_archives=False)
        with journal.store.connection() as db:
            db.execute("BEGIN IMMEDIATE")
            plan = _review(journal, db, identifier, stage, evidence, connected)
            if approval != plan["approval_sha256"]:
                raise Conflict("Canceled stage review changed. Review the evidence again.")
            journal.reconcile_in(
                db,
                identifier,
                stage,
                Decimal(0),
                f"confirmed-unused:{approval}:{evidence}",
                plan["expected_revision"],
                "local-operator",
            )
        return {**plan, "ledger_changed": True, "status": "recorded", "charge_usd": "0.000000"}
    except Conflict:
        raise
    except (DatabaseError, RuntimeError, ValueError, KeyError, TypeError, AttributeError):
        raise Conflict("Cannot verify this stage. Check the ledger before retrying.") from None
