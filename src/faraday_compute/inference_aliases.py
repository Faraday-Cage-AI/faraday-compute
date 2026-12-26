"""Versioned public model names over already approved, immutable destinations.

Routing never grants application access, registers a URL, starts compute or
resets an endpoint's budget. Each admitted request pins one reviewed revision.
"""

import json
from typing import Annotated

from pydantic import Field, TypeAdapter

from . import rollout_access
from .inference_funding import FundingPreview, monthly_message
from .inference_models import InferenceError
from .learning_models import Contract, Name
from .managed_models import Digest
from .portable_runtime import content_digest
from .store import Conflict, now

Reason = Annotated[str, Field(min_length=1, max_length=1000, pattern=r"\S")]
_NAME = TypeAdapter(Name)
_DIGEST = TypeAdapter(Digest)


class AliasTarget(Contract):
    endpoint: Name
    endpoint_digest: Digest
    budget_digest: Digest
    reason: Reason


class AliasCreate(AliasTarget):
    name: Name


class AliasPromote(AliasTarget):
    expected_digest: Digest


class AliasRollback(Contract):
    expected_digest: Digest
    to_revision: Annotated[int, Field(strict=True, ge=1, le=2**63 - 1)]
    reason: Reason


class AliasState(Contract):
    expected_digest: Digest
    enabled: Annotated[bool, Field(strict=True)]
    reason: Reason


