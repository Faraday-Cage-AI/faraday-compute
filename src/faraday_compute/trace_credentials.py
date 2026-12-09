"""Write-only workload identities. No credential can review or read captured work."""

import hashlib
import json
import re
import secrets
from datetime import UTC, datetime, timedelta
from uuid import UUID

from pydantic import Field

from .learning_models import Contract, Name
from .portable_runtime import content_digest
from .store import Conflict, Store, now
from .trace_models import TraceCapture, TracePolicy
from .trace_redaction import redact

TOKEN = re.compile(r"fct_([a-f0-9]{32})\.([A-Za-z0-9_-]{43})\Z")
MAX_CREDENTIALS = 500


class TraceCredentialSpec(Contract):
    request_id: UUID
    name: Name
    capture: TracePolicy
    expires_in_hours: int = Field(default=24, ge=1, le=720, strict=True)
    max_records: int = Field(default=1000, ge=1, le=10000, strict=True)
    records_per_minute: int = Field(default=60, ge=1, le=1000, strict=True)


class TraceCredentialError(ValueError):
    def __init__(self, status, message):
        super().__init__(message)
        self.status = status


class TraceCredentials:
    def __init__(self, settings):
        self.tenant = settings.tenant
        self.store = Store(settings.data_dir)
        with self.store.connection() as db:
            db.executescript("""
                CREATE TABLE IF NOT EXISTS trace_credential_owner (tenant TEXT PRIMARY KEY);
                CREATE TABLE IF NOT EXISTS trace_credentials (
                    id TEXT PRIMARY KEY, name TEXT NOT NULL, spec TEXT NOT NULL,
                    digest TEXT NOT NULL, token_hash TEXT NOT NULL,
                    created_at TEXT NOT NULL, expires_at TEXT NOT NULL,
                    created_by TEXT NOT NULL, revoked_at TEXT, revoked_by TEXT,
                    used INTEGER NOT NULL DEFAULT 0, last_used_at TEXT,
                    window TEXT NOT NULL DEFAULT '', window_used INTEGER NOT NULL DEFAULT 0
                );
                CREATE TABLE IF NOT EXISTS trace_credential_events (
                    seq INTEGER PRIMARY KEY AUTOINCREMENT, credential_id TEXT NOT NULL,
                    at TEXT NOT NULL, action TEXT NOT NULL, actor TEXT NOT NULL
                );
            """)
            db.execute("BEGIN IMMEDIATE")
            owner = db.execute("SELECT tenant FROM trace_credential_owner").fetchone()
            if owner and owner["tenant"] != self.tenant:
                raise Conflict("Trace credentials belong to another tenant")
            db.execute("INSERT OR IGNORE INTO trace_credential_owner VALUES (?)", (self.tenant,))

    @staticmethod
    def _row(db, identifier):
        row = db.execute(
            "SELECT * FROM trace_credentials WHERE id=?", (str(identifier),)
        ).fetchone()
        if row is None:
            raise KeyError(identifier)
        return row

    @staticmethod
    def _spec(row):
        try:
            value = json.loads(row["spec"])
            envelope = {
                key: row[key]
                for key in ("id", "token_hash", "created_at", "expires_at", "created_by")
            }
            envelope["spec"] = value
            if content_digest(envelope) != row["digest"]:
                raise ValueError()
            return TraceCredentialSpec.model_validate(value)
        except (ValueError, TypeError):
            raise TraceCredentialError(403, "Credential policy integrity check failed") from None

    def _public(self, row):
        spec = self._spec(row)
        status = "active"
        if row["revoked_at"]:
            status = "revoked"
        elif row["expires_at"] <= now():
            status = "expired"
        elif row["used"] >= spec.max_records:
            status = "exhausted"
        return {
            "id": row["id"],
            "name": row["name"],
            "tenant": self.tenant,
            "capture": spec.capture.model_dump(mode="json"),
            "created_at": row["created_at"],
            "expires_at": row["expires_at"],
            "created_by": row["created_by"],
            "revoked_at": row["revoked_at"],
            "revoked_by": row["revoked_by"],
            "used": row["used"],
            "last_used_at": row["last_used_at"],
            "max_records": spec.max_records,
            "records_per_minute": spec.records_per_minute,
            "status": status,
        }

    @staticmethod
    def _event(db, identifier, action, actor):
        db.execute(
            "INSERT INTO trace_credential_events(credential_id,at,action,actor) VALUES(?,?,?,?)",
            (str(identifier), now(), action, actor),
        )

    def issue(self, spec: TraceCredentialSpec, actor):
        body = spec.model_dump(mode="json")
        if redact(body)[1]:
            raise ValueError("Remove secrets from the credential policy")
        if spec.capture.consent and spec.capture.consent.policy.tenant != self.tenant:
            raise ValueError("Capture consent belongs to another tenant")
        identifier = str(spec.request_id)
        token = f"fct_{spec.request_id.hex}.{secrets.token_urlsafe(32)}"
        token_hash = hashlib.sha256(token.encode()).hexdigest()
        created_at = now()
        expires_at = (
            datetime.fromisoformat(created_at) + timedelta(hours=spec.expires_in_hours)
        ).isoformat()
        digest = content_digest(
            dict(
                id=identifier,
                spec=body,
                token_hash=token_hash,
                created_at=created_at,
                expires_at=expires_at,
                created_by=actor,
            )
        )
        with self.store.connection() as db:
            db.execute("BEGIN IMMEDIATE")
            if db.execute("SELECT 1 FROM trace_credentials WHERE id=?", (identifier,)).fetchone():
                raise Conflict(
                    "This credential request already exists. Its secret cannot be "
                    "retrieved; inspect and revoke it before creating a replacement."
                )
            if (
                db.execute("SELECT COUNT(*) FROM trace_credentials").fetchone()[0]
                >= MAX_CREDENTIALS
            ):
                raise Conflict("Credential capacity reached; operator maintenance is required")
            db.execute(
                "INSERT INTO trace_credentials "
                "(id,name,spec,digest,token_hash,created_at,expires_at,created_by) "
                "VALUES(?,?,?,?,?,?,?,?)",
                (
                    identifier,
                    spec.name,
                    json.dumps(body),
                    digest,
                    token_hash,
                    created_at,
                    expires_at,
                    actor,
                ),
            )
            self._event(db, identifier, "issued", actor)
            return {**self._public(self._row(db, identifier)), "token": token}

    def list(self):
        with self.store.connection() as db:
            items, errors = [], []
            for row in db.execute("SELECT * FROM trace_credentials ORDER BY rowid DESC"):
                try:
                    items.append(self._public(row))
                except TraceCredentialError:
                    errors.append({"id": row["id"], "error": "Policy integrity check failed"})
            return {"items": items, "errors": errors}

    def get(self, identifier):
        with self.store.connection() as db:
            record = self._public(self._row(db, identifier))
            record["events"] = [
                dict(e)
                for e in db.execute(
                    "SELECT at,action,actor FROM trace_credential_events WHERE credential_id=? "
                    "ORDER BY seq",
                    (str(identifier),),
                )
            ]
            return record

    def revoke(self, identifier, actor):
        with self.store.connection() as db:
            db.execute("BEGIN IMMEDIATE")
            row = self._row(db, identifier)
            if not row["revoked_at"]:
                db.execute(
                    "UPDATE trace_credentials SET revoked_at=?,revoked_by=? WHERE id=?",
                    (now(), actor, str(identifier)),
                )
                self._event(db, identifier, "revoked", actor)
            # Revocation works even if a damaged policy cannot be rendered.
            return {"id": str(identifier), "status": "revoked"}

    def identify(self, token):
        match = TOKEN.fullmatch(token) if isinstance(token, str) and len(token) < 100 else None
        if match:
            identifier = str(UUID(hex=match[1]))
            with self.store.connection() as db:
                try:
                    row = self._row(db, identifier)
                    valid = secrets.compare_digest(
                        row["token_hash"], hashlib.sha256(token.encode()).hexdigest()
                    )
                    if valid:
                        self._active(row)
                        self._spec(row)
                        return identifier
                except (KeyError, TraceCredentialError):
                    pass
        raise TraceCredentialError(401, "Trace credential is invalid, expired or revoked")

    @staticmethod
    def _active(row, at=None):
        if row["revoked_at"] or row["expires_at"] <= (at or now()):
            raise TraceCredentialError(401, "Trace credential is invalid, expired or revoked")

    def authorize(self, db, identifier, capture: TraceCapture):
        """Recheck under the capture transaction, serialized with revocation."""
        row = self._row(db, identifier)
        self._active(row)
        permitted = self._spec(row).capture
        for field in ("project", "workflow", "evidence_kind", "source_kind", "source_ref"):
            if getattr(capture, field) != getattr(permitted, field):
                raise TraceCredentialError(403, "Trace is outside this credential's workload")
        for field in ("model", "release", "code_revision"):
            value = getattr(permitted, field)
            if value is not None and getattr(capture, field) != value:
                raise TraceCredentialError(403, "Trace is outside this credential's provenance")
        if capture.consent is not None and capture.consent != permitted.consent:
            raise TraceCredentialError(403, "Use the capture policy approved for this credential")

    def permits_outcomes(self, identifier):
        with self.store.connection() as db:
            row = self._row(db, identifier)
            self._active(row)
            consent = self._spec(row).capture.consent
            return consent is not None and "outcomes" in consent.fields

    def access_status(self, identifier):
        """Inspect this credential only; do not consume capacity or record a capture."""
        with self.store.connection() as db:
            row = self._row(db, identifier)
            checked_at = now()
            self._active(row, checked_at)
            spec = self._spec(row)
            current = datetime.fromisoformat(checked_at).astimezone(UTC)
            window_used = (
                row["window_used"] if row["window"] == current.strftime("%Y-%m-%dT%H:%M") else 0
            )
            remaining = max(0, spec.records_per_minute - window_used)
            return {
                "kind": "faraday_trace_access",
                "version": 1,
                "credential_id": row["id"],
                "policy_sha256": content_digest(spec.capture.model_dump(mode="json")),
                "checked_at": checked_at,
                "expires_at": row["expires_at"],
                "records_remaining": max(0, spec.max_records - row["used"]),
                "records_per_minute": spec.records_per_minute,
                "minute_remaining": remaining,
                "retry_after_seconds": 60 - current.second if not remaining else 0,
            }

    def consume(self, db, identifier):
        row = self._row(db, identifier)
        spec = self._spec(row)
        if row["used"] >= spec.max_records:
            raise TraceCredentialError(409, "Credential capture limit reached; ask the operator")
        at = now()
        window = datetime.fromisoformat(at).astimezone(UTC).strftime("%Y-%m-%dT%H:%M")
        count = row["window_used"] if row["window"] == window else 0
        if count >= spec.records_per_minute:
            raise TraceCredentialError(429, "Credential rate limit reached; retry next minute")
        db.execute(
            "UPDATE trace_credentials SET used=used+1,last_used_at=?,window=?,"
            "window_used=? WHERE id=?",
            (at, window, count + 1, str(identifier)),
        )
