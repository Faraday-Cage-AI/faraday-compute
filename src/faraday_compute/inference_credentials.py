"""Model-scoped application identities, charged in the dispatch transaction."""

import hashlib
import json
import re
import secrets
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from uuid import UUID

from pydantic import Field, field_validator, model_validator

from .inference_budget import USD, dollars, ledger_totals, micro
from .inference_capacity import MAX_BATCH_SIZE
from .learning_models import Contract, Digest, Name
from .portable_runtime import content_digest
from .store import Conflict, now
from .trace_redaction import redact

TOKEN = re.compile(r"fci_([a-f0-9]{32})\.([A-Za-z0-9_-]{43})\Z")


class ModelGrant(Contract):
    endpoint: Name
    digest: Digest
    budget_digest: Digest


class InferenceCredentialSpec(Contract):
    request_id: UUID
    name: Name
    project: Name
    models: list[ModelGrant] = Field(min_length=1, max_length=8)
    approval_ref: str = Field(min_length=1, max_length=500)
    max_usd: USD
    expires_in_hours: int = Field(default=24, ge=1, le=720, strict=True)
    max_requests: int = Field(default=20, ge=1, le=10000, strict=True)
    requests_per_minute: int = Field(default=10, ge=1, le=1000, strict=True)
    max_concurrency: int = Field(default=1, ge=1, le=MAX_BATCH_SIZE, strict=True)
    max_input_chars: int = Field(default=16000, ge=1, le=128000, strict=True)
    max_output_tokens: int = Field(default=512, ge=1, le=8192, strict=True)

    @model_validator(mode="after")
    def bounded(self):
        if len({m.endpoint for m in self.models}) != len(self.models):
            raise ValueError("Choose each model once")
        if not 0 < self.max_usd <= 1_000_000:
            raise ValueError("Use a positive application allowance of at most USD 1,000,000")
        return self


class MemberGrantSpec(InferenceCredentialSpec):
    member_email: str = Field(min_length=3, max_length=254)

    @field_validator("member_email")
    @classmethod
    def exact_address(cls, value):
        if not re.fullmatch(r"[a-zA-Z0-9_+.'-]+@[a-zA-Z0-9-]+(?:\.[a-zA-Z0-9-]+)+", value):
            raise ValueError("Enter one company sign-in email")
        return value.lower()


class InferenceCredentialError(ValueError):
    def __init__(self, status, message):
        super().__init__(message)
        self.status = status


