"""Explicit, previewed copies of reviewed traces into local workflow environments."""

import json

from .connectors import strict_json
from .environment_data import validate_task
from .environment_models import EnvironmentSpec
from .portable_runtime import content_digest
from .source_data import jsonl, normalize
from .source_eligibility import SourceEligibility
from .store import Conflict, now
from .trace_models import TraceEnvironmentBuild, TraceExport


class TraceEnvironments:
    def __init__(self, traces, artifacts):
        self.traces = traces
        self.artifacts = artifacts

    def _snapshot(self, db, spec):
        identifiers = sorted(str(i) for i in spec.trace_ids)
        rows = [self.traces._row(db, identifier) for identifier in identifiers]
        at = now()
        if any(row["expires_at"] <= at for row in rows):
            raise Conflict("Select approved, unexpired traces before building an environment")
        content = self.traces._export_content(db, spec.name, identifiers)
        return content, min(row["expires_at"] for row in rows)

    def _prepare(self, db, spec):
        content, source_expiry = self._snapshot(db, spec)
        receipt = self.traces.export_receipt(spec, content)
        environment_spec = EnvironmentSpec.model_validate(content["spec"])
        metadata, files = self.artifacts.prepare_environment(
            environment_spec, jsonl(content["tasks"]).decode(), require_partitions=False
        )
        metadata["trace_source"] = {
            "export_id": receipt["id"],
            "snapshot_digest": receipt["digest"],
            "retention": "separate-copy",
            "reviews": [
                {
                    "trace_id": record["id"],
                    "capture_digest": record["digest"],
                    "review_digest": record["review"]["review_digest"],
                    "reviewed_at": record["review"]["at"],
                    "reviewed_by": record["review"]["actor"],
                }
                for record in content["lineage"]
            ],
        }
        manifest = self.artifacts.manifest("environments", metadata, files)
        blockers = [
            f"No {split} tasks. Add independently reviewed business groups; keep the split seed."
            for split, count in metadata["counts"].items()
            if not count
        ]
        plan = {
            "selection": {"name": spec.name, "trace_ids": receipt["trace_ids"]},
            "environment_id": manifest["id"],
            "snapshot_digest": receipt["digest"],
            "export_id": receipt["id"],
            "counts": metadata["counts"],
            "group_counts": metadata["group_counts"],
            "task_count": metadata["task_count"],
            "tool_names": metadata["tool_names"],
            "evidence_kind": metadata["evidence_kind"],
            "policy": metadata["policy"],
            "source_expires_at": source_expiry,
            "ready": not blockers,
            "blockers": blockers,
            "files": sorted(files),
            "model_requests": 0,
        }
        plan["digest"] = content_digest(plan)
        return plan, content, metadata, files

    def preview(self, spec: TraceExport):
        with self.traces.store.connection() as db:
            db.execute("BEGIN")
            plan, _, _, _ = self._prepare(db, spec)
        return plan

    def updates(self, identifier):
        """Preview newer reviews without changing the active package or starting a job."""
        manifest = self.artifacts.load("environments", identifier)
        if not manifest.get("trace_source"):
            raise Conflict("Choose an environment built from the trace inbox")
        reviews = manifest["trace_source"]["reviews"]
        eligibility = SourceEligibility(self.traces.settings, self.traces.store)
        with self.traces.store.connection() as db:
            db.execute("BEGIN")
            eligibility.require(manifest, db)
            ids = [r["trace_id"] for r in reviews]
            first = self.traces._record(self.traces._row(db, ids[0]), db=db)
            workflow = first["body"]["workflow"]
            known = {
                normalize(task["input"])
                for split in ("train", "dev", "test")
                for task in self.artifacts.tasks(identifier, split)
            }
            candidates = {}
            duplicates = 0
            rows = db.execute(
                "SELECT * FROM traces WHERE project=? AND status='approved' AND expires_at>? "
                "AND json_extract(review,'$.at')>? AND json_extract(body,'$.workflow')=? "
                "AND json_extract(body,'$.evidence_kind')=? ORDER BY rowid LIMIT 201",
                (
                    manifest["policy"]["project"],
                    now(),
                    max(r["reviewed_at"] for r in reviews),
                    workflow,
                    manifest["evidence_kind"],
                ),
            )
            for index, row in enumerate(rows):
                if index == 200:
                    raise Conflict("More than 200 recent approvals. Select a batch in Trace inbox")
                record = self.traces._record(row, db=db)
                if (
                    record["status"] != "approved"
                    or record.get("comparison")
                    or record["body"]["consent"]["policy"] != manifest["policy"]
                    or record["review"]["metric"] != manifest["metric"]
                ):
                    continue
                key = normalize(self.traces._task(record)["input"])
                if key in known:
                    duplicates += 1
                else:
                    candidates.setdefault(key, []).append(record["id"])
            # Exclude every ambiguous new prompt. Choosing its newest answer could
            # silently change the label or the independent group.
            fresh = [bucket[0] for bucket in candidates.values() if len(bucket) == 1]
            duplicates += sum(len(bucket) for bucket in candidates.values() if len(bucket) > 1)
            if len(ids) + len(fresh) > 100:
                raise Conflict("More than 100 examples. Select a new batch in Trace inbox")
            plan = None
            if fresh:
                spec = TraceExport(name=manifest["spec"]["name"], trace_ids=ids + fresh)
                plan, _, _, _ = self._prepare(db, spec)
            return {"added": len(fresh), "duplicates": duplicates, "plan": plan}

    def import_export(self, export_id, spec, content, actor="local-operator"):
        """Reconnect downloaded trace inputs without discarding their original consent link."""
        if len(content.encode()) > 8 * 1024 * 1024:
            raise ValueError("Use a workflow export of at most 8 MiB")
        with self.traces.store.connection() as db:
            db.execute("BEGIN")
            receipt = db.execute(
                "SELECT * FROM trace_exports WHERE id=?", (str(export_id),)
            ).fetchone()
            if receipt is None:
                raise Conflict("Open the original inbox to reconnect this trace export")
            selected = TraceExport(name=receipt["name"], trace_ids=json.loads(receipt["trace_ids"]))
            snapshot, _ = self._snapshot(db, selected)
            if content_digest(snapshot) != receipt["digest"]:
                raise Conflict("Trace export changed; build again from reviewed traces")
            try:
                tasks = [
                    validate_task(strict_json(line))
                    for line in content.splitlines()
                    if line.strip()
                ]
            except (ValueError, KeyError, TypeError, RecursionError):
                raise ValueError("Use the original reviewed trace export files") from None
            if (
                spec.model_dump(mode="json") != snapshot["spec"]
                or sorted(tasks, key=lambda task: task["id"]) != snapshot["tasks"]
            ):
                raise Conflict("Imported content differs from the original reviewed trace export")
        plan = self.preview(selected)
        return self.build(
            TraceEnvironmentBuild(
                **selected.model_dump(), approved_plan=plan["digest"], acknowledge_copy=True
            ),
            actor,
        )

    def build(self, request: TraceEnvironmentBuild, actor="local-operator"):
        if request.acknowledge_copy is not True:
            raise ValueError("Acknowledge the environment's separate retention before building")
        spec = TraceExport(name=request.name, trace_ids=request.trace_ids)
        # Commit an export receipt before publication. A crash between filesystem and
        # database commits can leave a complete artifact; its durable source receipt remains.
        with self.traces.store.connection() as db:
            db.execute("BEGIN IMMEDIATE")
            plan, content, metadata, files = self._prepare(db, spec)
            if plan["digest"] != request.approved_plan:
                raise Conflict("The environment preview changed. Preview and approve it again")
            if not plan["ready"]:
                raise Conflict("Add independent groups for train, dev and test before building")
            receipt = self.traces._register_export(db, spec, content, actor)

        with self.traces.store.connection() as db:
            db.execute("BEGIN IMMEDIATE")
            # Recheck at publication and serialize against review/withdrawal. Neither
            # a stale browser preview nor an old export receipt authorizes a new copy.
            current, _ = self._snapshot(db, spec)
            if content_digest(current) != receipt["digest"]:
                raise Conflict("The reviewed source changed. Preview it again")
            manifest = self.artifacts._write("environments", metadata, files)
            detail = {"environment_id": manifest["id"], "export_id": receipt["id"]}
            for trace_id in receipt["trace_ids"]:
                exists = db.execute(
                    "SELECT 1 FROM trace_events WHERE trace_id=? AND action='environment_built' "
                    "AND detail=?",
                    (trace_id, json.dumps(detail)),
                ).fetchone()
                if not exists:
                    self.traces._event(db, trace_id, "environment_built", actor, detail)
        return manifest
