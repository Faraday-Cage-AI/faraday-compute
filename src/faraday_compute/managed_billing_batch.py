"""Workspace eligibility and private review of several SageMaker receipts at once."""

import re
from datetime import UTC, datetime
from pathlib import Path
from typing import Literal

from pydantic import Field, model_validator

from . import compute_holds, managed_cancellation
from .config import Settings
from .connectors import strict_json
from .db import DatabaseError
from .inference_budget import dollars
from .managed_aws_billing import DAY, _job, _query, _receipt_scope, _review, _stage, _window
from .managed_charge_review import _resource, read_ledger
from .managed_files import read_file
from .store import Conflict


class Query(compute_holds.Query):
    review_stops: bool = Field(
        default=False, description="Distinguish unstarted stages from missing usage. No writes."
    )
    group_by_profile: bool = Field(
        default=False, description="Include earlier profiles. Supply this flag or one profile."
    )

    @model_validator(mode="after")
    def scope(self):
        if bool(self.profile) == self.group_by_profile:
            raise ValueError("Select one profile or group the review by profile")
        return self


class Item(compute_holds.Item):
    billing_status: Literal[
        "pending", "other_provider", "check_receipt", "archived", "today", "ready"
    ]

    receipt_check: Literal["before_dispatch", "missing_training_meter"] | None = Field(
        default=None, exclude_if=lambda v: v is None
    )

    @model_validator(mode="after")
    def check_reason(self):
        if self.receipt_check and (
            self.operator
            or self.billing_status != "check_receipt"
            or self.status != "needs_evidence"
            or (self.receipt_check == "missing_training_meter" and self.kind != "training")
        ):
            raise ValueError("Unexpected stage review")
        return self

    @property
    def entry(self):
        # Evaluation uses the reservation for the serving endpoint.
        stage = "training" if self.kind == "training" else "serving"
        return f"{self.run_id}:{stage}"


class Page(compute_holds.Page):
    items: list[Item] = Field(max_length=50)

    @model_validator(mode="after")
    def check_entries(self):
        projects = {}
        profiles = {}
        entries = set()
        for item in self.items:
            if (
                item.entry in entries
                or (item.operator and item.billing_status not in {"pending", "check_receipt"})
                or (item.billing_status == "pending") != (item.status != "needs_evidence")
                or projects.setdefault(item.profile, item.project) != item.project
                or profiles.setdefault(item.run_id, item.profile) != item.profile
                or item.held_usd == "0.000000"
            ):
                raise ValueError("Unexpected billing eligibility")
            entries.add(item.entry)
        return self

    def matches_window(self, after):
        """A full first page must account for all matching reservations, including amounts."""
        for status, balance in self.by_status.items():
            if self.status and self.status != status:
                continue
            rows = [i for i in self.items if i.status == status]
            held = sum(int(r.held_usd.replace(".", "")) for r in rows)
            total = int(balance.held_usd.replace(".", ""))
            if len(rows) > balance.count or held > total:
                return False
            if not after and self.next_after is None:
                if len(rows) != balance.count or held != total:
                    return False
        return True

    def billing_groups(self):
        """Only group verified entries on this page. A profile pins its project and version."""
        groups = {}
        for item in self.items:
            groups.setdefault(item.profile, []).append(item)
        reviews = []
        for profile, rows in groups.items():
            ready = [r for r in rows if r.billing_status == "ready"]
            reviews.append(
                {
                    "profile": profile,
                    "project": rows[0].project,
                    "stages": len(rows),
                    "eligible_held_usd": dollars(
                        sum(int(r.held_usd.replace(".", "")) for r in ready)
                    ),
                    "billing_holds": [r.entry for r in ready],
                }
            )
        return reviews


def _today():
    return datetime.now(UTC).date()


def _operation_rows(journal, db, receipts):
    # Read exactly the selected, finished SageMaker stages. Decode individually so
    # one invalid operation cannot mask other holds or appear eligible.
    keys = [
        (r.item.run_id, _job(r.hold["stage"]))
        for r in receipts
        if r.run is not None
        and r.item.status == "needs_evidence"
        and r.profile.compute.backend == "aws-sagemaker"
    ]
    if not keys:
        return {}
    marks = ",".join("(?,?)" for _ in keys)
    rows = db.execute(
        "SELECT o.run_id, o.name, o.body FROM managed_operations o "
        "JOIN managed_runs r ON r.id=o.run_id "
        f"WHERE r.tenant=? AND (o.run_id, o.name) IN ({marks})",
        (journal.tenant, *(value for key in keys for value in key)),
    )
    return {(row["run_id"], row["name"]): row for row in rows}


def _eligibility(journal, operations, receipt, today):
    if receipt.item.status != "needs_evidence":
        return "pending"
    # A Go order's plan proves a reservation, never an observed SageMaker job.
    if receipt.run is None:
        return "check_receipt"
    if receipt.profile.compute.backend != "aws-sagemaker":
        return "other_provider"
    try:
        stage = receipt.hold["stage"]
        key = (receipt.item.run_id, _job(stage))
        op = journal._decode_operation(operations.get(key), *key)
        scope = _receipt_scope(receipt.run, receipt.profile, stage, receipt.hold, op)
    except (ValueError, KeyError, TypeError, AttributeError):
        # Some holds were never dispatched. Never invent a billable resource.
        return "check_receipt"
    if scope.start < today - 14 * DAY:
        return "archived"
    if scope.end > today + DAY:
        return "check_receipt"
    return "today" if scope.end > today else "ready"


