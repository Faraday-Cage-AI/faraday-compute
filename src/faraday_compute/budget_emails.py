"""Personal, opt-in SES budget notifications for company administrators."""

import asyncio
import hashlib
import json
import logging
import os
import secrets
import time
from contextlib import asynccontextmanager, closing

from botocore.config import Config
from botocore.exceptions import (
    ClientError,
    ConnectTimeoutError,
    EndpointConnectionError,
    NoCredentialsError,
)
from botocore.session import Session
from fastapi import APIRouter, Request
from pydantic import Field, StrictBool

from . import workspace_budget
from .learning_models import Contract
from .store import Conflict, now
from .workspaces import Invitation, deny

LOG = logging.getLogger(__name__)
INTERVAL = 60


class EmailChange(Contract):
    enabled: StrictBool
    expected_revision: int = Field(strict=True, ge=0, le=2**53 - 1)


def levels(summary):
    """Persist threshold marks only, without copying project names to the directory."""
    if not summary["revision"]:
        return {}
    result = {"workspace": summary["status"]}
    for row in summary["projects"]:
        key = hashlib.sha256(row["project"].encode()).hexdigest()
        result[key] = row["status"]
    return {k: {"ok": 0, "near": 1, "exhausted": 2}[s] for k, s in result.items()}


def message(changes, origin, space):
    lines = []
    for level, text in ((2, "exhausted"), (1, "at least 80% committed")):
        if changes.get("workspace") == level:
            lines.append(f"Your monthly workspace budget is {text}.")
        count = sum(k != "workspace" and v == level for k, v in changes.items())
        if count:
            noun = "project budget is" if count == 1 else "project budgets are"
            lines.append(f"{count} {noun} {text}.")
    lines += [
        "",
        "Commitments include pending holds and storage reserves.",
        "Sign in to review usage or turn off budget emails.",
        f"{origin}/studio/budgets?workspace={space}",
    ]
    return {
        "Simple": {
            "Subject": {"Data": "Faraday Studio budget alert"},
            "Body": {"Text": {"Data": "\n".join(lines)}},
        }
    }


