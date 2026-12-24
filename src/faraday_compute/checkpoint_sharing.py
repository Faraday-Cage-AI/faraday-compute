"""Time-limited access to a checkpoint owned and funded by the original workspace."""

import json
import time
from decimal import Decimal
from typing import Literal
from uuid import UUID

from pydantic import Field, model_validator

from .inference_budget import USD, dollars, micro
from .learning_models import Contract, Digest
from .managed_models import EvaluateSavedModel, ServeSavedModel
from .managed_serving import SavedServing
from .managed_store import TERMINAL
from .managed_weights import approved_export
from .source_data import encode, sha
from .store import Conflict
from .workspaces import HOME, workspace_realm

Permission = Literal["inspect", "evaluate", "serve"]
DENIED = (
    "This checkpoint is unavailable. Check project membership, source approval and link expiry."
)


class ReviewError(Conflict):
    """An actionable message safe to show outside the source workspace."""


class AccessDenied(Conflict):
    def __init__(self):
        super().__init__(DENIED)


class Grant(Contract):
    id: UUID
    artifact_sha256: Digest
    workspace: str = Field(pattern=r"^ws-[a-f0-9]{16}$")
    permissions: list[Permission] = Field(min_length=1, max_length=3)
    expires_at: int = Field(strict=True, gt=0)
    allowance_usd: USD = Decimal(0)

    @model_validator(mode="after")
    def explicit(self):
        if len(set(self.permissions)) != len(self.permissions):
            raise ValueError("Choose each permission once")
        if (self.allowance_usd > 0) != bool({"evaluate", "serve"} & set(self.permissions)):
            raise ValueError("Set an allowance only when granting evaluation or serving")
        return self


class Plan(Contract):
    id: UUID
    action: Literal["evaluate", "serve"]
    seconds: int = Field(strict=True, ge=1, le=86400)
    requests: int = Field(default=0, strict=True, ge=0, le=9999)

    @model_validator(mode="after")
    def bounded(self):
        if (self.action == "serve") != (self.requests > 0):
            raise ValueError("Only serving sessions take a positive request count")
        return self


class Start(Plan):
    approval_sha256: Digest


def _scope(runs):
    return workspace_realm(runs.settings), runs.settings.tenant


def _member(db, realm, space, member, *, lock=True):
    row = db.execute(
        "SELECT role, email, configured FROM control.workspace_members "
        "WHERE realm=? AND space=? AND id=? AND status='active'" + (" FOR SHARE" if lock else ""),
        (realm, space, member),
    ).fetchone()
    if not row:
        raise AccessDenied()
    return row


def _owner(db, runs, member, *, lock=True):
    row = _member(db, _scope(runs)[0], HOME, member, lock=lock)
    configured = {email.lower() for email in runs.settings.access_emails}
    if row["role"] != "admin" or (row["configured"] and row["email"] not in configured):
        raise AccessDenied()
    return row["email"]


def _target_admin(db, runs, target, email, *, lock=True):
    row = db.execute(
        "SELECT id FROM control.workspace_members WHERE realm=? AND space=? AND email=? "
        "AND status='active' AND role='admin'" + (" FOR SHARE" if lock else ""),
        (_scope(runs)[0], target, email),
    ).fetchone()
    if not row:
        raise AccessDenied()
    return row["id"]


def _entry(db, runs, identifier):
    row = db.execute(
        "SELECT * FROM control.checkpoint_shares WHERE realm=? AND tenant=? AND id=?",
        (*_scope(runs), identifier),
    ).fetchone()
    if not row:
        raise AccessDenied()
    return row


def _source(source, target):
    # A company dataset must already name the recipient in every input policy.
    if source["evidence_kind"] != "synthetic" and (
        not source.get("policies")
        or any(target not in policy.get("principals", ()) for policy in source["policies"])
    ):
        raise AccessDenied()


def _authorize(db, runs, grant, space, member, action=None, *, lock=True):
    if (
        grant["revoked_at"] is not None
        or time.time() >= grant["expires_at"]
        or grant["target"] != space
        or space == HOME
        or (action and action not in json.loads(grant["permissions"]))
    ):
        raise AccessDenied()
    issuer = _owner(db, runs, grant["grantor"], lock=lock)
    if _target_admin(db, runs, space, issuer, lock=lock) != grant["target_admin"]:
        raise AccessDenied()
    role = _member(db, grant["realm"], space, member, lock=lock)["role"]
    if action in {"evaluate", "serve"} and role not in {"operator", "admin"}:
        raise AccessDenied()
    return role