class InferenceCredentials:
    def __init__(self, inference, tenant):
        self.inference, self.store, self.tenant = inference, inference.store, tenant
        with self.store.connection() as db:
            db.executescript("""
                BEGIN IMMEDIATE;
                CREATE TABLE IF NOT EXISTS inference_credentials (
                    id TEXT PRIMARY KEY, name TEXT NOT NULL, body TEXT NOT NULL,
                    digest TEXT NOT NULL, token_hash TEXT NOT NULL,
                    created_at TEXT NOT NULL, expires_at TEXT NOT NULL,
                    created_by TEXT NOT NULL, revoked_at TEXT, revoked_by TEXT,
                    last_used_at TEXT, window TEXT NOT NULL DEFAULT '',
                    window_used INTEGER NOT NULL DEFAULT 0
                );
                CREATE TABLE IF NOT EXISTS inference_credential_requests (
                    request_id TEXT PRIMARY KEY, credential_id TEXT NOT NULL
                );
                CREATE INDEX IF NOT EXISTS inference_credential_usage
                    ON inference_credential_requests(credential_id);
                CREATE INDEX IF NOT EXISTS inference_identity
                    ON inference_credentials(token_hash);
                CREATE TABLE IF NOT EXISTS inference_credential_events (
                    seq INTEGER PRIMARY KEY AUTOINCREMENT, credential_id TEXT NOT NULL,
                    at TEXT NOT NULL, action TEXT NOT NULL, actor TEXT NOT NULL
                );
                COMMIT;
            """)

    @staticmethod
    def _row(db, identifier):
        row = db.execute(
            "SELECT * FROM inference_credentials WHERE id=?", (str(identifier),)
        ).fetchone()
        if row is None:
            raise KeyError(identifier)
        return row

    def _policy(self, row):
        try:
            body = json.loads(row["body"])
            envelope = {
                key: row[key]
                for key in ("id", "token_hash", "created_at", "expires_at", "created_by")
            }
            envelope.update(body=body, tenant=self.tenant)
            if content_digest(envelope) != row["digest"]:
                raise ValueError()
            return InferenceCredentialSpec.model_validate(body["spec"]), body["contracts"]
        except (ValueError, TypeError, KeyError):
            raise InferenceCredentialError(
                403, "Application policy integrity check failed"
            ) from None

    @staticmethod
    def _active(row):
        if row["revoked_at"] or row["expires_at"] <= now():
            raise InferenceCredentialError(
                401, "Inference credential is invalid, expired or revoked"
            )

    @staticmethod
    def _event(db, identifier, action, actor):
        db.execute(
            "INSERT INTO inference_credential_events(credential_id,at,action,actor) "
            "VALUES(?,?,?,?)",
            (str(identifier), now(), action, actor),
        )

    def _profile(self, db, spec, name, *, usage=True):
        if not any(m.endpoint == name for m in spec.models):
            raise InferenceCredentialError(403, "This model is outside the application's grant")
        row = db.execute("SELECT * FROM inference_endpoints WHERE name=?", (name,)).fetchone()
        if row is None:
            raise InferenceCredentialError(403, "The approved model configuration is unavailable")
        profile = self.inference._describe(db, row, usage=usage)
        self._check_grant(spec, profile)
        return profile

    @staticmethod
    def _check_grant(spec, profile):
        name = profile["config"]["name"]
        grant = next((m for m in spec.models if m.endpoint == name), None)
        if grant is None:
            raise InferenceCredentialError(403, "This model is outside the application's grant")
        budget = profile["budget"]
        if (
            profile["digest"] != grant.digest
            or not budget
            or budget["digest"] != grant.budget_digest
            or budget["config"]["project"] != spec.project
        ):
            raise InferenceCredentialError(
                403, "The approved model or budget configuration changed"
            )
        capture = profile["config"].get("trace")
        if capture and capture["project"] != spec.project:
            raise InferenceCredentialError(403, "Model recording belongs to another project")

    @staticmethod
    def _contract(profile):
        config = profile["config"]
        capture = config.get("trace")
        consent = capture.get("consent") if capture else None
        return {
            "endpoint": config["name"],
            "model": config["model"],
            "revision": config["model_revision"],
            "destination": config["base_url"],
            "data_policy_ref": config["data_policy_ref"],
            "recording": {
                "mode": "content" if consent else "metadata" if capture else "off",
                "fields": consent["fields"] if consent else [],
                "retention_days": consent["retention_days"] if consent else 7 if capture else None,
            },
            "reserve_per_request_usd": profile["budget"]["config"]["reserve_per_request_usd"],
        }

    def _member_binding(self, email):
        settings = self.inference.learning.settings
        if not all(
            (
                settings.access_team,
                settings.access_audience,
                settings.studio_origin,
                settings.access_emails,
            )
        ):
            raise InferenceCredentialError(403, "Configure company sign-in before adding members")
        if email in {operator.lower() for operator in settings.access_emails}:
            raise InferenceCredentialError(403, "Operators already have workspace access")
        # Disjoint from the hex SHA-256 of a bearer token. The binding is covered
        # by the existing credential digest and never acts as a client secret.
        return "member:" + content_digest(
            dict(
                tenant=self.tenant,
                team=settings.access_team,
                audience=settings.access_audience,
                origin=settings.studio_origin,
                email=email,
            )
        )

    @staticmethod
    def _members(db, binding):
        return db.execute(
            "SELECT * FROM inference_credentials WHERE token_hash=? AND revoked_at IS NULL "
            "AND expires_at>? LIMIT 2",
            (binding, now()),
        ).fetchall()

    def identify_member(self, email):
        # Only called after verification of the Access JWT, audience, origin and CSRF.
        with self.store.connection() as db:
            rows = self._members(db, self._member_binding(email))
            if len(rows) != 1:
                raise InferenceCredentialError(403, "No active model access")
            row = rows[0]
            self._active(row)
            self._policy(row)
            if json.loads(row["body"]).get("member_email") != email:
                raise InferenceCredentialError(403, "Model access check failed")
            return row["id"], int(datetime.fromisoformat(row["expires_at"]).timestamp())

    def issue_member(self, grant: MemberGrantSpec, actor):
        spec = InferenceCredentialSpec.model_validate(grant.model_dump(exclude={"member_email"}))
        return self._issue(spec, actor, grant.member_email)

    def issue(self, spec, actor):
        return self._issue(spec, actor, None)

    def _issue(self, spec, actor, email):
        # This validated integer is a token count, not a secret-bearing field.
        if redact(spec.model_dump(mode="json", exclude={"max_output_tokens"}))[1]:
            raise ValueError("Remove secrets from the application policy")
        identifier, created_at = str(spec.request_id), now()
        if email:
            token_hash = self._member_binding(email)
        else:
            token = f"fci_{spec.request_id.hex}.{secrets.token_urlsafe(32)}"
            token_hash = hashlib.sha256(token.encode()).hexdigest()
        expires_at = (
            datetime.fromisoformat(created_at) + timedelta(hours=spec.expires_in_hours)
        ).isoformat()
        with self.store.connection() as db:
            db.execute("BEGIN IMMEDIATE")
            if email and self._members(db, token_hash):
                raise Conflict("Revoke this member’s current access before replacing it")
            if db.execute(
                "SELECT 1 FROM inference_credentials WHERE id=?", (identifier,)
            ).fetchone():
                raise Conflict(
                    "This credential request exists. Inspect and revoke it before "
                    "replacing its unrecoverable secret."
                )
            if db.execute("SELECT COUNT(*) FROM inference_credentials").fetchone()[0] >= 500:
                raise Conflict("Credential capacity reached; operator maintenance is required")
            profiles = [self._profile(db, spec, model.endpoint) for model in spec.models]
            if any(not p["enabled"] or not p["budget"]["can_dispatch"] for p in profiles):
                raise Conflict("Choose enabled models with an available shared budget")
            if any(
                Decimal(p["budget"]["config"]["reserve_per_request_usd"]) > spec.max_usd
                for p in profiles
            ):
                raise ValueError(
                    "The application allowance must cover one request hold for every chosen model"
                )
            body = {
                "spec": spec.model_dump(mode="json"),
                "contracts": [self._contract(p) for p in profiles],
            }
            if email:
                body["member_email"] = email
            digest = content_digest(
                dict(
                    id=identifier,
                    body=body,
                    tenant=self.tenant,
                    token_hash=token_hash,
                    created_at=created_at,
                    expires_at=expires_at,
                    created_by=actor,
                )
            )
            db.execute(
                "INSERT INTO inference_credentials"
                "(id,name,body,digest,token_hash,created_at,expires_at,created_by) "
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
            record = self._public(db, self._row(db, identifier))
            if not email:
                record["token"] = token
            return record

    @staticmethod
    def _usage(db, identifier, spec):
        counts = ledger_totals(db, identifier, application=True)
        if counts["missing"]:
            raise InferenceCredentialError(
                403, "Application accounting is incomplete; ask the operator"
            )
        used, pending = counts["requests"], counts["pending"]
        held, charged = counts["held"], counts["charged"]
        return {
            "used": used,
            "requests_remaining": max(0, spec.max_requests - used),
            "pending": pending,
            "held_usd": dollars(held),
            "recorded_charges_usd": dollars(charged),
            "available_usd": dollars(max(0, micro(spec.max_usd) - held - charged)),
            "over_limit_usd": dollars(max(0, held + charged - micro(spec.max_usd))),
        }

    def _public(self, db, row):
        spec, contracts = self._policy(row)
        email = json.loads(row["body"]).get("member_email")
        usage = self._usage(db, row["id"], spec)
        status = (
            "revoked"
            if row["revoked_at"]
            else "expired"
            if row["expires_at"] <= now()
            else (
                "exhausted"
                if not usage["requests_remaining"] or Decimal(usage["available_usd"]) == 0
                else "active"
            )
        )
        return {
            **spec.model_dump(mode="json", exclude={"request_id"}),
            **({"member_email": email} if email else {}),
            **usage,
            **{
                key: row[key]
                for key in (
                    "id",
                    "created_at",
                    "created_by",
                    "expires_at",
                    "revoked_at",
                    "revoked_by",
                    "last_used_at",
                )
            },
            "contracts": contracts,
            "status": status,
        }

    def list(self):
        with self.store.connection() as db:
            db.execute("BEGIN")
            items, errors = [], []
            for row in db.execute("SELECT * FROM inference_credentials ORDER BY rowid DESC"):
                try:
                    items.append(self._public(db, row))
                except InferenceCredentialError:
                    errors.append(
                        {
                            "id": row["id"],
                            "error": "Application policy or accounting could not be verified",
                        }
                    )
            return {"items": items, "errors": errors}

    def get(self, identifier):
        with self.store.connection() as db:
            db.execute("BEGIN")
            return {
                **self._public(db, self._row(db, identifier)),
                "events": [
                    dict(row)
                    for row in db.execute(
                        "SELECT at,action,actor FROM inference_credential_events "
                        "WHERE credential_id=? ORDER BY seq",
                        (str(identifier),),
                    )
                ],
            }

    def revoke(self, identifier, actor):
        with self.store.connection() as db:
            db.execute("BEGIN IMMEDIATE")
            row = self._row(db, identifier)
            if not row["revoked_at"]:
                db.execute(
                    "UPDATE inference_credentials SET revoked_at=?,revoked_by=? WHERE id=?",
                    (now(), actor, str(identifier)),
                )
                self._event(db, identifier, "revoked", actor)
            return {"id": str(identifier), "status": "revoked"}

    def identify(self, token):
        match = TOKEN.fullmatch(token) if isinstance(token, str) and len(token) < 100 else None
        if match:
            identifier = str(UUID(hex=match[1]))
            with self.store.connection() as db:
                try:
                    row = self._row(db, identifier)
                    if secrets.compare_digest(
                        row["token_hash"], hashlib.sha256(token.encode()).hexdigest()
                    ):
                        self._active(row)
                        self._policy(row)
                        return identifier
                except (KeyError, InferenceCredentialError):
                    pass
        raise InferenceCredentialError(401, "Inference credential is invalid, expired or revoked")

    def _request(self, db, identifier, request):
        row = self._row(db, identifier)
        self._active(row)
        spec, _ = self._policy(row)
        profile = self._profile(db, spec, request.model, usage=False)
        return row, spec, profile, self._check_request(spec, profile, request)

    @staticmethod
    def _check_request(spec, profile, request):
        if request.model != profile["config"]["name"]:
            raise InferenceCredentialError(403, "This model is outside the application's grant")
        tokens = request.max_tokens or min(
            spec.max_output_tokens, profile["config"]["limits"]["max_output_tokens"]
        )
        if request.input_characters() > spec.max_input_chars or tokens > spec.max_output_tokens:
            raise InferenceCredentialError(
                422, "Reduce the request to the application's input and output limits"
            )
        return tokens

    def prepare(self, identifier, request):
        with self.store.connection() as db:
            db.execute("BEGIN")
            _, _, _, tokens = self._request(db, identifier, request)
            return request.model_copy(update={"max_tokens": tokens})

    def consume(self, db, identifier, entries, profile, reservation):
        """Charge every row against the grant read in this dispatch transaction."""
        row = self._row(db, identifier)
        self._active(row)
        spec, _ = self._policy(row)
        self._check_grant(spec, profile)
        for _, request in entries:
            self._check_request(spec, profile, request)
        usage = self._usage(db, identifier, spec)
        size = len(entries)
        if usage["requests_remaining"] < size or Decimal(usage["available_usd"]) < (
            size * Decimal(reservation["reserved_usd"])
        ):
            raise InferenceCredentialError(
                429, "Application request or spending allowance reached; ask the operator"
            )
        if usage["pending"] + size > spec.max_concurrency:
            raise InferenceCredentialError(429, "Application concurrency limit reached")
        at = now()
        window = datetime.fromisoformat(at).astimezone(UTC).strftime("%Y-%m-%dT%H:%M")
        count = row["window_used"] if row["window"] == window else 0
        if count + size > spec.requests_per_minute:
            raise InferenceCredentialError(429, "Application rate limit reached; retry next minute")
        db.executemany(
            "INSERT INTO inference_credential_requests VALUES(?,?)",
            [(rid, str(identifier)) for rid, _ in entries],
        )
        db.execute(
            "UPDATE inference_credentials SET last_used_at=?,window=?,window_used=? WHERE id=?",
            (at, window, count + size, str(identifier)),
        )

    def own_access(self, identifier):
        with self.store.connection() as db:
            db.execute("BEGIN")
            row = self._row(db, identifier)
            self._active(row)
            record = self._public(db, row)
            return {
                "kind": "faraday_inference_access",
                "version": 1,
                "checked_at": now(),
                **{
                    key: record[key]
                    for key in (
                        "id",
                        "name",
                        "project",
                        "expires_at",
                        "status",
                        "models",
                        "contracts",
                        "max_requests",
                        "requests_per_minute",
                        "max_concurrency",
                        "max_input_chars",
                        "max_output_tokens",
                        "max_usd",
                        "used",
                        "requests_remaining",
                        "pending",
                        "held_usd",
                        "recorded_charges_usd",
                        "available_usd",
                        "over_limit_usd",
                    )
                },
            }

    def own_request(self, identifier, request_id):
        with self.store.connection() as db:
            db.execute("BEGIN")
            row = self._row(db, identifier)
            self._active(row)
            self._policy(row)
            if not db.execute(
                "SELECT 1 FROM inference_credential_requests "
                "WHERE credential_id=? AND request_id=?",
                (str(identifier), request_id),
            ).fetchone():
                raise KeyError(request_id)
            record = self.inference.request(request_id, db)
            return self.receipt(record)

    @staticmethod
    def receipt(record):
        return {
            key: record[key]
            for key in (
                "id",
                "endpoint",
                "model",
                "alias_revision",
                "status",
                "started_at",
                "finished_at",
                "max_output_tokens",
                "usage",
                "estimated_token_cost_usd",
                "elapsed_ms",
                "streaming",
                "time_to_first_token_ms",
                "finish_reason",
                "failure_code",
            )
            if key in record
        }
