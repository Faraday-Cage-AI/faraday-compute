"""Bounded, consented trace inbox with immutable review and export lineage."""

import io
import json
import uuid
import zipfile
from datetime import datetime, timedelta

from . import comparison_traces, trace_relationships
from .config import Settings
from .environment_data import validate_task
from .environment_models import EnvironmentSpec
from .portable_runtime import content_digest
from .store import Conflict, Store, now, record_download
from .trace_credentials import TraceCredentialError, TraceCredentials
from .trace_models import TraceCapture, TraceExport, TraceReview, TraceRevocation
from .trace_outcomes import TraceOutcomes
from .trace_redaction import redact

MAX_RECORDS = 10_000
MAX_EXPORTS = 1000


class TraceService:
    def __init__(self, settings: Settings):
        self.settings = settings
        self.tenant = settings.tenant
        self.store = Store(settings.data_dir)
        self.credentials = TraceCredentials(settings)
        with self.store.connection() as db:
            db.executescript("""
                CREATE TABLE IF NOT EXISTS trace_owner (tenant TEXT PRIMARY KEY);
                CREATE TABLE IF NOT EXISTS traces (
                    id TEXT PRIMARY KEY, project TEXT NOT NULL, trace_id TEXT NOT NULL,
                    digest TEXT NOT NULL, status TEXT NOT NULL, created_at TEXT NOT NULL,
                    expires_at TEXT NOT NULL, body TEXT NOT NULL, review TEXT,
                    redactions INTEGER NOT NULL, UNIQUE(project, trace_id)
                );
                CREATE INDEX IF NOT EXISTS traces_expiry ON traces(expires_at);
                CREATE INDEX IF NOT EXISTS traces_request_identity ON traces(trace_id);
                CREATE TABLE IF NOT EXISTS trace_events (
                    seq INTEGER PRIMARY KEY AUTOINCREMENT, trace_id TEXT NOT NULL,
                    at TEXT NOT NULL, action TEXT NOT NULL, actor TEXT NOT NULL,
                    detail TEXT NOT NULL
                );
                CREATE INDEX IF NOT EXISTS trace_event_lookup ON trace_events(trace_id, action);
                CREATE TABLE IF NOT EXISTS trace_exports (
                    id TEXT PRIMARY KEY, name TEXT NOT NULL, created_at TEXT NOT NULL,
                    digest TEXT NOT NULL, trace_ids TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS trace_retention_state (
                    id INTEGER PRIMARY KEY CHECK(id=1), checked_at TEXT NOT NULL,
                    removed INTEGER NOT NULL, actor TEXT NOT NULL
                );
            """)
            trace_relationships.create_index(db)
            db.execute("BEGIN IMMEDIATE")
            owner = db.execute("SELECT tenant FROM trace_owner").fetchone()
            if owner and owner["tenant"] != self.tenant:
                raise Conflict("Trace state belongs to another tenant; use a separate directory")
            db.execute("INSERT OR IGNORE INTO trace_owner VALUES (?)", (self.tenant,))
        comparison_traces.initialize(self.store)
        self.outcomes = TraceOutcomes(self)

    @staticmethod
    def _event(db, identifier, action, actor, detail=None):
        db.execute(
            "INSERT INTO trace_events(trace_id,at,action,actor,detail) VALUES(?,?,?,?,?)",
            (identifier, now(), action, actor, json.dumps(detail or {})),
        )

    def _expire(self, db, limit=MAX_RECORDS, actor="retention"):
        rows = db.execute(
            "SELECT id,body FROM traces WHERE expires_at <= ? "
            "AND status NOT IN ('expired','revoked') ORDER BY expires_at,id LIMIT ?",
            (now(), limit),
        )
        removed = 0
        # Avoid materializing a full inbox of consented content in memory.
        while batch := rows.fetchmany(100):
            for row in batch:
                self._remove_content(db, row, "expired")
                self._event(db, row["id"], "expired", actor)
                removed += 1
        return removed

    @staticmethod
    def _remove_content(db, row, status):
        try:
            body = json.loads(row["body"])
        except (ValueError, TypeError, RecursionError):
            body = {}
        if not isinstance(body, dict):
            body = {}
        body["content"] = None
        body["consent"] = None
        db.execute(
            "UPDATE traces SET status=?,body=?,review=NULL WHERE id=?",
            (status, json.dumps(body), row["id"]),
        )
        db.execute("UPDATE trace_outcomes SET body=NULL WHERE trace_record_id=?", (row["id"],))

    @staticmethod
    def _row(db, identifier):
        row = db.execute("SELECT * FROM traces WHERE id=?", (str(identifier),)).fetchone()
        if not row:
            raise KeyError(identifier)
        return row

    @staticmethod
    def _record(row, detail=True, *, db):
        record = dict(row)
        try:
            record["body"] = json.loads(row["body"])
            record["review"] = json.loads(row["review"]) if row["review"] else None
        except (ValueError, TypeError):
            raise Conflict("Trace integrity check failed") from None
        if not isinstance(record["body"], dict) or (
            record["review"] is not None and not isinstance(record["review"], dict)
        ):
            raise Conflict("Trace integrity check failed")
        if row["status"] not in {"expired", "revoked"}:
            if content_digest(record["body"]) != row["digest"]:
                raise Conflict("Trace integrity check failed")
            if record["review"]:
                content = {k: v for k, v in record["review"].items() if k != "review_digest"}
                if content_digest(content) != record["review"].get("review_digest"):
                    raise Conflict("Trace review integrity check failed")
        else:
            record["body"]["content"] = None
            record["body"]["consent"] = None
            record["review"] = None
        if not detail:
            record["body"].pop("content", None)
            record["review"] = (
                {k: record["review"][k] for k in ("decision", "actor", "at")}
                if record["review"]
                else None
            )
        comparison = comparison_traces.inspect(db, record["body"])
        if comparison:
            record["comparison"] = comparison
        return record

    def record(self, capture: TraceCapture, actor="local-operator", credential_id=None):
        if capture.consent and capture.consent.policy.tenant != self.tenant:
            raise ValueError("Capture consent belongs to another tenant")
        body = capture.model_dump(mode="json")
        if len(json.dumps(body).encode()) > 65_536:
            raise ValueError("Each captured trace must fit within 64 KiB")
        # Provenance and consent references cannot become a back door for secret storage.
        metadata = {
            k: v for k, v in body.items() if k not in {"content", "input_tokens", "output_tokens"}
        }
        if redact(metadata)[1]:
            raise ValueError("Remove secrets from trace metadata and consent references")
        body["content"], redactions = redact(body["content"])
        # Upstream redaction must not make a damaged example appear pristine.
        redactions += capture.client_redactions
        digest = content_digest(body)
        captured_at = now()
        expires_at = (
            datetime.fromisoformat(captured_at)
            + timedelta(days=capture.consent.retention_days if capture.consent else 7)
        ).isoformat()
        identifier = str(uuid.uuid4())
        with self.store.connection() as db:
            db.execute("BEGIN IMMEDIATE")
            if credential_id:
                self.credentials.authorize(db, credential_id, capture)
            self._expire(db)
            existing = db.execute(
                "SELECT * FROM traces WHERE project=? AND trace_id=?",
                (capture.project, str(capture.trace_id)),
            ).fetchone()
            if existing:
                if credential_id:
                    original = db.execute(
                        "SELECT actor FROM trace_events WHERE trace_id=? AND action='captured'",
                        (existing["id"],),
                    ).fetchone()
                    if not original or original["actor"] != f"trace-credential:{credential_id}":
                        raise TraceCredentialError(403, "Trace ID belongs to a different producer")
                if existing["digest"] != digest:
                    raise Conflict("This trace ID already names different content")
                return self._record(existing, db=db)
            if db.execute("SELECT COUNT(*) FROM traces").fetchone()[0] >= MAX_RECORDS:
                raise Conflict(
                    "Trace capacity reached; operator maintenance is required before new captures"
                )
            trace_relationships.check_unique(db, capture)
            if credential_id:
                self.credentials.consume(db, credential_id)
            db.execute(
                "INSERT INTO traces VALUES(?,?,?,?,?,?,?,?,?,?)",
                (
                    identifier,
                    capture.project,
                    str(capture.trace_id),
                    digest,
                    "pending" if capture.content else "metadata_only",
                    captured_at,
                    expires_at,
                    json.dumps(body),
                    None,
                    redactions,
                ),
            )
            self._event(
                db, identifier, "captured", actor, {"digest": digest, "redactions": redactions}
            )
            trace_relationships.add(db, identifier, capture)
            return self._record(self._row(db, identifier), db=db)

    def list(self, after=0):
        with self.store.connection() as db:
            db.execute("BEGIN IMMEDIATE")
            self._expire(db)
            rows = db.execute(
                "SELECT rowid AS cursor,* FROM traces WHERE (?=0 OR rowid<?) "
                "ORDER BY rowid DESC LIMIT 101",
                (after, after),
            ).fetchall()
            items, errors = [], []
            for row in rows[:100]:
                try:
                    items.append(self._record(row, detail=False, db=db))
                except Conflict:
                    errors.append({"id": row["id"], "error": "Integrity check failed"})
            return {
                "items": items,
                "errors": errors,
                "next_cursor": rows[99]["cursor"] if len(rows) > 100 else None,
            }

    def get(self, identifier):
        with self.store.connection() as db:
            db.execute("BEGIN IMMEDIATE")
            self._expire(db)
            record = self._record(self._row(db, identifier), db=db)
            record["outcomes"] = self.outcomes.snapshot(db, record)
            events = db.execute(
                "SELECT at,action,actor,detail FROM trace_events WHERE trace_id=? ORDER BY seq",
                (str(identifier),),
            ).fetchall()
            record["events"] = [{**dict(e), "detail": json.loads(e["detail"])} for e in events]
            exports = db.execute("SELECT id,trace_ids FROM trace_exports").fetchall()
            record["export_ids"] = [
                e["id"] for e in exports if str(identifier) in json.loads(e["trace_ids"])
            ]
            return record

    def review(self, identifier, review: TraceReview, actor="local-operator"):
        with self.store.connection() as db:
            db.execute("BEGIN IMMEDIATE")
            self._expire(db)
            row = self._row(db, identifier)
            record = self._record(row, db=db)
            if row["digest"] != review.digest or row["status"] != "pending":
                raise Conflict(
                    "Refresh this trace; only the current pending original can be reviewed"
                )
            if content_digest(record["body"]) != row["digest"]:
                raise Conflict("Trace integrity check failed")
            if redact(review.model_dump(mode="json"))[1]:
                raise ValueError("Remove secrets from the reviewed answer and references")
            outcomes = self.outcomes.snapshot(db, record)
            if (outcomes["items"] or review.outcomes_digest is not None) and (
                review.outcomes_digest != outcomes["digest"]
            ):
                raise Conflict("New outcomes are available; refresh and check them before review")
            reviewed = {**review.model_dump(mode="json"), "actor": actor, "at": now()}
            if outcomes["items"]:
                reviewed["outcome_references"] = outcomes["references"]
            reviewed["review_digest"] = content_digest(reviewed)
            if review.decision == "approve":
                if record.get("comparison"):
                    raise Conflict(comparison_traces.BOUNDARY)
                if record["body"]["outcome"] != "completed" or record["redactions"]:
                    raise Conflict(
                        "Use a complete, sanitized capture before approving a training example"
                    )
                content = record["body"]["content"]
                if not content or not content.get("input"):
                    raise Conflict("This trace has no consented input to review")
                self._task({**record, "review": reviewed})
            db.execute(
                "UPDATE traces SET status=?,review=? WHERE id=?",
                (
                    "approved" if review.decision == "approve" else "rejected",
                    json.dumps(reviewed),
                    str(identifier),
                ),
            )
            self._event(db, str(identifier), review.decision, actor, {"digest": row["digest"]})
        return self.get(identifier)

    def revoke(self, identifier, request: TraceRevocation, actor="local-operator"):
        with self.store.connection() as db:
            db.execute("BEGIN IMMEDIATE")
            self._expire(db)
            row = self._row(db, identifier)
            if row["digest"] != request.digest:
                raise Conflict("Refresh this trace before withdrawing it")
            if row["status"] not in {"expired", "revoked"}:
                self._remove_content(db, row, "revoked")
                self._event(db, str(identifier), "revoked", actor, {"reason": request.reason})
        return self.get(identifier)

    @staticmethod
    def _task(record):
        if record.get("comparison"):
            raise Conflict(comparison_traces.BOUNDARY)
        content, review = record["body"]["content"], record["review"]
        return validate_task(
            {
                "id": record["id"],
                "input": content["input"],
                "expected": review["expected"],
                "calls": content.get("calls") or [],
                "group": review["group"],
                "metric": review["metric"],
                "review_ref": review["review_ref"],
                "approved": True,
            }
        )

    @classmethod
    def _export_content(cls, db, name, identifiers):
        records = [cls._record(cls._row(db, identifier), db=db) for identifier in identifiers]
        if any(r["status"] != "approved" for r in records):
            raise Conflict("Every exported trace must be approved, unexpired and not withdrawn")
        boundaries, tasks = [], []
        for record in records:
            body = record["body"]
            if content_digest(body) != record["digest"]:
                raise Conflict("Trace integrity check failed")
            policy = body["consent"]["policy"]
            if not {"training", "evaluation"} <= set(policy["allowed_uses"]):
                raise Conflict("Export requires permission for both training and evaluation")
            boundaries.append([body["workflow"], body["evidence_kind"], policy])
            tasks.append(cls._task(record))
        if any(b != boundaries[0] for b in boundaries[1:]):
            raise Conflict(
                "Export one workflow, evidence kind and identical data-use policy at a time"
            )
        prompts = [" ".join(t["input"].split()).casefold() for t in tasks]
        if len(set(prompts)) != len(prompts):
            raise Conflict("Select one reviewed trace per input before exporting")
        # This is a reviewed snapshot, not a split or a trained model. Environment build
        # still verifies sufficient groups and produces independent partitions.
        spec = EnvironmentSpec(
            name=name,
            evidence_kind=boundaries[0][1],
            policy=boundaries[0][2],
            source_ref="trace-export:" + content_digest([r["digest"] for r in records]),
        ).model_dump(mode="json")
        return {
            "spec": spec,
            "tasks": tasks,
            "lineage": [
                {"id": r["id"], "digest": r["digest"], "review": r["review"]} for r in records
            ],
        }

    def export(self, spec: TraceExport, actor="local-operator"):
        identifiers = sorted(str(i) for i in spec.trace_ids)
        with self.store.connection() as db:
            db.execute("BEGIN IMMEDIATE")
            self._expire(db)
            content = self._export_content(db, spec.name, identifiers)
            result = self._register_export(db, spec, content, actor)
        return result

    @staticmethod
    def export_receipt(spec, content):
        digest = content_digest(content)
        return {
            "id": str(uuid.uuid5(uuid.NAMESPACE_URL, "faraday-traces:" + digest)),
            "digest": digest,
            "trace_ids": sorted(str(i) for i in spec.trace_ids),
        }

    def _register_export(self, db, spec, content, actor):
        receipt = self.export_receipt(spec, content)
        exists = db.execute("SELECT id FROM trace_exports WHERE id=?", (receipt["id"],)).fetchone()
        if (
            not exists
            and db.execute("SELECT COUNT(*) FROM trace_exports").fetchone()[0] >= MAX_EXPORTS
        ):
            raise Conflict(
                "Export capacity reached; operator maintenance is required before new exports"
            )
        inserted = db.execute(
            "INSERT OR IGNORE INTO trace_exports VALUES(?,?,?,?,?)",
            (receipt["id"], spec.name, now(), receipt["digest"], json.dumps(receipt["trace_ids"])),
        )
        if inserted.rowcount:
            for trace_id in receipt["trace_ids"]:
                self._event(db, trace_id, "exported", actor, {"export_id": receipt["id"]})
        return receipt

    def download(self, identifier, actor="local-operator"):
        with self.store.connection() as db:
            db.execute("BEGIN IMMEDIATE")
            self._expire(db)
            row = db.execute(
                "SELECT * FROM trace_exports WHERE id=?", (str(identifier),)
            ).fetchone()
            if not row:
                raise KeyError(identifier)
            content = self._export_content(db, row["name"], json.loads(row["trace_ids"]))
            if content_digest(content) != row["digest"]:
                raise Conflict("Export integrity check failed")
            output = io.BytesIO()
            with zipfile.ZipFile(output, "w", zipfile.ZIP_DEFLATED) as archive:
                archive.writestr("environment.json", json.dumps(content["spec"], indent=2))
                archive.writestr(
                    "tasks.jsonl", "".join(json.dumps(t) + "\n" for t in content["tasks"])
                )
                archive.writestr("lineage.json", json.dumps(content["lineage"], indent=2))
                archive.writestr(
                    "README.txt",
                    (
                        "Reviewed trace snapshot. Contains private source content.\n"
                        "Build on the original operator: faraday env build environment.json "
                        f"tasks.jsonl --trace-export {identifier}\n"
                        "Enough independent business groups are required for every split.\n"
                        "These records are not independent quality evidence by themselves.\n"
                        "Withdrawal blocks future downloads and linked operator-managed use. "
                        "Downloaded copies, "
                        "datasets, trained artifacts and backups require separate removal/review.\n"
                        f"Export ID: {identifier}\nDigest: {row['digest']}\n"
                    ),
                )
            # Authorize this exact ZIP in the consent transaction. An export may
            # also be built internally without anyone requesting a download.
            record_download(
                db, self.tenant, "trace_exports", row["id"], f"traces-{row['id']}.zip", actor
            )
            return output.getvalue()

    @staticmethod
    def _retention_counts(db):
        at = now()
        return dict(
            db.execute(
                "SELECT COUNT(*) AS total, "
                "COALESCE(SUM(status='expired'),0) AS expired, "
                "COALESCE(SUM(status='revoked'),0) AS withdrawn, "
                "COALESCE(SUM(expires_at<=? AND status NOT IN ('expired','revoked')),0) AS due, "
                "MIN(CASE WHEN expires_at<=? AND status NOT IN ('expired','revoked') "
                "THEN expires_at END) AS oldest_due_at "
                "FROM traces",
                (at, at),
            ).fetchone()
        )

    def retention_status(self):
        """Read cleanup evidence without causing a cleanup as a side effect."""
        with self.store.connection(timeout=1) as db:
            db.execute("BEGIN")
            counts = self._retention_counts(db)
            last = db.execute(
                "SELECT checked_at,removed,actor FROM trace_retention_state WHERE id=1"
            ).fetchone()
            return {"inbox": counts, "last_cleanup": dict(last) if last else None}

    def purge(self, *, limit=MAX_RECORDS, actor="local-operator"):
        if type(limit) is not int or not 1 <= limit <= MAX_RECORDS:
            raise ValueError("Choose a cleanup batch between 1 and 10000 records")
        with self.store.connection(timeout=1) as db:
            db.execute("BEGIN IMMEDIATE")
            removed = self._expire(db, limit, actor)
            checked_at = now()
            db.execute(
                "INSERT INTO trace_retention_state VALUES(1,?,?,?) "
                "ON CONFLICT(id) DO UPDATE SET checked_at=excluded.checked_at, "
                "removed=excluded.removed,actor=excluded.actor",
                (checked_at, removed, actor),
            )
            remaining = self._retention_counts(db)["due"]
        return {
            "checked_at": checked_at,
            "status": "expired_content_removed",
            "removed": removed,
            "remaining": remaining,
        }