def check_execution(runs, run, db=None):
    """Also runs after restart, before new work and on inference reservation."""
    if db is None:
        with runs.store.connection() as conn:
            conn.execute("BEGIN")
            return check_execution(runs, run, conn)
    link = run["serving_from"]
    binding = link["checkpoint_share"]
    grant = _entry(db, runs, binding["id"])
    action = "evaluate" if link.get("evaluation_only") == "checkpoint" else "serve"
    if (
        link["run_id"] != grant["run_id"]
        or binding["action"] != action
        or runs.profile.project != grant["project"]
        or not db.execute(
            "SELECT 1 FROM control.checkpoint_share_events WHERE grant_id=? "
            "AND session_id=? AND member=? AND action=?",
            (grant["id"], run["id"], binding["member"], action),
        ).fetchone()
    ):
        raise AccessDenied()
    _authorize(db, runs, grant, binding["workspace"], binding["member"], action, lock=False)
    _source(run["source"], grant["target"])


def _event(db, grant, member, action, session=None, amount=None):
    db.execute(
        "INSERT INTO "
        "control.checkpoint_share_events(grant_id,at,member,action,session_id,committed_micro) "
        "VALUES(?,?,?,?,?,?)",
        (grant, int(time.time()), member, action, session, amount),
    )


def _terms(row):
    return dict(
        id=row["id"],
        workspace=row["target"],
        expires_at=row["expires_at"],
        permissions=json.loads(row["permissions"]),
        allowance_usd=dollars(row["allowance_micro"]),
        remaining_usd=dollars(row["allowance_micro"] - row["committed_micro"]),
    )


def _parent(db, runs, row):
    parent = runs.journal.get(row["run_id"], db)
    if parent["result"]["artifact"]["sha256"] != row["artifact_sha256"]:
        raise AccessDenied()
    _source(parent["source"], row["target"])
    _inspectable(db, runs, parent)
    return parent


def _inspectable(db, runs, parent):
    if (
        "serving_from" in parent
        or parent["result"].get("artifact", {}).get("kind") != "causal-lm"
        or parent["result"].get("evaluation", {}).get("gate_passed") is not True
    ):
        raise ReviewError("Choose the original training run with a passing evaluation")
    return runs.artifact_access(parent, db=db)


