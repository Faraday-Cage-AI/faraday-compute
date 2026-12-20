"""Bounded inventory of managed copies; never an erasure or cancellation receipt."""

import json
import re
from itertools import islice

from .managed_impact import download_authorizations, managed_uses
from .store import Conflict, now
from .traces import MAX_EXPORTS, TraceService


def _export_history(db, identifier, result, limit):
    # Only expose actor and time, never the capture, correction or reason.
    events = db.execute(
        "SELECT at,action,actor,detail FROM trace_events WHERE trace_id=? AND "
        "action IN ('captured','approve','reject','revoked','expired','exported') ORDER BY seq",
        (identifier,),
    )
    creators = {}
    for event in events:
        if event["action"] != "exported":
            result["decisions"].append({k: event[k] for k in ("at", "action", "actor")})
            continue
        try:
            creators[json.loads(event["detail"])["export_id"]] = event["actor"]
        except (ValueError, TypeError, KeyError):
            result["errors"].append("An export event could not be inspected.")

    # Exports have a hard workspace cap. Filter before applying the view
    # limit so newer, unrelated receipts cannot displace this trace.
    exports = db.execute(
        "SELECT id,created_at,trace_ids FROM trace_exports ORDER BY rowid DESC LIMIT ?",
        (MAX_EXPORTS + 1,),
    )
    linked_exports = set()
    for index, export in enumerate(exports):
        if index == MAX_EXPORTS:
            result["truncated"] = True
            break
        try:
            identifiers = json.loads(export["trace_ids"])
            if not isinstance(identifiers, list):
                raise ValueError()
            if identifier not in identifiers:
                continue
            linked_exports.add(export["id"])
            if len(result["exports"]) >= limit:
                result["truncated"] = True
                continue
            result["export_ids"].append(export["id"])
            result["exports"].append(
                {
                    "id": export["id"],
                    "created_at": export["created_at"],
                    "created_by": creators.get(export["id"]),
                }
            )
        except (ValueError, TypeError):
            result["errors"].append("An export receipt could not be inspected.")

    return linked_exports


def trace_impact(eligibility, identifier, limit=200, *, journal=None):
    if journal is not None and (
        eligibility.tenant != journal.tenant
        or eligibility.store.database is not journal.store.database
        or eligibility.store.schema != journal.store.schema
    ):
        raise Conflict("Managed runs belong to another workspace")
    identifier = str(identifier)
    result = {
        "trace_id": identifier,
        "checked_at": now(),
        "environments": [],
        "learning_drafts": [],
        "job_plans": [],
        "export_ids": [],
        "exports": [],
        "managed_runs": [],
        "decisions": [],
        "errors": [],
        "truncated": False,
        "boundary": (
            "Check active jobs until they stop. Review saved checkpoints, backups and "
            "external copies separately. File authorizations cannot confirm delivery or deletion."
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
        linked_exports = _export_history(db, identifier, result, limit)

        # Scan actual packages too: a crash may publish files before its build audit commits.
        directory = eligibility.artifacts.directory / "environments"
        try:
            entries = list(islice(directory.iterdir(), limit + 1))
        except FileNotFoundError:
            entries = []
        except OSError:
            entries = []
            result["errors"].append("Some environments could not be inspected.")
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

        # Audited builds remain relevant even when an environment is missing.
        if journal is not None:
            errors = set()
            result["managed_runs"] = managed_uses(db, journal, {"environments": known}, errors)
            result["errors"].extend(sorted(errors))
        files = {
            "trace_exports": linked_exports,
            "environments": known,
            "models": [run["id"] for run in result["managed_runs"]],
        }
        approvals = download_authorizations(db, eligibility.tenant, files)
        result["download_authorizations"] = list(islice(approvals, limit))
        if next(approvals, None) is not None:
            result["truncated"] = True
        if len(result["managed_runs"]) > limit:
            result["truncated"] = True
            result["managed_runs"] = sorted(
                result["managed_runs"], key=lambda run: not run["requires_review"]
            )[:limit]
    result["errors"] = sorted(set(result["errors"]))
    return result
