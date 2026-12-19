"""Current source approval for operator-managed copies; no deletion of external artifacts."""

import json
import re
import sqlite3
from uuid import UUID

from . import comparison_traces
from .portable_runtime import content_digest
from .source_data import SourceStore, jsonl, sha
from .store import Conflict, Store, now, record_download
from .traces import TraceService


class SourceBlocked(Conflict):
    pass


class SourceEligibility:
    def __init__(self, settings, store=None):
        self.tenant = settings.tenant
        self.store = store or Store(settings.data_dir)
        comparison_traces.initialize(self.store)
        self.artifacts = SourceStore(settings.data_dir / settings.tenant / "sources")

    @staticmethod
    def _result(state, reason, *, traces=None, expires_at=None):
        return {
            "state": state,
            "usable": state in {"eligible", "independent"},
            "reason": reason,
            "traces": traces or [],
            "expires_at": expires_at,
        }

    def reviewed_source(self, identifier):
        data = self.artifacts.metadata("datasets", identifier)
        if (
            not data.get("reviewed_upload")
            or len(data.get("spec", {}).get("snapshot_ids", [])) != 1
            or data["policy"]["tenant"] != self.tenant
        ):
            raise Conflict("Confirm the original reviewed dataset and its source snapshot.")
        return data

    def withdraw_upload(self, identifier, snapshot, actor):
        """Withdraw this reviewed source and all splits built from the same snapshot."""
        data = self.reviewed_source(identifier)
        if data["spec"]["snapshot_ids"] != [snapshot]:
            raise Conflict("Confirm the original reviewed dataset and its source snapshot.")
        # Serialize with managed run admission. A retry keeps the original actor and time.
        with self.store.connection() as db:
            db.execute("BEGIN IMMEDIATE")
            db.execute(
                "INSERT INTO withdrawn_uploads VALUES (?,?,?,?,?) "
                "ON CONFLICT(tenant, snapshot_id) DO NOTHING",
                (self.tenant, snapshot, identifier, actor, now()),
            )
            return self._import_status(data, db)

    def _import_status(self, manifest, db):
        kind = manifest.get("kind")
        if kind == "environments" and manifest.get("dataset_id"):
            # A disposable Harbor worker receives only the task package. Its
            # parent checks the live upload before and after running the worker.
            if db.execute(
                "SELECT 1 FROM withdrawn_uploads WHERE tenant=? LIMIT 1", (self.tenant,)
            ).fetchone():
                manifest = self.artifacts.metadata("datasets", manifest["dataset_id"])
                kind = "datasets"
        if kind == "snapshots":
            snapshots = [manifest["id"]]
        elif kind == "datasets":
            snapshots = manifest["spec"]["snapshot_ids"]
        else:
            snapshots = []
        if snapshots:
            params = ",".join("?" for _ in snapshots)
            if db.execute(
                f"SELECT 1 FROM withdrawn_uploads WHERE tenant=? AND snapshot_id IN ({params})",
                (self.tenant, *snapshots),
            ).fetchone():
                return self._result(
                    "blocked",
                    "Approval for this upload was withdrawn. New uses and downloads are blocked.",
                )
        return self._result(
            "independent", "Independent import. No live inbox consent link is available."
        )

    def inspect(self, manifest, db=None):
        try:
            if db is None:
                with self.store.connection(timeout=2) as connection:
                    connection.execute("BEGIN")
                    return self.inspect(manifest, connection)
            if manifest.get("trace_source"):
                return self._inspect(manifest, db)
            if manifest.get("spec", {}).get("source_ref", "").startswith("trace-export:"):
                return self._result(
                    "blocked", "Trace source link is missing. Rebuild from the original inbox."
                )
            return self._import_status(manifest, db)
        except (sqlite3.Error, OSError):
            return self._result(
                "unavailable", "Source approval cannot be checked. Retry when storage is available."
            )
        except (KeyError, TypeError, ValueError, AttributeError, RecursionError):
            return self._result(
                "blocked", "Source lineage or approval changed. Rebuild from reviewed traces."
            )

    def _inspect(self, manifest, db):
        source = manifest["trace_source"]
        if manifest["kind"] != "environments" or source["retention"] != "separate-copy":
            raise ValueError()
        reviews = source["reviews"]
        if not isinstance(reviews, list) or not 1 <= len(reviews) <= 100:
            raise ValueError()
        identifiers = [str(UUID(item["trace_id"])) for item in reviews]
        if identifiers != sorted(set(identifiers)):
            raise ValueError()
        owner = db.execute("SELECT tenant FROM trace_owner").fetchone()
        if owner is None or owner["tenant"] != self.tenant:
            raise ValueError()
        receipt = db.execute(
            "SELECT * FROM trace_exports WHERE id=?", (str(UUID(source["export_id"])),)
        ).fetchone()
        if (
            receipt is None
            or json.loads(receipt["trace_ids"]) != identifiers
            or receipt["digest"] != source["snapshot_digest"]
        ):
            raise ValueError()
        states, expiry = [], []
        for identifier in identifiers:
            row = db.execute(
                "SELECT status,expires_at,body FROM traces WHERE id=?", (identifier,)
            ).fetchone()
            state = (
                "missing"
                if row is None
                else "withdrawn"
                if row["status"] == "revoked"
                else "expired"
                if row["expires_at"] <= now() or row["status"] == "expired"
                else "approved"
                if row["status"] == "approved"
                else "not_approved"
            )
            if state == "approved" and comparison_traces.inspect(db, json.loads(row["body"])):
                state = "evaluation_evidence"
            states.append({"id": identifier, "state": state})
            if row is not None:
                expiry.append(row["expires_at"])
        if any(item["state"] != "approved" for item in states):
            return self._result(
                "blocked",
                comparison_traces.BOUNDARY
                if any(item["state"] == "evaluation_evidence" for item in states)
                else "Source traces were withdrawn, expired or are no longer approved. "
                "Choose new reviewed data before using this copy.",
                traces=states,
                expires_at=min(expiry) if expiry else None,
            )
        content = TraceService._export_content(db, receipt["name"], identifiers)
        expected_reviews = [
            {
                "trace_id": record["id"],
                "capture_digest": record["digest"],
                "review_digest": record["review"]["review_digest"],
                "reviewed_at": record["review"]["at"],
                "reviewed_by": record["review"]["actor"],
            }
            for record in content["lineage"]
        ]
        if (
            content_digest(content) != source["snapshot_digest"]
            or reviews != expected_reviews
            or manifest["spec"] != content["spec"]
            or manifest["policy"] != content["spec"]["policy"]
            or manifest["policy"]["tenant"] != self.tenant
            or manifest["evidence_kind"] != content["spec"]["evidence_kind"]
            or manifest["source_sha256"] != sha(jsonl(content["tasks"]))
        ):
            raise ValueError()
        return self._result(
            "eligible",
            "Linked source approvals are current.",
            traces=states,
            expires_at=min(expiry),
        )

    def require(self, manifest, db=None):
        status = self.inspect(manifest, db)
        if not status["usable"]:
            raise SourceBlocked(status["reason"])
        return status

    def authorize_download(self, manifest, filename, actor, db):
        status = self.require(manifest, db)
        record_download(db, self.tenant, manifest["kind"], manifest["id"], filename, actor)
        for item in status["traces"]:
            TraceService._event(
                db,
                item["id"],
                "artifact_download_authorized",
                actor,
                {"artifact_id": manifest["id"], "file": filename},
            )
        return status

    def plan_source(self, plan):
        """Resolve linked provenance and recognizable local managed paths."""
        if plan["spec"]["kind"] not in {"training", "evaluation"}:
            return None
        source = plan.get("provenance", {}).get("source")
        if source:
            manifest = self.artifacts.load(source["kind"], source["id"])
            if (
                source["trace_source"] != manifest.get("trace_source")
                or source["sha256"] != manifest["files"].get(source["file"])
                or plan["spec"]["dataset_sha256"] != source["sha256"]
                or plan["spec"]["dataset_path"] != f"/datasets/{source['id']}/{source['file']}"
            ):
                raise SourceBlocked("Training source differs from the reviewed data version.")
            return manifest
        match = re.fullmatch(r"/datasets/([a-f0-9]{64})/([^/]+)", plan["spec"]["dataset_path"])
        if match:
            for kind in ("environments", "datasets"):
                if self.artifacts._folder(kind, match[1]).exists():
                    manifest = self.artifacts.load(kind, match[1])
                    if manifest["files"].get(match[2]) != plan["spec"]["dataset_sha256"]:
                        raise SourceBlocked("Training file differs from the managed data version.")
                    return manifest
            raise SourceBlocked("Managed data version is unavailable; restore its source lineage.")
        return None

    def require_plan(self, plan, db=None):
        try:
            manifest = self.plan_source(plan)
        except (OSError, ValueError, KeyError, TypeError):
            raise SourceBlocked(
                "Training source is unavailable or changed; choose reviewed data."
            ) from None
        return self.require(manifest, db) if manifest is not None else None

    def inspect_plan(self, plan):
        try:
            return self.require_plan(plan)
        except SourceBlocked as error:
            return self._result("blocked", str(error))
