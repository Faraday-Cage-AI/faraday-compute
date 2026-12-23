"""Review and optionally record one operator-approved SageMaker charge set.

Per Datta, Roma FC-19 and FC-63, Dec 22, 2026. Keep payer files on the
operator host. A billing report by itself never authorizes a ledger change.
"""

from decimal import ROUND_HALF_UP, Decimal
from pathlib import Path

from . import managed_billing_batch as batch
from .aws_cur import Invoice, delivery
from .config import Settings
from .db import DatabaseError
from .inference_budget import dollars
from .managed_aws_billing import DAY, _window
from .managed_charge_review import read_ledger
from .managed_files import read_file
from .managed_models import ManagedProfile
from .managed_store import ManagedStore
from .source_data import encode, sha
from .store import Conflict, Store


def _plan(journal, db, entries, request, response, connected_profile):
    profile, scopes = batch.select_holds(journal, db, entries)
    if connected_profile and connected_profile.customer_cloud != profile.customer_cloud:
        raise Conflict("Review charges on the operator for the saved compute account")
    start, end = _window(scopes)
    today = batch._today()
    if isinstance(response, Invoice):
        report = response.report(scopes, today)
    else:
        if end > today or end - start > 14 * DAY:
            raise Conflict("Review up to 14 completed UTC days from the original billing files")
        report = batch.checked_report(scopes, request, response, today)
    if report["status"] != "review":
        raise Conflict("Every stage needs final matched usage. Check the AWS billing report.")
    total = Decimal(0)
    for item, scope in zip(report["items"], scopes, strict=True):
        # The ledger stores microdollars. Show the original and rounded amount
        # per stage, then sum the exact amounts the operator would record.
        raw = Decimal(item["unblended_usage_usd"])
        charge = raw.quantize(Decimal("0.000001"), rounding=ROUND_HALF_UP)
        if not charge or raw > 1_000_000:
            raise Conflict("An AWS charge is outside the ledger range. Review it separately.")
        total += charge
        item.update(held_usd=dollars(scope.held_micro), charge_usd=str(charge))
    held = dollars(sum(scope.held_micro for scope in scopes))
    report.update(
        tenant=journal.tenant,
        project=profile.project,
        profile=profile.name,
        customer_compute=profile.customer_cloud.summary() if profile.customer_cloud else None,
        account_suffix=profile.compute.aws.account_id[-4:],
        region=profile.compute.aws.region,
        held_usd=held,
        hold_minus_charge_usd=format(Decimal(held) - total, ".6f"),
        charge_usd=str(total),
        request_sha256=sha(request),
    )
    # Bind even changes that leave the displayed amounts or AWS query intact.
    report["approval_sha256"] = sha(
        encode(
            {
                "operation": "settle-aws-v1",
                "schema": journal.store.schema,
                "bindings": [scope.binding_sha256 for scope in scopes],
                "preview": report,
            }
        )
    )
    return report


def settle_aws(
    settings: Settings,
    entries: list[str],
    request: Path,
    response: Path,
    *,
    approve_final_charges: str | None = None,
    connected_profile: ManagedProfile | None = None,
):
    """Require the exact reviewed digest. No cloud access or implicit retry."""
    batch.validate_entries(entries, minimum=1)
    try:
        # Read once outside the transaction. Changes between preview and
        # approval affect the digest. No file is reopened after verification.
        files = read_file(request), read_file(response)
    except (ValueError, OSError, RuntimeError):
        raise Conflict("Check the two private AWS billing files on the operator host.") from None

    return _settle(settings, entries, files, approve_final_charges, connected_profile)


def settle_export(
    settings, entries, manifest, parts, *, approve_final_charges=None, connected_profile=None
):
    """Use only complete, final CUR 2.0 exports on the trusted operator."""
    batch.validate_entries(entries, minimum=1)
    files = delivery(manifest, parts)
    return _settle(settings, entries, files, approve_final_charges, connected_profile)


def _settle(settings, entries, files, approve_final_charges, connected_profile):
    if approve_final_charges is None:
        with read_ledger(settings) as (journal, db):
            plan = _plan(journal, db, entries, *files, connected_profile)
            return {
                **plan,
                "next_step": (
                    "Verify the payer, coverage and final amounts before credits. "
                    "To record all stages, repeat with --approve-final-charges "
                    "and the reviewed approval_sha256."
                ),
            }

    try:
        # No controller, provider checks, migrations or storage backfill.
        journal = ManagedStore(Store(settings), settings.tenant, backfill_archives=False)
        with journal.store.connection() as db:
            db.execute("BEGIN IMMEDIATE")
            plan = _plan(journal, db, entries, *files, connected_profile)
            if plan["approval_sha256"] != approve_final_charges:
                raise Conflict("AWS review changed. Review the current holds and files again.")
            for item in plan["items"]:
                evidence = (
                    f"aws-settlement:{approve_final_charges}"
                    f":request:{plan['request_sha256']}:response:{plan['response_sha256']}"
                    f":unblended-usd:{item['unblended_usage_usd']}"
                )
                journal.reconcile_in(
                    db,
                    item["run_id"],
                    item["stage"],
                    Decimal(item["charge_usd"]),
                    evidence,
                    item["expected_revision"],
                    "local-operator",
                )
        return {**plan, "status": "recorded", "ledger_changed": True}
    except Conflict:
        raise
    except (DatabaseError, RuntimeError, ValueError, KeyError, TypeError, AttributeError):
        raise Conflict("Cannot confirm settlement. Check the ledger before trying again.") from None
