"""Saved endpoint choices with exact-version, local-host registration only."""

import json
from typing import Literal
from uuid import UUID, uuid4

from pydantic import Field

from .inference_models import InferenceEndpoint
from .learning_models import Contract, Digest
from .portable_runtime import content_digest
from .store import Conflict, now
from .trace_redaction import redact


class SetupCreate(Contract):
    id: UUID = Field(default_factory=uuid4)
    config: InferenceEndpoint


class SetupReview(Contract):
    expected_digest: Digest


class SetupUpdate(SetupReview):
    config: InferenceEndpoint


class SetupSnapshot(Contract):
    id: UUID
    tenant: str
    revision: int = Field(ge=1, le=1000, strict=True)
    created_at: str
    updated_at: str
    config: InferenceEndpoint
    state: Literal["draft", "withdrawn"]
    previous_digest: Digest | None
    digest: Digest


class SetupReceipt(Contract):
    setup_id: UUID
    setup_digest: Digest
    tenant: str
    endpoint: str
    endpoint_digest: Digest
    approved_at: str
    actor: Literal["local-operator"]
    digest: Digest


class InferenceSetups:
    def __init__(self, service, settings):
        self.service, self.store, self.tenant = service, service.store, settings.tenant
        with self.store.connection() as db:
            db.executescript("""
                CREATE TABLE IF NOT EXISTS inference_setups (
                    id TEXT PRIMARY KEY, tenant TEXT NOT NULL,
                    create_digest TEXT NOT NULL, body TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS inference_setup_receipts (
                    setup_id TEXT PRIMARY KEY, body TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS inference_setup_events (
                    seq INTEGER PRIMARY KEY AUTOINCREMENT, setup_id TEXT NOT NULL,
                    at TEXT NOT NULL, action TEXT NOT NULL, actor TEXT NOT NULL,
                    detail TEXT NOT NULL
                );
            """)

    def _config(self, endpoint):
        self.service.traces.validate(endpoint)
        config = endpoint.model_dump(mode="json")

        # Check values, not schema field names such as max_output_tokens or api_key_env.
        def strings(value):
            if isinstance(value, dict):
                return [s for v in value.values() for s in strings(v)]
            if isinstance(value, list):
                return [s for v in value for s in strings(v)]
            return [value] if isinstance(value, str) else []

        if any(redact(value)[1] for value in strings(config)):
            raise ValueError(
                "Remove secrets from setup fields; enter credential variable names only"
            )
        if len(json.dumps(config).encode()) > 60000:
            raise ValueError("Endpoint setup must fit within 60 KiB")
        return config

    @staticmethod
    def _verified(raw):
        try:
            body = json.loads(raw)
            digest = body.pop("digest")
            if content_digest(body) != digest:
                raise ValueError()
            return {**body, "digest": digest}
        except (ValueError, TypeError, KeyError, AttributeError):
            raise Conflict("Endpoint setup integrity check failed") from None

    def _row(self, db, identifier):
        identifier = str(UUID(str(identifier)))
        row = db.execute(
            "SELECT * FROM inference_setups WHERE id=? AND tenant=?", (identifier, self.tenant)
        ).fetchone()
        if row is None:
            raise KeyError(identifier)
        body = self._verified(row["body"])
        try:
            snapshot = SetupSnapshot.model_validate(body)
            if snapshot.model_dump(mode="json") != body:
                raise ValueError()
            self._config(snapshot.config)
        except (ValueError, TypeError):
            raise Conflict("Endpoint setup integrity check failed") from None
        if body["id"] != identifier or body["tenant"] != self.tenant:
            raise Conflict("Endpoint setup belongs to another workspace")
        return body, row["create_digest"]

    def _receipt(self, db, body):
        row = db.execute(
            "SELECT body FROM inference_setup_receipts WHERE setup_id=?", (body["id"],)
        ).fetchone()
        if row is None:
            return None
        receipt = self._verified(row["body"])
        try:
            if SetupReceipt.model_validate(receipt).model_dump(mode="json") != receipt:
                raise ValueError()
        except (ValueError, TypeError):
            raise Conflict("Endpoint approval receipt integrity check failed") from None
        if (
            receipt["setup_id"] != body["id"]
            or receipt["setup_digest"] != body["digest"]
            or receipt["tenant"] != self.tenant
            or receipt["endpoint"] != body["config"]["name"]
            or receipt["endpoint_digest"] != content_digest(body["config"])
            or body["state"] != "draft"
        ):
            raise Conflict("Endpoint approval receipt does not match this setup")
        row = db.execute(
            "SELECT * FROM inference_endpoints WHERE name=?", (receipt["endpoint"],)
        ).fetchone()
        if row is None or self.service._describe(db, row)["digest"] != receipt["endpoint_digest"]:
            raise Conflict("The registered endpoint does not match its approval receipt")
        return receipt

    def _event(self, db, identifier, action, actor, detail):
        db.execute(
            "INSERT INTO inference_setup_events(setup_id,at,action,actor,detail) VALUES(?,?,?,?,?)",
            (identifier, now(), action, actor, json.dumps(detail)),
        )

    def _save(self, db, body, action, actor):
        body = {key: value for key, value in body.items() if key != "digest"}
        body["digest"] = content_digest(body)
        db.execute("UPDATE inference_setups SET body=? WHERE id=?", (json.dumps(body), body["id"]))
        self._event(db, body["id"], action, actor, body)

    def create(self, request, actor="local-operator"):
        identifier, config = str(request.id), self._config(request.config)
        with self.store.connection() as db:
            db.execute("BEGIN IMMEDIATE")
            if db.execute("SELECT 1 FROM inference_setups WHERE id=?", (identifier,)).fetchone():
                _, original = self._row(db, identifier)
                if original != content_digest(config):
                    raise Conflict("This setup ID saved different choices; use a new ID")
            else:
                if db.execute("SELECT COUNT(*) FROM inference_setups").fetchone()[0] >= 1000:
                    raise Conflict("Saved setup capacity reached; operator maintenance is required")
                at = now()
                body = dict(
                    id=identifier,
                    tenant=self.tenant,
                    revision=1,
                    created_at=at,
                    updated_at=at,
                    config=config,
                    state="draft",
                    previous_digest=None,
                )
                db.execute(
                    "INSERT INTO inference_setups VALUES(?,?,?,?)",
                    (identifier, self.tenant, content_digest(config), "{}"),
                )
                self._save(db, body, "created", actor)
        return self.get(identifier)

    def update(self, identifier, request, actor="local-operator", *, withdraw=False):
        with self.store.connection() as db:
            db.execute("BEGIN IMMEDIATE")
            body, _ = self._row(db, identifier)
            if self._receipt(db, body):
                raise Conflict("This setup is registered. Start a new setup for different choices")
            config = body["config"] if withdraw else self._config(request.config)
            state = "withdrawn" if withdraw else "draft"
            if body["digest"] != request.expected_digest:
                if (
                    body["previous_digest"] != request.expected_digest
                    or body["config"] != config
                    or body["state"] != state
                ):
                    raise Conflict("This setup changed. Reopen it before saving or approving")
            else:
                if body["state"] == "withdrawn":
                    raise Conflict("This setup was withdrawn. Start a new setup")
                if body["revision"] >= 1000:
                    raise Conflict("Setup revision limit reached. Start a new setup")
                self._save(
                    db,
                    {
                        **body,
                        "config": config,
                        "state": state,
                        "revision": body["revision"] + 1,
                        "updated_at": now(),
                        "previous_digest": body["digest"],
                    },
                    "withdrawn" if withdraw else "revised",
                    actor,
                )
        return self.get(identifier)

    def get(self, identifier):
        with self.store.connection() as db:
            db.execute("BEGIN")
            body, _ = self._row(db, identifier)
            receipt = self._receipt(db, body)
            budget, blocker = None, None
            if receipt:
                budget = self.service.budgets.for_endpoint(db, receipt["endpoint"])
            else:
                if db.execute(
                    "SELECT 1 FROM inference_endpoints WHERE name=?", (body["config"]["name"],)
                ).fetchone():
                    blocker = "This endpoint name is already registered. Choose a new name."
                if body["config"]["budget"]:
                    try:
                        budget = self.service.budgets.summary(db, body["config"]["budget"])
                    except KeyError:
                        blocker = "The selected budget does not exist. Edit the setup or create it."
        return {
            **body,
            "status": "registered" if receipt else body["state"],
            "receipt": receipt,
            "budget": budget,
            "registration_blocker": blocker,
        }

    def list(self):
        with self.store.connection() as db:
            rows = db.execute(
                "SELECT id FROM inference_setups WHERE tenant=? ORDER BY rowid DESC LIMIT 200",
                (self.tenant,),
            ).fetchall()
        items, errors = [], []
        for row in rows:
            try:
                items.append(self.get(row["id"]))
            except (KeyError, ValueError, Conflict):
                errors.append({"id": row["id"], "reason": "Setup is unavailable; ask the operator"})
        return {"items": items, "errors": errors}

    def events(self, identifier):
        with self.store.connection() as db:
            body, _ = self._row(db, identifier)
            rows = db.execute(
                "SELECT * FROM inference_setup_events WHERE setup_id=? ORDER BY seq DESC LIMIT 200",
                (body["id"],),
            ).fetchall()
        return [{**dict(row), "detail": json.loads(row["detail"])} for row in rows]

    def apply(self, identifier, review, *, approve=False):
        """Local CLI only: no API route may call this method."""
        with self.store.connection() as db:
            db.execute("BEGIN IMMEDIATE")
            body, _ = self._row(db, identifier)
            if body["digest"] != review.expected_digest:
                raise Conflict("This setup changed. Review its current choices before approval")
            receipt = self._receipt(db, body)
            if body["state"] != "draft":
                raise Conflict("This setup was withdrawn. No destination was registered")
            if not receipt and approve:
                endpoint = self.service._register(
                    db, InferenceEndpoint.model_validate(body["config"])
                )
                receipt = dict(
                    setup_id=body["id"],
                    setup_digest=body["digest"],
                    tenant=self.tenant,
                    endpoint=body["config"]["name"],
                    endpoint_digest=endpoint["digest"],
                    approved_at=now(),
                    actor="local-operator",
                )
                receipt["digest"] = content_digest(receipt)
                db.execute(
                    "INSERT INTO inference_setup_receipts VALUES(?,?)",
                    (body["id"], json.dumps(receipt)),
                )
                self._event(db, body["id"], "registered", "local-operator", receipt)
        return {**self.get(identifier), "preview_only": not approve}
