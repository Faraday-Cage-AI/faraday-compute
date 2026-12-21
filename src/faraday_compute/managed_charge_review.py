"""Read the host's outstanding compute holds for manual provider reconciliation."""

import re
from contextlib import contextmanager

from . import compute_holds
from .config import Settings
from .db import DatabaseError
from .inference_budget import dollars
from .managed_sagemaker_contracts import RUN_TAG, resource_name
from .managed_store import ManagedStore
from .store import Conflict, Store


def _resource(aws, run, role, operation):
    """Return a billing lookup key only for a durably observed SageMaker resource."""
    contract, receipt = operation["contract"], operation["receipt"]
    identifier = run["id"]
    training = role == "training"
    name = resource_name(aws, identifier, role)
    request = contract["request"]
    key = "TrainingJobName" if training else "EndpointName"
    if (
        not re.fullmatch("[0-9a-f]{32}", identifier)
        or contract["kind"] != "Job"
        or contract["role"] != role
        or contract["run_id"] != identifier
        or contract["name"] != name
        or request[key] != name
        or {"Key": RUN_TAG, "Value": identifier} not in request["Tags"]
        or {"Key": "faraday.compute/tenant", "Value": run["tenant"]} not in request["Tags"]
        or not re.fullmatch("[a-f0-9]{64}", receipt["uid"])
        or receipt != {**contract, "uid": receipt["uid"]}
    ):
        raise Conflict("AWS receipt does not match the compute reservation")
    resource = "training-job" if training else "endpoint"
    return f"arn:aws:sagemaker:{aws.region}:{aws.account_id}:{resource}/{name}"


def _report(journal, db, profile):
    if (
        profile is not None
        and not db.execute(
            "SELECT 1 FROM managed_profiles WHERE tenant=? AND name=?", (journal.tenant, profile)
        ).fetchone()
    ):
        raise Conflict("Unknown compute profile in this workspace")

    items = []
    active = finished = 0
    # Use the full tenant ledger. Training samples ten runs for the current profile
    # and the history list is limited to the latest hundred across profiles.
    rows = db.execute(
        "SELECT h.* FROM managed_compute_holds h JOIN managed_runs r ON r.id=h.run_id "
        "WHERE r.tenant=? AND (?::text IS NULL OR r.profile=?) AND h.held_micro!=0 "
        "ORDER BY r.rowid, h.stage DESC",
        (journal.tenant, profile, profile),
    )
    for row in rows:
        identifier, stage, held = row["run_id"], row["stage"], row["held_micro"]
        compute_holds.check_hold(row)
        run, _ = journal._row(db, identifier)
        saved = journal.saved_profile(db, run)
        role = "training" if stage == "training" else "candidate"
        op = journal.operation(db, identifier, f"{role}/Job")
        lookup = None
        if saved.compute.backend == "aws-sagemaker" and op and op["state"] == "observed":
            lookup = _resource(saved.compute.aws, run, role, op)
        status = compute_holds.hold_status(run["phase"], run["result"].get("cleanup_complete"))
        if status == "active":
            active += held
        else:
            finished += held
        items.append(
            {
                "run_id": identifier,
                "created_at": run["created_at"],
                "profile": saved.name,
                "project": saved.project,
                "backend": saved.compute.backend,
                "phase": run["phase"],
                "stage": stage,
                "held_usd": dollars(held),
                "expected_revision": row["revision"],
                "status": status,
                "job_operation": op["state"] if op else "no_intent",
                "lookup_arn": lookup,
            }
        )
    return {
        "tenant": journal.tenant,
        "profile": profile,
        "held_usd": dollars(active + finished),
        "active_held_usd": dollars(active),
        "finished_held_usd": dollars(finished),
        "items": items,
    }


def review_holds(
    settings: Settings, profile: str | None = None, *, page: compute_holds.Query | None = None
) -> dict:
    """No controller, migrations, provider calls or inferred charges."""
    with read_ledger(settings) as (journal, db):
        if page is not None:
            if profile is not None:
                raise Conflict("Set the compute profile on the page query")
            return compute_holds.read_page(journal, db, page).model_dump(mode="json")
        return _report(journal, db, profile)


@contextmanager
def read_ledger(settings):
    try:
        journal = ManagedStore(Store(settings, read_only=True), settings.tenant)
        with journal.store.connection() as db:
            db.execute("BEGIN")
            yield journal, db
    except (DatabaseError, RuntimeError):
        raise Conflict(
            "Cannot read the managed compute ledger. Check FARADAY_DATABASE_URL."
        ) from None
    except Conflict:
        raise
    except (ValueError, KeyError, TypeError, AttributeError):
        # Do not print validation exceptions containing the saved profile or provider request.
        raise Conflict("Invalid compute records. Inspect the workspace journal.") from None
