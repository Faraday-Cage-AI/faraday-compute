"""Explicit release approvals for one immutable pair of managed inference endpoints."""

import json
import time
from typing import Literal
from uuid import UUID

from pydantic import ConfigDict, Field, model_serializer, model_validator

from . import rollout_access, rollout_evidence, rollout_health
from .inference_aliases import Reason
from .inference_funding import FundingPreview, RouteFundingBlocked
from .inference_models import ChatRequest, InferenceError
from .learning_models import Contract, Digest, Name
from .portable_runtime import content_digest
from .store import Conflict, now
from .workspaces import HOME, workspace_realm


class Criteria(Contract):
    min_samples: int = Field(strict=True, ge=1, le=1000000)
    min_score: float = Field(strict=True, gt=0, le=1, allow_inf_nan=False)
    max_error_rate: float = Field(strict=True, ge=0, lt=1, allow_inf_nan=False)
    max_p95_ms: int = Field(strict=True, ge=1, le=3600000)
    max_service_p95_ms: int | None = Field(default=None, strict=True, ge=1, le=3600000)

    @model_serializer(mode="wrap")
    def preserve_approval_digest(self, handler):
        # Preserve both the preview and the nested retry fingerprint on Pydantic 2.10+.
        values = handler(self)
        if self.max_service_p95_ms is None:
            values.pop("max_service_p95_ms", None)
        return values


class Proposal(Contract):
    id: UUID
    expected_digest: Digest
    action: Literal["shadow", "advance", "rollback"]
    reason: Reason
    endpoint: Name | None = None
    policy: Criteria | None = None

    @model_validator(mode="after")
    def shape(self):
        if self.action == "shadow":
            if not self.endpoint or not self.policy:
                raise ValueError("Choose a candidate and release limits")
        elif self.endpoint or self.policy:
            raise ValueError("The candidate and limits stay fixed for the entire rollout")
        return self


class Approval(Proposal):
    approval_sha256: Digest


class Shadow(Contract):
    model_config = ConfigDict(str_strip_whitespace=False)
    id: UUID
    expected_digest: Digest
    prompt: str = Field(strict=True, min_length=1, max_length=65536, pattern=r"\S")
    expected: str = Field(strict=True, min_length=1, max_length=65536, pattern=r"\S")
    max_tokens: int = Field(strict=True, ge=1, le=8192)


def _summary(row):
    return dict(
        id=row["id"],
        status=row["status"],
        actor=row["actor"],
        submitted_at=row["submitted_at"],
        desired=json.loads(row["desired"]),
        outcome=json.loads(row["outcome"]) if row["outcome"] else None,
    )


def _transition(current, stage, proposal, actor):
    record = dict(
        current,
        revision=current["revision"] + 1,
        previous_digest=current["digest"],
        action="rollout_" + proposal.action,
        reason=proposal.reason,
        at=now(),
        actor=actor,
        restored_revision=None,
    )
    old = current.get("rollout")
    if stage:
        record["rollout"] = stage
        serving = stage["candidate"] if stage["percent"] == 100 else stage["baseline"]
    else:
        del record["rollout"]
        if proposal.action == "rollback":
            serving = old["baseline"]
            record["restored_revision"] = old["baseline_revision"]
        else:
            serving = old["candidate"]
    record.update(rollout_evidence.binding(serving))
    return record


