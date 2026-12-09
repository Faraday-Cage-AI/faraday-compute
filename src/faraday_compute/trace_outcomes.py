"""Append-only business evidence under the original trace's permission and retention."""

import json

from .portable_runtime import content_digest
from .store import Conflict, now
from .trace_credentials import TraceCredentialError
from .trace_models import TraceCapture, TraceOutcome
from .trace_redaction import redact

MAX_OUTCOMES = 16
MAX_OUTCOME_BYTES = 16_384


class TraceOutcomes:
    def __init__(self, traces):
        self.traces = traces
        with traces.store.connection() as db:
            db.executescript("""
                CREATE TABLE IF NOT EXISTS trace_outcomes (
                    id TEXT PRIMARY KEY, trace_record_id TEXT NOT NULL,
                    trace_digest TEXT NOT NULL, digest TEXT NOT NULL,
                    created_at TEXT NOT NULL, actor TEXT NOT NULL,
                    body TEXT, redactions INTEGER NOT NULL,
                    supersedes TEXT UNIQUE
                );
                CREATE INDEX IF NOT EXISTS trace_outcome_parent ON trace_outcomes(trace_record_id);
            """)

    @staticmethod
    def _record(row):
        value = dict(row)
        try:
            value["body"] = json.loads(row["body"])
            envelope = {k: v for k, v in value.items() if k != "digest"}
            if not isinstance(value["body"], dict) or content_digest(envelope) != value["digest"]:
                raise ValueError()
        except (ValueError, TypeError, RecursionError):
            raise Conflict("Outcome integrity check failed") from None
        return value

    def snapshot(self, db, record):
        items = []
        if record["status"] not in {"expired", "revoked"}:
            for row in db.execute(
                "SELECT * FROM trace_outcomes WHERE trace_record_id=? ORDER BY rowid",
                (record["id"],),
            ):
                value = self._record(row)
                if value["trace_digest"] != record["digest"]:
                    raise Conflict("Outcome refers to a different trace digest")
                items.append(value)
        references = [{"id": item["id"], "digest": item["digest"]} for item in items]
        return {"items": items, "digest": content_digest(references), "references": references}

    @staticmethod
    def _receipt(record):
        return {
            k: record[k] for k in ("id", "trace_record_id", "trace_digest", "digest", "created_at")
        }

    def record(self, outcome: TraceOutcome, actor="local-operator", credential_id=None):
        body = outcome.model_dump(mode="json")
        if len(json.dumps(body).encode()) > MAX_OUTCOME_BYTES:
            raise ValueError("Each outcome must fit within 16 KiB")
        metadata = {k: v for k, v in body.items() if k != "note"}
        if redact(metadata)[1]:
            raise ValueError("Remove secrets from outcome references and metadata")
        body["note"], redactions = redact(body["note"])
        redactions += outcome.client_redactions
        identifier = str(outcome.outcome_id)
        with self.traces.store.connection() as db:
            db.execute("BEGIN IMMEDIATE")
            self.traces._expire(db)
            row = db.execute(
                "SELECT * FROM traces WHERE project=? AND trace_id=?",
                (outcome.project, str(outcome.trace_id)),
            ).fetchone()
            if row is None:
                raise KeyError(outcome.trace_id)
            parent = self.traces._record(row, db=db)
            if parent["status"] in {"expired", "revoked"}:
                raise Conflict("This trace no longer accepts outcomes")
            capture = TraceCapture.model_validate(parent["body"])
            if credential_id:
                # Matching scoped replacements can continue the same workload's history.
                # No access to original content or review is granted by this path.
                self.traces.credentials.authorize(db, credential_id, capture)
            if capture.consent is None or "outcomes" not in capture.consent.fields:
                raise TraceCredentialError(403, "Later outcomes were not permitted for this trace")
            snapshot = self.snapshot(db, parent)
            existing = db.execute(
                "SELECT * FROM trace_outcomes WHERE id=?", (identifier,)
            ).fetchone()
            if existing:
                saved = self._record(existing)
                if saved["trace_record_id"] != parent["id"] or saved["body"] != body:
                    raise Conflict("This outcome ID already names different evidence")
                return self._receipt(saved)
            if len(snapshot["items"]) >= MAX_OUTCOMES:
                raise Conflict("This trace reached its 16-outcome history limit")
            supersedes = str(outcome.supersedes) if outcome.supersedes else None
            if supersedes:
                previous = next((r for r in snapshot["items"] if r["id"] == supersedes), None)
                if previous is None or previous["body"]["signal"] != outcome.signal:
                    raise Conflict("Replace an outcome for this trace and the same signal")
                if any(r["supersedes"] == supersedes for r in snapshot["items"]):
                    raise Conflict("That outcome was already replaced; refresh the history")
            envelope = dict(
                id=identifier,
                trace_record_id=parent["id"],
                trace_digest=parent["digest"],
                created_at=now(),
                actor=actor,
                body=body,
                redactions=redactions,
                supersedes=supersedes,
            )
            digest = content_digest(envelope)
            if credential_id:
                self.traces.credentials.consume(db, credential_id)
            db.execute(
                "INSERT INTO trace_outcomes VALUES(?,?,?,?,?,?,?,?,?)",
                (
                    identifier,
                    parent["id"],
                    parent["digest"],
                    digest,
                    envelope["created_at"],
                    actor,
                    json.dumps(body),
                    redactions,
                    supersedes,
                ),
            )
            self.traces._event(
                db,
                parent["id"],
                "outcome_recorded",
                actor,
                {"outcome_id": identifier, "outcome_digest": digest},
            )
            return self._receipt({**envelope, "digest": digest})