def _follow_up(journal, operations, receipt, histories):
    run, stage = receipt.run, receipt.hold["stage"]
    identifier = receipt.item.run_id
    if (
        (identifier, _job(stage)) not in operations
        and identifier in histories
        and managed_cancellation.unstarted(run, stage, histories[identifier])
    ):
        return "before_dispatch"
    if identifier not in histories or stage != "training" or "training_usage" in run["result"]:
        return None
    key = (identifier, _job(stage))
    try:
        op = journal._decode_operation(operations.get(key), *key)
        if op and op["state"] == "observed":
            _resource(receipt.profile.compute.aws, run, "training", op)
            return "missing_training_meter"
    except (ValueError, KeyError, TypeError, AttributeError):
        pass
    return None


def review_page(journal, query: Query):
    """Return only eligibility labels. Resource IDs and usage stay on the host."""
    today = _today()
    try:
        with journal.store.connection() as db:
            db.execute("BEGIN")
            page, receipts = compute_holds.read_snapshot(journal, db, query)
            operations = _operation_rows(journal, db, receipts)
            histories = managed_cancellation.histories(
                db,
                (
                    r.item.run_id
                    for r in receipts
                    if query.review_stops
                    and r.run
                    and r.item.status == "needs_evidence"
                    and r.profile.compute.backend == "aws-sagemaker"
                    and managed_cancellation.canceled(r.run)
                    and "candidate_operations" not in r.run["result"]
                ),
            )
            items = []
            for receipt in receipts:
                status = _eligibility(journal, operations, receipt, today)
                follow_up = None
                if query.review_stops and status == "check_receipt" and receipt.run:
                    follow_up = _follow_up(journal, operations, receipt, histories)
                items.append(
                    Item(
                        **receipt.item.model_dump(), billing_status=status, receipt_check=follow_up
                    )
                )
            result = Page(**page.model_dump(exclude={"items"}), items=items)
            if not result.matches_window(query.after):
                raise ValueError("Incomplete review")
            return result
    except (DatabaseError, ValueError, KeyError, TypeError, AttributeError):
        raise Conflict("Cannot check AWS billing eligibility. Review the compute ledger.") from None


def _batch_scopes(settings, entries):
    with read_ledger(settings) as (journal, db):
        return select_holds(journal, db, entries)[1]


def select_holds(journal, db, entries):
    """Check receipt ownership and cleanup in the caller's ledger snapshot."""
    scopes = []
    saved = None
    for entry in entries:
        identifier, stage = entry.split(":")
        run, _ = journal._row(db, identifier)
        if (
            compute_holds.hold_status(run["phase"], run["result"].get("cleanup_complete"))
            != "needs_evidence"
        ):
            raise Conflict("Confirm shutdown of every run before checking AWS billing")
        if saved is None:
            saved = journal.saved_profile(db, run)
            digest = run["profile_digest"]
        elif run["profile"] != saved.name or run["profile_digest"] != digest:
            raise Conflict("Choose holds from the same saved compute profile")
        scopes.append(_stage(journal, db, run, saved, stage))
    return saved, tuple(scopes)


def billing_batch(
    settings: Settings, entries: list[str], request: Path | None, response: Path | None
):
    if (request is None) != (response is None):
        raise Conflict("Provide both the original --request and its --response for review")
    validate_entries(entries, minimum=2)
    scopes = _batch_scopes(settings, entries)
    query = _query(scopes, batch=True)
    start, end = _window(scopes)
    today = _today()
    if end > today or end - start > 14 * DAY:
        raise Conflict("Choose up to 14 completed UTC days for one AWS query")
    if response is None:
        if start < today - 14 * DAY:
            raise Conflict("Outside the resource query window. Review archived billing evidence.")
        return query
    try:
        report = checked_report(scopes, read_file(request), read_file(response), today)
    except OSError:
        raise Conflict("Cannot open the private AWS billing files") from None
    except (ValueError, TypeError, KeyError, AttributeError, RecursionError):
        raise Conflict("Incomplete or mismatched AWS billing evidence. Keep the holds.") from None
    if _batch_scopes(settings, entries) != scopes:
        raise Conflict("Billing evidence changed during review. Recheck the outstanding holds.")
    return report


def checked_report(scopes, request, response, today):
    """Match the entire payer query, preserving resource order."""
    try:
        if strict_json(request.decode("utf-8")) != _query(scopes, batch=True):
            raise ValueError()
        return _review(scopes, response, today, batch=True)
    except (ValueError, TypeError, KeyError, AttributeError, RecursionError):
        raise Conflict("Incomplete or mismatched AWS billing evidence. Keep the holds.") from None


def validate_entries(entries, *, minimum):
    if (
        not minimum <= len(entries) <= 50
        or any(not re.fullmatch(r"[0-9a-f]{32}:(training|serving)", entry) for entry in entries)
        or len(set(entries)) != len(entries)
    ):
        raise Conflict(f"Choose {minimum} to 50 distinct RUN_ID:training or RUN_ID:serving entries")