class InferenceAliases:
    def __init__(self, inference):
        self.inference, self.store = inference, inference.store

    @staticmethod
    def _read(row, name):
        if row is None:
            raise KeyError(name)
        try:
            record = json.loads(row["body"])
            if not isinstance(record, dict):
                raise ValueError
            body = {k: v for k, v in record.items() if k != "digest"}
            if (
                record["name"] != name
                or type(record["revision"]) is not int
                or record["revision"] < 1
                or type(record["enabled"]) is not bool
                or content_digest(body) != record["digest"]
            ):
                raise ValueError
            _NAME.validate_python(record["endpoint"])
            _NAME.validate_python(record["project"])
            _DIGEST.validate_python(record["endpoint_digest"])
            _DIGEST.validate_python(record["budget_digest"])
            return record
        except (ValueError, KeyError, TypeError):
            raise Conflict("Model name history failed its integrity check") from None

    def _current(self, db, name):
        record = self._read(
            db.execute("SELECT body FROM inference_aliases WHERE name=?", (name,)).fetchone(),
            name,
        )
        event = db.execute(
            "SELECT body FROM inference_alias_events WHERE name=? AND revision=?",
            (name, record["revision"]),
        ).fetchone()
        if event is None or self._read(event, name) != record:
            raise Conflict("Model name history does not match its current version")
        return record

    def _target(self, db, binding, *, require_available=False):
        row = db.execute(
            "SELECT * FROM inference_endpoints WHERE name=?", (binding["endpoint"],)
        ).fetchone()
        if row is None:
            raise Conflict("Choose an endpoint already registered on this host")
        profile = self.inference._describe(db, row, usage=require_available)
        budget = profile["budget"]
        if (
            profile["digest"] != binding["endpoint_digest"]
            or not budget
            or budget["digest"] != binding["budget_digest"]
        ):
            raise Conflict("The endpoint or budget differs from the version reviewed")
        if binding.get("project", budget["config"]["project"]) != budget["config"]["project"]:
            raise Conflict("A model name must stay within its original budget project")
        if require_available:
            if not profile["enabled"] or not budget["enabled"]:
                raise Conflict("Resume the endpoint and its budget before switching to it")
            if not profile["requests_remaining"] or not budget["can_dispatch"]:
                raise Conflict("The target has no available request or budget allowance")
            if profile["credential_configured"] is False:
                raise Conflict("The target credential is not configured on the host")
            managed = db.execute(
                "SELECT run_id FROM managed_endpoints WHERE endpoint=?", (binding["endpoint"],)
            ).fetchone()
            if managed:
                if self.inference.managed_guard is None:
                    raise Conflict("The managed model controller is unavailable")
                self.inference.managed_guard(db, managed["run_id"])
        return profile

    def _canary(self, db, record):
        stage = record.get("rollout")
        if stage and 0 < stage["percent"] < 100:
            self._target(
                db, {**stage["candidate"], "project": record["project"]}, require_available=True
            )

    def _switch_target(self, db, record, funding):
        target = self._target(db, record, require_available=True)
        config = target["budget"]["config"]
        # A split may be resumed after a pause. Both lanes must still work,
        # but only one receives each request, with the same project and hold.
        self._canary(db, record)
        if (stage := record.get("rollout")) and stage["percent"]:
            access = rollout_access.check(db, self.inference.credentials, record, stage)
            if access.summary(stage["percent"])["blocked"]:
                raise rollout_access.AccessBlocked()
        funding.require_monthly(config["project"], config["reserve_per_request_usd"])
        return target

    def _save(self, db, record):
        body = {k: v for k, v in record.items() if k != "digest"}
        record = {**body, "digest": content_digest(body)}
        encoded = json.dumps(record)
        db.execute(
            "INSERT INTO inference_alias_events VALUES (?,?,?)",
            (record["name"], record["revision"], encoded),
        )
        db.execute(
            "INSERT INTO inference_aliases VALUES (?,?) "
            "ON CONFLICT(name) DO UPDATE SET body=excluded.body",
            (record["name"], encoded),
        )
        return record

    def create(self, request: AliasCreate, actor="local-operator"):
        body = request.model_dump(mode="json")
        with self.store.connection() as db:
            db.execute("BEGIN IMMEDIATE")
            if db.execute(
                "SELECT 1 FROM inference_endpoints WHERE name=? UNION ALL "
                "SELECT 1 FROM inference_aliases WHERE name=?",
                (request.name, request.name),
            ).fetchone():
                raise Conflict("This model name already exists; open its current version")
            funding = FundingPreview(db)
            profile = self._switch_target(db, body, funding)
            record = self._save(
                db,
                {
                    **body,
                    "project": profile["budget"]["config"]["project"],
                    "revision": 1,
                    "enabled": True,
                    "action": "created",
                    "at": now(),
                    "actor": actor,
                    "previous_digest": None,
                    "restored_revision": None,
                },
            )
            return self._describe(db, record, funding)

    def change(self, name, request, actor="local-operator"):
        with self.store.connection() as db:
            db.execute("BEGIN IMMEDIATE")
            current = self._current(db, name)
            if current["digest"] != request.expected_digest:
                raise Conflict("This model name changed; reopen it before saving")
            record = {
                **current,
                "revision": current["revision"] + 1,
                "previous_digest": current["digest"],
                "at": now(),
                "actor": actor,
                "reason": request.reason,
                "restored_revision": None,
            }
            if "rollout" in current and not isinstance(request, AliasState):
                raise Conflict("Finish or roll back this rollout before switching targets")
            if isinstance(request, AliasPromote):
                record.update(
                    endpoint=request.endpoint,
                    endpoint_digest=request.endpoint_digest,
                    budget_digest=request.budget_digest,
                    action="promoted",
                )
            elif isinstance(request, AliasRollback):
                old = self._read(
                    db.execute(
                        "SELECT body FROM inference_alias_events WHERE name=? AND revision=?",
                        (name, request.to_revision),
                    ).fetchone(),
                    name,
                )
                if "rollout" in old:
                    raise Conflict("Choose a stable revision outside a staged rollout")
                if old["revision"] >= current["revision"]:
                    raise Conflict("Choose an earlier revision to restore")
                record.update(
                    **{k: old[k] for k in ("endpoint", "endpoint_digest", "budget_digest")},
                    action="rolled_back",
                    restored_revision=old["revision"],
                )
            elif isinstance(request, AliasState):
                if current["enabled"] == request.enabled:
                    raise Conflict("This model name already has that state")
                record.update(
                    enabled=request.enabled, action="resumed" if request.enabled else "paused"
                )
            else:
                raise ValueError("Unknown model name change")
            # Pausing is always possible. Promotion/rollback never revive a paused
            # alias or expired managed worker, and never restore old budget balances.
            funding = FundingPreview(db)
            if not isinstance(request, AliasState) or request.enabled:
                self._switch_target(db, record, funding)
            saved = self._save(db, record)
            return self._describe(db, saved, funding)

    def _describe(self, db, record, funding=None):
        funding = funding or FundingPreview(db)
        try:
            target = self._target(db, record, require_available=True)
            target = funding.describe(target)
            blocker = None if record["enabled"] else "This model name is paused"
            hold = target["budget"]["config"]["reserve_per_request_usd"]
            if record["enabled"] and (block := funding.monthly_block(record["project"], hold)):
                blocker = monthly_message(block)
        except (Conflict, InferenceError, KeyError, OSError, ValueError):
            target, blocker = None, "Target unavailable; check its current access, lease and budget"
        if not blocker:
            try:
                self._canary(db, record)
            except (Conflict, InferenceError, KeyError, OSError, ValueError):
                blocker = "Canary unavailable. Check its access, lease and budget or roll back."
        return {**record, "target": target, "blocker": blocker}

    def get(self, name):
        with self.store.connection() as db:
            db.execute("BEGIN")
            return self._describe(db, self._current(db, name))

    def list(self, after=""):
        with self.store.connection() as db:
            db.execute("BEGIN")
            rows = db.execute(
                "SELECT name,body FROM inference_aliases WHERE name>? ORDER BY name LIMIT 201",
                (after,),
            ).fetchall()
            items, errors = [], []
            funding = FundingPreview(db)
            for row in rows[:200]:
                try:
                    items.append(self._describe(db, self._current(db, row["name"]), funding))
                except (Conflict, ValueError, KeyError, TypeError):
                    errors.append(
                        {"name": row["name"], "detail": "Model name could not be verified"}
                    )
            return {
                "items": items,
                "errors": errors,
                "next_cursor": rows[199]["name"] if len(rows) > 200 else None,
            }

    def history(self, name, after=0):
        with self.store.connection() as db:
            db.execute("BEGIN")
            self._current(db, name)
            rows = db.execute(
                "SELECT body FROM inference_alias_events WHERE name=? AND revision>? "
                "ORDER BY revision LIMIT 201",
                (name, after),
            ).fetchall()
            items = [self._read(row, name) for row in rows[:200]]
            return {
                "items": items,
                "next_cursor": items[-1]["revision"] if len(rows) > 200 else None,
            }

    def resolve(self, name):
        with self.store.connection() as db:
            db.execute("BEGIN")
            row = db.execute("SELECT body FROM inference_aliases WHERE name=?", (name,)).fetchone()
            if row is None:
                return None
            record = self._read(row, name)
            self.check_binding(db, record)
            return record

    def check_binding(self, db, binding):
        current = self._current(db, binding["name"])
        if current["digest"] != binding["digest"]:
            raise InferenceError(
                409, "The model name changed; review it before retrying", code="model_changed"
            )
        if not current["enabled"]:
            raise InferenceError(403, "This model name is paused", code="model_paused")
        self._target(db, current)
