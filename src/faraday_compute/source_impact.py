"""Bounded inventory of managed copies; never an erasure or cancellation receipt."""

import json
import re
from itertools import islice

from .store import now
from .traces import TraceService


def trace_impact(eligibility, identifier, limit=200):
    identifier = str(identifier)
    result = {
        "trace_id": identifier,
        "checked_at": now(),
        "environments": [],
        "learning_drafts": [],
        "job_plans": [],
        "export_ids": [],
        "errors": [],
        "truncated": False,
        "boundary": (
            "Withdrawal or expiry blocks new managed use. Files remain on disk. "
            "Already-authorized requests, running jobs, downloads, models and backups "
            "need separate review; this inventory does not cancel or erase them."
        ),
    }

    def linked(source):
        return any(r["trace_id"] == identifier for r in (source or {}).get("reviews", []))

    with eligibility.store.connection() as db:
        db.execute("BEGIN")
        owner = db.execute("SELECT tenant FROM trace_owner").fetchone()
        if owner is None or owner["tenant"] != eligibility.tenant:
            raise KeyError(identifier)
        row = TraceService._row(db, identifier)
        result["trace_status"] = row["status"]
        result["expires_at"] = row["expires_at"]
        result["source_usable"] = row["status"] == "approved" and row["expires_at"] > now()
        exports = db.execute(
            "SELECT id,trace_ids FROM trace_exports ORDER BY rowid DESC LIMIT ?", (limit + 1,)
        ).fetchall()
        result["truncated"] = len(exports) > limit
        for export in exports[:limit]:
            try:
                identifiers = json.loads(export["trace_ids"])
                if not isinstance(identifiers, list):
                    raise ValueError()
                if identifier in identifiers:
                    result["export_ids"].append(export["id"])
            except (ValueError, TypeError):
                result["errors"].append("An export receipt could not be inspected.")

        # Scan actual packages too: a crash may publish files before its build audit commits.
        directory = eligibility.artifacts.directory / "environments"
        entries = list(islice(directory.iterdir(), limit + 1)) if directory.exists() else []
        result["truncated"] |= len(entries) > limit
        built = db.execute(
            "SELECT detail FROM trace_events WHERE trace_id=? AND action='environment_built' "
            "ORDER BY seq DESC LIMIT ?",
            (identifier, limit + 1),
        ).fetchall()
        result["truncated"] |= len(built) > limit
        known, found = set(), set()
        for event in built[:limit]:
            try:
                key = json.loads(event["detail"])["environment_id"]
                if not isinstance(key, str) or not re.fullmatch(r"[a-f0-9]{64}", key):
                    raise ValueError()
                known.add(key)
            except (ValueError, KeyError, TypeError):
                result["errors"].append("A build receipt could not be inspected.")
        for entry in entries[:limit]:
            try:
                manifest = eligibility.artifacts.load("environments", entry.name)
                if linked(manifest.get("trace_source")):
                    known.add(manifest["id"])
                    found.add(manifest["id"])
                    result["environments"].append(
                        {
                            "id": manifest["id"],
                            "name": manifest["spec"]["name"],
                            "source_eligibility": eligibility.inspect(manifest, db),
                        }
                    )
            except (OSError, ValueError, KeyError, TypeError, AttributeError):
                result["errors"].append("An environment could not be inspected.")

        if known - found:
            result["errors"].append("An audited environment could not be inspected.")

        def matches(source, path=""):
            return (
                linked((source or {}).get("trace_source"))
                or (source or {}).get("id") in known
                or any(path.startswith(f"/datasets/{key}/") for key in known)
            )

        tables = {
            r["name"]
            for r in db.execute(
                "SELECT table_name AS name FROM information_schema.tables "
                "WHERE table_schema=current_schema()"
            )
        }
        if "training_drafts" in tables:
            drafts = db.execute(
                "SELECT id,body FROM training_drafts WHERE tenant=? ORDER BY rowid DESC LIMIT ?",
                (eligibility.tenant, limit + 1),
            ).fetchall()
            result["truncated"] |= len(drafts) > limit
            for draft in drafts[:limit]:
                try:
                    body = json.loads(draft["body"])
                    if matches(body.get("source")):
                        result["learning_drafts"].append(
                            {
                                "id": draft["id"],
                                "name": body["spec"]["name"],
                                "revision": body["revision"],
                            }
                        )
                except (ValueError, KeyError, TypeError, AttributeError):
                    result["errors"].append("A learning draft could not be inspected.")
        plans = db.execute(
            "SELECT * FROM plans ORDER BY rowid DESC LIMIT ?", (limit + 1,)
        ).fetchall()
        result["truncated"] |= len(plans) > limit
        for plan in plans[:limit]:
            try:
                body = json.loads(plan["body"])
                if body["spec"]["tenant"] != eligibility.tenant:
                    continue
                if matches(
                    body.get("provenance", {}).get("source"), body["spec"].get("dataset_path", "")
                ):
                    result["job_plans"].append(
                        {
                            "id": plan["id"],
                            "name": body["spec"]["name"],
                            "status": plan["status"],
                            "requires_run_review": plan["status"] not in {"draft", "approved"},
                        }
                    )
            except (ValueError, KeyError, TypeError, AttributeError):
                result["errors"].append("A job plan could not be inspected.")
    result["errors"] = sorted(set(result["errors"]))
    return result