class CheckpointShares:
    def __init__(self, runs):
        self.runs = runs
        self.serving = SavedServing(runs)

    def access(self, run, member, before=None):
        with self.runs.store.connection() as db:
            db.execute("BEGIN")
            email = _owner(db, self.runs, member, lock=False)
            targets = [
                dict(r)
                for r in db.execute(
                    "SELECT w.id,w.name FROM control.workspace_members m JOIN "
                    "control.workspaces w ON w.id=m.space "
                    "WHERE m.realm=? AND m.email=? AND m.space<>? AND "
                    "m.role='admin' AND m.status='active' ORDER BY w.name",
                    (_scope(self.runs)[0], email, HOME),
                )
            ]
            # Do not require a usable artifact to inspect history or remove a grant.
            rows = db.execute(
                "SELECT g.rowid AS grant_cursor, g.id, g.target, g.expires_at, g.permissions, "
                "g.allowance_micro, g.committed_micro, g.grantor, g.submitted_by, "
                "g.artifact_sha256, g.project, g.created_at, g.revoked_at, w.name "
                "FROM control.checkpoint_shares g JOIN "
                "control.workspaces w ON g.target=w.id "
                "WHERE g.realm=? AND g.tenant=? AND g.run_id=? AND g.rowid<? "
                "ORDER BY g.rowid DESC LIMIT 21",
                (*_scope(self.runs), run, before or 2**63 - 1),
            ).fetchall()
            return dict(
                targets=targets,
                items=[
                    dict(
                        **_terms(r),
                        target_name=r["name"],
                        run_id=run,
                        submitted_by=r["submitted_by"],
                        grantor=r["grantor"],
                        artifact_sha256=r["artifact_sha256"],
                        project=r["project"],
                        created_at=r["created_at"],
                        revoked_at=r["revoked_at"],
                    )
                    for r in rows[:20]
                ],
                next_before=rows[19]["grant_cursor"] if len(rows) > 20 else None,
            )

    def grant(self, run, member, body):
        timestamp = int(time.time())
        runs = self.runs
        target = body.workspace
        with runs.store.connection() as db:
            db.execute("BEGIN IMMEDIATE")
            owner = _owner(db, runs, member)
            admin = _target_admin(db, runs, target, owner)
            parent = runs.journal.get(run, db)
            profile = _inspectable(db, runs, parent)
            _source(parent["source"], target)
            if body.allowance_usd:
                if not runs.profile or not runs.profile.compute.aws:
                    raise AccessDenied()
                approved_export(runs, parent, db)
            if body.artifact_sha256 != parent["result"]["artifact"]["sha256"]:
                raise ReviewError("The checkpoint changed. Open it again before sharing.")
            if not time.time() < body.expires_at <= timestamp + 30 * 86400:
                raise ReviewError("Choose an expiry within 30 days")
            result = db.execute(
                "INSERT INTO "
                "control.checkpoint_shares(id,realm,tenant,run_id,artifact_sha256,project,target,"
                "grantor,target_admin,submitted_by,permissions,created_at,"
                "expires_at,allowance_micro) "
                "VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?) ON CONFLICT DO NOTHING RETURNING *",
                (
                    body.id.hex,
                    *_scope(runs),
                    run,
                    body.artifact_sha256,
                    profile.project,
                    target,
                    member,
                    admin,
                    parent.get("submitted_by"),
                    json.dumps(sorted(body.permissions)),
                    timestamp,
                    body.expires_at,
                    micro(body.allowance_usd),
                ),
            ).fetchone()
            if not result:
                raise ReviewError("That link ID has been used. Refresh access before trying again.")
            _event(db, body.id.hex, member, "grant")
            return _terms(result)

    def history(self, identifier, member, before=None):
        with self.runs.store.connection() as db:
            db.execute("BEGIN")
            _owner(db, self.runs, member, lock=False)
            _entry(db, self.runs, identifier)
            rows = db.execute(
                "SELECT seq,at,member,action,session_id,committed_micro FROM "
                "control.checkpoint_share_events "
                "WHERE grant_id=? AND seq<? ORDER BY seq DESC LIMIT 51",
                (identifier, before or 2**63 - 1),
            ).fetchall()
            return dict(
                items=[dict(r) for r in rows[:50]],
                next_before=rows[49]["seq"] if len(rows) > 50 else None,
            )

    def revoke(self, identifier, member):
        runs = self.runs
        with runs.store.connection() as db:
            db.execute("BEGIN IMMEDIATE")
            _owner(db, runs, member)
            grant = _entry(db, runs, identifier)
            if grant["revoked_at"] is None:
                db.execute(
                    "UPDATE control.checkpoint_shares SET revoked_at=? WHERE id=?",
                    (int(time.time()), identifier),
                )
                _event(db, identifier, member, "revoke")
                for r in db.execute(
                    "SELECT session_id FROM control.checkpoint_share_events "
                    "WHERE grant_id=? AND action IN ('evaluate','serve') ORDER BY seq DESC LIMIT 1",
                    (identifier,),
                ):
                    runs.request_stop(db, r["session_id"], member)
        if runs.controller:
            runs.controller.wake()
        return {"revoked": True}

    def _read(self, db, identifier, space, member, action=None, *, lock=True):
        row = _entry(db, self.runs, identifier)
        role = _authorize(db, self.runs, row, space, member, action, lock=lock)
        parent = _parent(db, self.runs, row)
        return row, parent, role

    def detail(self, identifier, space, member):
        with self.runs.store.connection() as db:
            db.execute("BEGIN")
            row, parent, role = self._read(db, identifier, space, member, lock=False)
            if self._recent_view(db, identifier, member):
                return self._detail(db, row, parent, role)
        # Log only the first view per member per minute. Re-read under the
        # writer lock because membership or source consent might have changed.
        with self.runs.store.connection() as db:
            db.execute("BEGIN IMMEDIATE")
            row, parent, role = self._read(db, identifier, space, member)
            if not self._recent_view(db, identifier, member):
                _event(db, identifier, member, "view")
            return self._detail(db, row, parent, role)

    @staticmethod
    def _recent_view(db, identifier, member):
        return db.execute(
            "SELECT 1 FROM control.checkpoint_share_events WHERE grant_id=? AND action='view' "
            "AND member=? AND at>? LIMIT 1",
            (identifier, member, int(time.time()) - 60),
        ).fetchone()

    def _detail(self, db, row, parent, role):
        identifier = row["id"]
        terms = _terms(row)
        if "inspect" in terms["permissions"]:
            terms["checkpoint"] = dict(
                name=parent["request"]["name"],
                model=parent["request"]["model"],
                project=row["project"],
                run_id=row["run_id"],
                artifact_sha256=row["artifact_sha256"],
                evaluation=_score(parent),
            )
        if role != "viewer":
            last = db.execute(
                "SELECT session_id FROM control.checkpoint_share_events "
                "WHERE grant_id=? AND action IN ('evaluate','serve') ORDER BY seq DESC LIMIT 1",
                (identifier,),
            ).fetchone()
            if last:
                terms["session"] = _session(self._session(db, identifier, last["session_id"]))
        terms["can_run"] = role in {"admin", "operator"}
        return terms

    def _quote(self, db, row, body, member):
        if time.time() + body.seconds >= row["expires_at"]:
            raise ReviewError("Choose a shorter session that fits before the link expires.")
        try:
            _, _, quote = self.serving._review(
                db,
                row["run_id"],
                body.seconds,
                body.requests,
                target="checkpoint" if body.action == "evaluate" else None,
                shared=True,
            )
        except Conflict:
            raise ReviewError(
                "The owner cannot start this session. Check capacity, limits "
                "and any active session."
            ) from None
        compute = micro(Decimal(quote["max_serving_usd"]))
        requests = micro(Decimal(quote["inference_reserve_per_request_usd"])) * body.requests
        total = compute + requests
        if total > row["allowance_micro"] - row["committed_micro"]:
            raise ReviewError(
                "This session exceeds the remaining share allowance. Try less "
                "time or fewer requests."
            )
        summary = dict(
            id=body.id.hex,
            action=body.action,
            seconds=body.seconds,
            requests=body.requests,
            grant_id=row["id"],
            compute_usd=dollars(compute),
            requests_usd=dollars(requests),
            total_usd=dollars(total),
            expires_at=row["expires_at"],
            remaining_usd=dollars(row["allowance_micro"] - row["committed_micro"]),
            charged_to="owner",
            reserved=False,
        )
        summary["approval_sha256"] = sha(encode([summary, quote["quote_sha256"], member]))
        return summary, quote, total

    def quote(self, identifier, space, member, body):
        with self.runs.store.connection() as db:
            db.execute("BEGIN")
            row, _, _ = self._read(db, identifier, space, member, body.action, lock=False)
            return self._quote(db, row, body, member)[0]

    def _session(self, db, identifier, session):
        if not db.execute(
            "SELECT 1 FROM control.checkpoint_share_events WHERE grant_id=? AND session_id=? "
            "AND action IN ('evaluate','serve')",
            (identifier, session),
        ).fetchone():
            raise AccessDenied()
        run = self.runs.journal.get(session, db)
        if run.get("serving_from", {}).get("checkpoint_share", {}).get("id") != identifier:
            raise AccessDenied()
        return run

    def launch(self, identifier, space, member, body):
        binding = dict(
            id=identifier,
            member=member,
            workspace=space,
            action=body.action,
            request_sha256=sha(encode(body.model_dump(mode="json"))),
        )
        runs = self.runs
        if runs.profile and runs.profile.customer_cloud:
            # Verify the grant before any provider read. Recheck under the admission lock.
            with runs.store.connection() as db:
                db.execute("BEGIN")
                self._read(db, identifier, space, member, body.action, lock=False)
            runs.check_new_destination(body.id.hex)
        with runs.store.connection() as db:
            db.execute("BEGIN IMMEDIATE")
            row, _, _ = self._read(db, identifier, space, member, body.action)
            if db.execute("SELECT 1 FROM managed_runs WHERE id=?", (body.id.hex,)).fetchone():
                run = self._session(db, identifier, body.id.hex)
                if run["serving_from"]["checkpoint_share"] != binding:
                    raise ReviewError("This request ID is already in use.")
                return _session(run)
            plan, quote, total = self._quote(db, row, body, member)
            if plan["approval_sha256"] != body.approval_sha256:
                raise ReviewError("The review changed. Check the cost again.")
            args = dict(
                id=body.id,
                quote_sha256=quote["quote_sha256"],
                max_serving_usd=quote["max_serving_usd"],
                serving_seconds=body.seconds,
            )
            job = (
                ServeSavedModel(**args, serving_requests=body.requests)
                if body.action == "serve"
                else EvaluateSavedModel(**args, target="checkpoint")
            )
            self.serving.admit(db, row["run_id"], job, member, share=binding)
            if time.time() + body.seconds >= row["expires_at"]:
                raise AccessDenied()
            db.execute(
                "UPDATE control.checkpoint_shares SET committed_micro=committed_micro+? WHERE id=?",
                (total, identifier),
            )
            _event(db, identifier, member, body.action, body.id.hex, total)
            result = _session(self._session(db, identifier, body.id.hex))
        runs.controller.wake()
        return result

    def stop(self, identifier, space, member, session):
        runs = self.runs
        with runs.store.connection() as db:
            db.execute("BEGIN IMMEDIATE")
            row = _entry(db, runs, identifier)
            if space != row["target"]:
                raise AccessDenied()
            run = self._session(db, identifier, session)
            _authorize(
                db, runs, row, space, member, run["serving_from"]["checkpoint_share"]["action"]
            )
            stopped = runs.request_stop(db, session, member)
            if not run["stop_requested"] and run["phase"] not in TERMINAL:
                _event(db, identifier, member, "stop", session)
        if runs.controller:
            runs.controller.wake()
        return _session(stopped)

    def ask(self, identifier, space, member, session, body):
        from .inference_models import ChatRequest, InferenceError

        runs = self.runs
        endpoint = "managed-" + session

        def authorized():
            with runs.store.connection() as db:
                db.execute("BEGIN")
                self._read(db, identifier, space, member, "serve", lock=False)
                run = self._session(db, identifier, session)
                if (
                    run["phase"] != "serving"
                    or run["stop_requested"]
                    or run["result"].get("endpoint", {}).get("model") != endpoint
                    or not db.execute(
                        "SELECT 1 FROM managed_endpoints WHERE run_id=? AND endpoint=?",
                        (session, endpoint),
                    ).fetchone()
                ):
                    raise AccessDenied()

        authorized()
        try:
            if runs.inference.endpoint(endpoint, usage=False)["config"].get("trace"):
                raise AccessDenied()
            request = ChatRequest(
                model=endpoint,
                messages=[{"role": "user", "content": body.prompt}],
                max_tokens=body.max_tokens,
            )
            result = runs.inference.complete(
                request, request_id=body.id.hex, admission_check=authorized
            )
        except InferenceError as exc:
            raise ReviewError(
                "Could not confirm an answer. Check session and request limits "
                "before sending again."
            ) from exc
        authorized()
        with runs.store.connection() as db:
            db.execute("BEGIN IMMEDIATE")
            self._read(db, identifier, space, member, "serve")
            _event(db, identifier, member, "prompt", session)
        return {"answer": result["choices"][0]["message"]["content"]}


def _score(run):
    summary = run["result"].get("evaluation", {})
    return {
        k: summary[k]
        for k in ("score", "total", "passed", "gate_passed")
        if k in summary and type(summary[k]) in (int, float, bool)
    }


def _session(run):
    action = run["serving_from"]["checkpoint_share"]["action"]
    return dict(
        id=run["id"],
        phase=run["phase"],
        action=action,
        stop_requested=run["stop_requested"],
        finished=run["phase"] in TERMINAL,
        **(
            {"evaluation": _score(run)}
            if action == "evaluate"
            else {"max_output_tokens": run["request"]["evaluation"]["max_tokens"]}
        ),
    )


class Prompt(Contract):
    id: UUID
    prompt: str = Field(strict=True, min_length=1, max_length=8192)
    max_tokens: int = Field(default=1, strict=True, ge=1, le=8192)