class BudgetEmails:
    def __init__(self, directory, space, store, draining):
        self.directory, self.space = directory, space
        self.store, self.draining = store, draining
        self.key = (directory.realm, space)
        self.sender = os.getenv("FARADAY_BUDGET_EMAIL_FROM", "")
        self.region = os.getenv("FARADAY_BUDGET_EMAIL_REGION", "")
        self.available = bool(self.sender and self.region and directory.settings.studio_origin)
        if self.sender or self.region:
            if not self.available or self.region not in Session().get_available_regions("sesv2"):
                raise ValueError("Budget email requires company access, an SES region and a sender")
            self.sender = Invitation.company_email(self.sender)

    def router(self):
        router = APIRouter(prefix="/v1/workspace-budget", tags=["Workspaces"])

        @router.get("/email")
        def status(request: Request):
            return self.preference(request.state.principal)

        @router.post("/email")
        def save(request: Request, body: EmailChange):
            return self.preference(request.state.principal, body)

        return router

    def preference(self, principal, change=None):
        actor = principal.get("email")
        if not actor or principal["method"] != "cloudflare_access":
            deny()
        with self.directory.store.connection() as db:
            db.execute("BEGIN IMMEDIATE" if change else "BEGIN")
            if principal["expires_at"] <= time.time():
                deny()
            self.directory._admin(db, self.space, actor)
            member = self.directory._member(db, self.space, actor)["id"]
            key = (*self.key, member)
            sql = "SELECT * FROM budget_emails WHERE realm=? AND space=? AND member=?"
            row = db.execute(sql, key).fetchone()
            if change:
                if change.expected_revision != (row["revision"] if row else 0):
                    raise Conflict("Budget email preferences changed. Refresh and try again.")
                if change.enabled and not self.available:
                    raise Conflict("Email delivery is unavailable. Ask your operator to enable it.")
                if change.enabled:
                    try:
                        Invitation.company_email(actor)
                    except ValueError:
                        raise Conflict("This sign-in cannot receive budget emails.") from None
                db.execute(
                    "INSERT INTO budget_emails (realm,space,member,enabled,revision) "
                    "VALUES (?,?,?,?,1) ON CONFLICT(realm,space,member) DO UPDATE SET "
                    "enabled=excluded.enabled,revision=budget_emails.revision+1,attempt=NULL",
                    (*key, change.enabled),
                )
                action = "budget_emails_enabled" if change.enabled else "budget_emails_disabled"
                self.directory._audit(db, self.space, actor, action)
                row = db.execute(sql, key).fetchone()
            return {
                "available": self.available,
                "enabled": bool(row and row["enabled"]),
                "revision": row["revision"] if row else 0,
                "last_attempt_at": row["attempted_at"] if row else None,
                "last_status": row["status"] if row else None,
            }

    @asynccontextmanager
    async def run(self):
        if not self.available:
            yield
            return
        stop = asyncio.Event()

        async def watch():
            while not stop.is_set() and not self.draining.is_set():
                try:
                    await asyncio.to_thread(self.check)
                except Exception:
                    # Never log provider responses, project names or addresses.
                    LOG.warning("Budget email check failed")
                try:
                    await asyncio.wait_for(stop.wait(), INTERVAL)
                except TimeoutError:
                    pass

        task = asyncio.create_task(watch())
        try:
            yield
        finally:
            stop.set()
            await task

    def check(self):
        if not self.available or self.draining.is_set():
            return
        with self.directory.store.connection() as db:
            recipients = db.execute(
                "SELECT member,revision FROM budget_emails WHERE realm=? AND space=? "
                "AND enabled=1 AND retry_at<=?",
                (*self.key, time.time()),
            ).fetchall()
        if not recipients:
            return
        summary = workspace_budget.read(self.store)
        current = levels(summary)
        if not any(current.values()):
            return
        for member, revision in recipients:
            if self.draining.is_set():
                return
            self._notify(member, revision, summary["period_start"], current)

    def _notify(self, member, revision, period, current):
        key = (*self.key, member, revision)
        with self.directory.store.connection() as db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute(
                "SELECT b.*,m.email FROM budget_emails b JOIN workspace_members m "
                "ON m.id=b.member AND m.realm=b.realm AND m.space=b.space "
                "WHERE b.realm=? AND b.space=? AND b.member=? AND b.revision=? "
                "AND b.enabled=1 AND b.retry_at<=?",
                (*key, time.time()),
            ).fetchone()
            if not row or self.directory._role(db, self.space, row["email"]) != "admin":
                return
            if row["period"] and row["period"] > period:
                return
            prior = json.loads(row["notified"]) if row["period"] == period else {}
            changes = {k: v for k, v in current.items() if v > prior.get(k, 0)}
            if not changes:
                return
            # A removed cap may be restored before the next reset.
            updated = prior | changes
            # Mark before calling SES. A crash or an unknown response must not
            # cause a second submission. Never hold a DB lock over the network.
            token = secrets.token_hex(16)
            db.execute(
                "UPDATE budget_emails SET period=?,notified=?,attempt=?,attempted_at=?,"
                "status='unconfirmed',retry_at=? WHERE realm=? AND space=? "
                "AND member=? AND revision=?",
                (period, json.dumps(updated), token, now(), int(time.time()) + INTERVAL, *key),
            )
        content = message(changes, self.directory.settings.studio_origin, self.space)
        status = self._send(key, token, content)
        if status == "unconfirmed":
            return
        retry = status == "retrying"
        with self.directory.store.connection() as db:
            db.execute(
                "UPDATE budget_emails SET status=?,notified=?,retry_at=?,attempt=NULL "
                "WHERE realm=? AND space=? AND member=? AND revision=? AND attempt=?",
                (
                    status,
                    json.dumps(prior if retry else updated),
                    int(time.time()) + 300 if retry else 0,
                    *key,
                    token,
                ),
            )

    def _recipient(self, key, token):
        # Loading AWS credentials can take time. Check the claim and current
        # admin grant again immediately before handing anything to SES.
        if self.draining.is_set():
            return
        with self.directory.store.connection() as db:
            db.execute("BEGIN")
            row = db.execute(
                "SELECT m.email FROM budget_emails b JOIN workspace_members m "
                "ON m.id=b.member AND m.realm=b.realm AND m.space=b.space "
                "WHERE b.realm=? AND b.space=? AND b.member=? AND b.revision=? "
                "AND b.enabled=1 AND b.attempt=?",
                (*key, token),
            ).fetchone()
            if row and self.directory._role(db, self.space, row["email"]) == "admin":
                return row["email"]

    def _send(self, key, token, content):
        try:
            config = Config(
                retries={"total_max_attempts": 1},
                connect_timeout=3,
                read_timeout=5,
                ignore_configured_endpoint_urls=True,
            )
            client = Session().create_client("sesv2", region_name=self.region, config=config)
        except Exception:
            # No request has been handed to a transport yet.
            return "retrying"
        try:
            with closing(client):
                address = self._recipient(key, token)
                if not address:
                    return "retrying"
                reply = client.send_email(
                    FromEmailAddress=self.sender,
                    Destination={"ToAddresses": [address]},
                    Content=content,
                )
            if reply.get("MessageId"):
                return "accepted"
        except (ConnectTimeoutError, EndpointConnectionError, NoCredentialsError):
            return "retrying"
        except ClientError as error:
            code = error.response.get("ResponseMetadata", {}).get("HTTPStatusCode", 0)
            if 400 <= code < 500:
                LOG.warning("SES rejected a budget email (HTTP %s)", code)
                return "retrying"
        except Exception:
            # Includes timeouts after a possible handoff.
            pass
        LOG.warning("Could not confirm the budget email handoff")
        return "unconfirmed"
