"""Read-only links from an exact environment version to its saved work."""

from .db import DatabaseError
from .service import digest_for
from .store import now

LIMIT = 50


class EnvironmentActivity:
    def __init__(self, environments, drafts):
        self.environments = environments
        self.drafts = drafts
        self.service = drafts.service
        self.store = environments.store

    def _selection(self, table, predicate, parameters):
        # table and predicate are internal constants. CASE keeps malformed rows
        # from breaking JSON extraction; missing records must not look like none.
        with self.store.connection() as db:
            rows = db.execute(
                f"SELECT id FROM {table} WHERE CASE WHEN json_valid(body) "
                f"THEN ({predicate}) ELSE false END ORDER BY rowid DESC LIMIT ?",
                (*parameters, LIMIT + 1),
            ).fetchall()
            damaged = db.execute(
                f"SELECT EXISTS(SELECT 1 FROM {table} WHERE NOT json_valid(body))"
            ).fetchone()[0]
        return rows, bool(damaged)

    def _collection(self, table, predicate, parameters, load):
        result = {"items": [], "errors": [], "truncated": False, "unreadable_records": False}
        try:
            rows, damaged = self._selection(table, predicate, parameters)
        except DatabaseError:
            return {**result, "unavailable": True}
        result.update(truncated=len(rows) > LIMIT, unreadable_records=damaged)
        for row in rows[:LIMIT]:
            try:
                result["items"].append(load(row["id"]))
            except (ValueError, KeyError, TypeError, OSError, DatabaseError):
                result["errors"].append({"id": row["id"], "error": "Record unavailable or changed"})
        return result

    def get(self, identifier):
        environment = self.environments.detail(identifier)
        if environment["policy"]["tenant"] != self.environments.tenant:
            raise KeyError(identifier)
        tenant = self.environments.tenant

        def comparison(identifier_):
            record = self.environments.report(identifier_)
            if record["id"] != identifier_ or record["plan"]["environment_id"] != identifier:
                raise ValueError("Comparison source changed")
            return {
                "id": record["id"],
                "created_at": record["created_at"],
                "state": (record.get("execution") or {}).get("state", record["status"]),
                "split": record["plan"]["spec"]["split"],
                "protocol": record["plan"]["spec"]["protocol"],
                "evidence_kind": record["plan"]["evidence_kind"],
                "models": record["plan"]["spec"]["models"],
                "summary": record["summary"],
                "responses_received": record["responses_received"],
                "maximum_model_requests": record["plan"]["maximum_model_requests"],
                "request_costs": record["request_costs"],
            }

        cache = {}

        def draft(identifier_):
            record = self.drafts.get(identifier_, source_cache=cache)
            source = record["source"]
            if (
                not source
                or source["kind"] != "environments"
                or source["id"] != identifier
                or record["spec"]["source"] != {"kind": "environments", "id": identifier}
            ):
                raise ValueError("Draft source changed")
            return {
                key: record[key]
                for key in ("id", "revision", "updated_at", "spec", "missing", "plan_id", "status")
            }

        def plan(identifier_):
            record = self.service.get(identifier_)
            spec = record["spec"]
            filename = spec["dataset_path"].removeprefix(f"/datasets/{identifier}/")
            provenance = record.get("provenance")
            if (
                record["id"] != identifier_
                or spec["kind"] != "training"
                or spec["dataset_path"] != f"/datasets/{identifier}/{filename}"
                or environment["files"].get(filename) != spec["dataset_sha256"]
                or digest_for(spec, record["manifests"], record["target_context"], provenance)
                != record["digest"]
                or (
                    provenance
                    and (
                        provenance["source"]["id"] != identifier
                        or provenance["source"]["kind"] != "environments"
                        or provenance["source"]["sha256"] != spec["dataset_sha256"]
                    )
                )
            ):
                raise ValueError("Job plan source or integrity changed")
            return {
                "id": record["id"],
                "created_at": record["created_at"],
                "name": spec["name"],
                "method": spec["method"],
                "status": record["status"],
                "draft_id": provenance.get("learning_draft_id") if provenance else None,
                "draft_revision": provenance.get("revision") if provenance else None,
                "compute_budget": spec.get("compute_budget"),
            }

        comparisons = self._collection(
            "environment_benchmarks",
            "json_extract(body, '$.plan.environment_id') = ?",
            (identifier,),
            comparison,
        )
        drafts = self._collection(
            "training_drafts",
            "tenant = ? AND json_extract(body, '$.spec.source.kind') = 'environments' "
            "AND json_extract(body, '$.spec.source.id') = ?",
            (tenant, identifier),
            draft,
        )
        plans = self._collection(
            "plans",
            "json_extract(body, '$.spec.tenant') = ? "
            "AND json_extract(body, '$.spec.kind') = 'training' "
            "AND json_extract(body, '$.spec.dataset_path') LIKE ?",
            (tenant, f"/datasets/{identifier}/%"),
            plan,
        )
        return {
            "environment_id": identifier,
            "checked_at": now(),
            "source_eligibility": self.environments.eligibility.inspect(environment),
            "comparisons": comparisons,
            "drafts": drafts,
            "plans": plans,
            "compute": {
                "cluster_configured": bool(self.service.settings.context),
                "writes_enabled": self.service.settings.apply_enabled,
                "live_status_checked": False,
            },
            "meaning": (
                "Saved activity for this exact data version. Reads do not contact models or "
                "clusters. Drafts, approvals and submitted plans are not completed training "
                "or verified serving. Lists are recent records, not a complete audit."
            ),
        }
