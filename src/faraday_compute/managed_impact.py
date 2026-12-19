"""Shared read-only run and file inventory for operator source reports."""

from .managed_store import TERMINAL


def managed_uses(db, journal, linked, errors):
    items = []
    for row in db.execute(
        "SELECT id FROM managed_runs WHERE tenant=? ORDER BY rowid DESC", (journal.tenant,)
    ):
        try:
            run = journal.get(row["id"], db)
            source = run["source"]
            if source["id"] not in linked.get(source["kind"], {}):
                continue
            actor = db.execute(
                "SELECT actor FROM managed_events WHERE run_id=? "
                "AND action='submitted' ORDER BY seq LIMIT 1",
                (run["id"],),
            ).fetchone()
            endpoint = db.execute(
                "SELECT m.endpoint,e.enabled FROM managed_endpoints m "
                "LEFT JOIN inference_endpoints e "
                "ON m.endpoint=e.name WHERE m.run_id=?",
                (run["id"],),
            ).fetchone()
            items.append(
                {
                    "id": run["id"],
                    "name": run["request"]["name"],
                    "source_id": source["id"],
                    "submitted_by": actor["actor"] if actor else None,
                    "created_at": run["created_at"],
                    "phase": run["phase"],
                    "requires_review": run["phase"] not in TERMINAL
                    or bool(endpoint and endpoint["enabled"]),
                    "serving_from": run.get("serving_from", {}).get("run_id"),
                    "checkpoint_sha256": run["result"].get("artifact", {}).get("sha256"),
                    "endpoint": endpoint["endpoint"] if endpoint else None,
                    "endpoint_enabled": bool(endpoint and endpoint["enabled"]),
                }
            )
        except (ValueError, KeyError, TypeError, AttributeError):
            errors.add("Some managed runs could not be checked.")
    return items


def download_authorizations(db, tenant, ids):
    for kind, identifiers in ids.items():
        for identifier in sorted(identifiers):
            for row in db.execute(
                "SELECT filename, actor, authorized_at FROM download_authorizations "
                "WHERE tenant=? AND kind=? AND artifact_id=? ORDER BY rowid",
                (tenant, kind, identifier),
            ):
                yield {"kind": kind, "id": identifier, **dict(row)}
