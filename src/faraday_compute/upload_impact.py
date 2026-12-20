"""Operator inventory for a reviewed source. Never load rows, tokens or model files."""

import re

from .managed_impact import download_authorizations, managed_uses
from .store import Conflict, now


def _linked_files(eligibility, snapshot, errors):
    # Manifests are content addressed. Match on snapshot IDs, never on display names
    # or the current page of the workspace inventory.
    linked = {}
    for kind in ("datasets", "environments"):
        directory = eligibility.artifacts.directory / kind
        linked[kind] = {}
        try:
            paths = sorted(directory.iterdir())
        except FileNotFoundError:
            continue
        except OSError:
            errors.add(f"Some {kind} could not be checked.")
            continue
        for path in paths:
            if not re.fullmatch(r"[0-9a-f]{64}", path.name):
                continue
            try:
                item = eligibility.artifacts.metadata(kind, path.name)
                if item["policy"]["tenant"] != eligibility.tenant:
                    continue
                if kind == "datasets":
                    if snapshot not in item["spec"]["snapshot_ids"]:
                        continue
                elif item.get("dataset_id") not in linked["datasets"]:
                    continue
                linked[kind][path.name] = {
                    "id": path.name,
                    "name": item["spec"]["name"],
                    "derived_from": item.get("dataset_id")
                    or item.get("training_variants", {}).get("source_dataset")
                    or item.get("training_review", {}).get("source_dataset"),
                }
            except (ValueError, OSError, KeyError, TypeError, AttributeError):
                errors.add(f"Some {kind} could not be checked.")
    return linked


def upload_impact(eligibility, journal, identifier):
    if (
        eligibility.tenant != journal.tenant
        or eligibility.store.database is not journal.store.database
        or eligibility.store.schema != journal.store.schema
    ):
        raise Conflict("Managed runs belong to another workspace")
    source = eligibility.reviewed_source(identifier)
    snapshot = source["spec"]["snapshot_ids"][0]
    checked_at = now()
    errors = set()
    linked = _linked_files(eligibility, snapshot, errors)
    if identifier not in linked["datasets"]:
        errors.add("The original dataset was unavailable during the scan.")
        # The explicit source manifest was already verified even if directory
        # listing failed. Still report direct jobs and authorizations.
        linked["datasets"][identifier] = {
            "id": identifier,
            "name": source["spec"]["name"],
            "derived_from": None,
        }
    with eligibility.store.connection() as db:
        db.execute("BEGIN")
        withdrawal = db.execute(
            "SELECT dataset_id,actor,withdrawn_at FROM withdrawn_uploads "
            "WHERE tenant=? AND snapshot_id=?",
            (eligibility.tenant, snapshot),
        ).fetchone()
        runs = managed_uses(db, journal, linked, errors)
        ids = {**linked, "snapshots": [snapshot], "models": [r["id"] for r in runs]}
        downloads = list(download_authorizations(db, eligibility.tenant, ids))
    return {
        "checked_at": checked_at,
        "dataset_id": identifier,
        "snapshot_id": snapshot,
        "project": source["policy"]["project"],
        "approved_by": source["sources"][0]["policy"]["approved_by"],
        "withdrawal": dict(withdrawal) if withdrawal else None,
        "retention_until": None,
        "datasets": list(linked["datasets"].values()),
        "environments": list(linked["environments"].values()),
        "managed_runs": runs,
        "download_authorizations": downloads,
        "errors": sorted(errors),
        "boundary": (
            "Studio keeps these files for audit with no scheduled deletion. "
            "Studio records file authorizations. Delivery is unconfirmed. "
            "Earlier downloads, backups and external copies need separate review."
        ),
    }