class Rollouts:
    def __init__(self, runs, member=None):
        self.member = member
        self.runs = runs
        self.service = runs.inference
        self.aliases = self.service.aliases
        self.store = runs.store

    def _authority(self, db, actor):
        if not self.member:
            if actor != "operator-token":
                raise Conflict("Refresh your operator access")
            return
        user = db.execute(
            "SELECT email,role,configured FROM control.workspace_members "
            "WHERE realm=? AND space=? AND id=? AND status='active' FOR SHARE",
            (workspace_realm(self.runs.settings), HOME, self.member),
        ).fetchone()
        if (
            not user
            or user["email"] != actor
            or user["role"] not in {"admin", "operator"}
            or (
                user["configured"]
                and actor not in {e.lower() for e in self.runs.settings.access_emails}
            )
        ):
            raise Conflict("Operator access changed. Review the current release.")

    def _current(self, db, name, digest):
        record = self.aliases._current(db, name)
        if record["digest"] != digest:
            raise Conflict("The model name changed. Review its current destination.")
        return record

    def read(self, name, shadow_request_id: UUID | None = None):
        with self.store.connection() as db:
            db.execute("BEGIN")
            current = self.aliases._current(db, name)
            stage = current.get("rollout")
            recent = (
                rollout_health.shadow_receipts(db, name, stage_id=stage["stage_id"])
                if stage and stage["percent"] == 0
                else []
            )
            found = (
                rollout_health.shadow_receipts(db, name, request_id=shadow_request_id)
                if shadow_request_id
                else []
            )
            return dict(
                name=name,
                recent_shadow_checks=recent,
                shadow_check=found[0] if found else None,
                digest=current["digest"],
                revision=current["revision"],
                enabled=current["enabled"],
                endpoint=current["endpoint"],
                observed=stage,
                application_access=rollout_access.check(
                    db, self.service.credentials, current, stage
                )
                if stage
                else None,
                monthly_blocker=FundingPreview(db).monthly_block(
                    current["project"], stage["baseline"]["reserve_usd"]
                )
                if stage
                else None,
                health=rollout_health.report(db, stage) if stage else None,
                attempts=[
                    _summary(row)
                    for row in db.execute(
                        "SELECT * FROM rollout_attempts WHERE name=? ORDER BY rowid DESC LIMIT 10",
                        (name,),
                    )
                ],
            )

    def _plan(self, db, name, body, actor):
        self._authority(db, actor)
        current = self._current(db, name, body.expected_digest)
        old = current.get("rollout")
        health = None
        if body.action != "rollback" and not current["enabled"]:
            raise Conflict("Resume the name before advancing")
        if body.action == "shadow":
            if old:
                raise Conflict("Finish or roll back the current rollout first")
            row = db.execute(
                "SELECT * FROM inference_endpoints WHERE name=?", (body.endpoint,)
            ).fetchone()
            if not row:
                raise Conflict("Choose a registered candidate")
            profile = self.service._describe(db, row, usage=False)
            if not profile.get("budget"):
                raise Conflict("The candidate needs an approved budget")
            candidate = dict(
                endpoint=body.endpoint,
                endpoint_digest=profile["digest"],
                budget_digest=profile["budget"]["digest"],
            )
            policy = body.policy.model_dump(mode="json")
            baseline, candidate, configs = rollout_evidence.pair(
                self.runs, db, current, candidate, policy
            )
            stage = dict(
                id=body.id.hex,
                stage_id=body.id.hex,
                percent=0,
                baseline=baseline,
                candidate=candidate,
                policy=policy,
                baseline_revision=current["revision"],
            )
        elif not old:
            raise Conflict("This model name has no active rollout")
        elif body.action == "rollback":
            # This must work when the candidate is unavailable. A paused name stays paused.
            checked, config = rollout_evidence.evidence(
                self.runs, db, old["baseline"], current["project"]
            )
            if checked != old["baseline"]:
                raise Conflict("The previous model or its source has changed")
            configs = [config]
            stage = None
        else:
            health = rollout_health.report(db, old)
            if health["blockers"]:
                raise Conflict(" · ".join(health["blockers"]))
            baseline, candidate, configs = rollout_evidence.pair(
                self.runs,
                db,
                {**old["baseline"], "project": current["project"]},
                old["candidate"],
                old["policy"],
            )
            if baseline != old["baseline"] or candidate != old["candidate"]:
                raise Conflict("The evaluated release changed. Review rollback.")
            next_percent = {0: 10, 10: 50, 50: 100, 100: None}[old["percent"]]
            stage = (
                None
                if next_percent is None
                else dict(old, stage_id=body.id.hex, percent=next_percent)
            )
        target = stage or old
        # Both lanes have the same immutable project and per-request hold.
        # Read the live balance on preview and again under the final write lock.
        # Rollback must remain independent of the candidate's own availability.
        FundingPreview(db).require_monthly(current["project"], target["baseline"]["reserve_usd"])
        percent = stage["percent"] if stage else (0 if body.action == "rollback" else 100)
        # This set can change while SageMaker is being checked. Recompute it
        # inside the final admission lock without persisting identities in approvals.
        access = None
        if body.action != "rollback":
            access = rollout_access.check(db, self.service.credentials, current, target)
            if body.action == "advance" and access.summary(percent)["blocked"]:
                raise rollout_access.AccessBlocked()
        desired = dict(
            action=body.action,
            reason=body.reason,
            name=name,
            stage=body.id.hex,
            percent=percent,
            final=stage is None,
            baseline=target["baseline"],
            candidate=target["candidate"],
            policy=target["policy"],
            enabled=current["enabled"],
        )
        # Live counts can change during review. Bind the limit and fixed evidence,
        # then recompute the whole gate under the admission lock at commit.
        digest = content_digest([current["digest"], actor, self.member, desired])
        plan = dict(
            approval_sha256=digest, desired=desired, health=health, application_access=access
        )
        return plan, current, stage, configs

    def preview(self, name, body, actor):
        with self.store.connection() as db:
            db.execute("BEGIN")
            return self._plan(db, name, body, actor)[0]

    def apply(self, name, body, actor):
        identifier = body.id.hex
        fingerprint = content_digest([name, actor, self.member, body.model_dump(mode="json")])

        def prior(db):
            row = db.execute("SELECT * FROM rollout_attempts WHERE id=?", (identifier,)).fetchone()
            if row and row["request_digest"] != fingerprint:
                raise Conflict("That approval ID is already in use")
            return row

        with self.store.connection() as db:
            db.execute("BEGIN IMMEDIATE")
            existing = prior(db)
            if existing and existing["status"] != "checking":
                return _summary(existing)
            try:
                plan, _, _, configs = self._plan(db, name, body, actor)
                if body.approval_sha256 != plan["approval_sha256"]:
                    raise Conflict("This release differs from the reviewed plan")
            except (Conflict, InferenceError, KeyError, OSError, ValueError) as exc:
                if not existing:
                    raise
                return self._fail(db, identifier, exc)
            if not existing:
                db.execute(
                    "INSERT INTO rollout_attempts(id,name,actor,submitted_at,request_digest,"
                    "base_digest,desired,status) "
                    "VALUES (?,?,?,?,?,?,?,'checking')",
                    (
                        identifier,
                        name,
                        actor,
                        now(),
                        fingerprint,
                        body.expected_digest,
                        json.dumps(plan["desired"]),
                    ),
                )
        # No lock spans provider I/O. A lost reply only repeats read-only checks.
        try:
            rollout_evidence.verify(configs)
            with self.store.connection() as db:
                db.execute("BEGIN IMMEDIATE")
                row = prior(db)
                if row["status"] != "checking":
                    return _summary(row)
                final, current, stage, _ = self._plan(db, name, body, actor)
                if final["approval_sha256"] != body.approval_sha256:
                    raise Conflict("Release evidence changed before the switch")
                saved = self.aliases._save(db, _transition(current, stage, body, actor))
                outcome = dict(
                    at=now(),
                    revision=saved["revision"],
                    digest=saved["digest"],
                    health=final["health"],
                )
                db.execute(
                    "UPDATE rollout_attempts SET status='applied',outcome=? WHERE id=?",
                    (json.dumps(outcome), identifier),
                )
                return _summary(prior(db))
        except (Conflict, InferenceError, KeyError, OSError, ValueError) as exc:
            with self.store.connection() as db:
                db.execute("BEGIN IMMEDIATE")
                return self._fail(db, identifier, exc)

    @staticmethod
    def _fail(db, identifier, error):
        reason = "Verification failed. Check access, deployment, health and capacity."
        if isinstance(error, (RouteFundingBlocked, rollout_access.AccessBlocked)):
            reason = str(error)
        db.execute(
            "UPDATE rollout_attempts SET status='failed',outcome=? "
            "WHERE id=? AND status='checking'",
            (json.dumps(dict(at=now(), reason=reason)), identifier),
        )
        return _summary(
            db.execute("SELECT * FROM rollout_attempts WHERE id=?", (identifier,)).fetchone()
        )

    def shadow(self, name, body, actor):
        service_started = time.perf_counter()
        with self.store.connection() as db:
            db.execute("BEGIN")
            self._authority(db, actor)
            route = self._current(db, name, body.expected_digest)
            stage = route.get("rollout")
            if not stage or stage["percent"] != 0:
                raise Conflict("Start a shadow stage first")
        prompt = ChatRequest(
            model=name,
            messages=[{"role": "user", "content": body.prompt}],
            max_tokens=body.max_tokens,
        )
        return self.service.complete(
            prompt,
            request_id=str(body.id),
            expected_alias_digest=body.expected_digest,
            service_started=service_started,
            shadow_review=rollout_health.ShadowReview(stage["stage_id"], body.expected, actor),
        )

    def grade(self, name, body, actor):
        with self.store.connection() as db:
            db.execute("BEGIN IMMEDIATE")
            self._authority(db, actor)
            stage = self._current(db, name, body.expected_digest).get("rollout")
            if not stage or not stage["percent"]:
                raise Conflict("Only live candidate requests need review")
            return rollout_health.record_grade(
                db, stage["stage_id"], str(body.request_id), "candidate", body.passed, actor
            )
