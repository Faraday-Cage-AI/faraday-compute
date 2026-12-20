"""Persistent workspace directory. Only the installation holds the membership registry."""

import hashlib
import re
import secrets
import time
from typing import Literal

from fastapi import HTTPException
from pydantic import Field, field_validator

from .learning_models import Contract
from .store import Conflict, Store, now

HOME = "home"
LIMIT = 16
LIFETIME = 7 * 86400
Role = Literal["admin", "operator", "viewer"]


class NewWorkspace(Contract):
    name: str = Field(min_length=1, max_length=48)

    @field_validator("name")
    @classmethod
    def visible_name(cls, value):
        if not value.isprintable() or not value[0].isalnum():
            raise ValueError("Start with a letter or number and use printable characters")
        return " ".join(value.split())


class AccessChange(Contract):
    role: Role


class Invitation(AccessChange):
    email: str = Field(min_length=3, max_length=254)

    @field_validator("email")
    @classmethod
    def company_email(cls, value):
        if (
            not re.fullmatch(r"[a-zA-Z0-9_+.-]{1,64}@[a-zA-Z0-9-]+(?:\.[a-zA-Z0-9-]+)+", value)
            or ".." in value
        ):
            raise ValueError("Use a single, exact company email address")
        return value.lower()


def deny():
    raise HTTPException(403, "You do not have access to this workspace action.")


def workspace_realm(settings):
    return hashlib.sha256(
        "\0".join([settings.access_team, settings.access_audience, settings.studio_origin]).encode()
    ).hexdigest()


class WorkspaceDirectory:
    def __init__(self, settings):
        self.store = Store(settings.data_dir)
        self.settings = settings
        self.configured = tuple(dict.fromkeys(e.lower() for e in settings.access_emails))
        # Never carry invitations or privileges into another identity provider.
        self.realm = workspace_realm(settings)
        with self.store.connection() as db:
            db.executescript("""
                CREATE TABLE IF NOT EXISTS workspaces (
                    id TEXT PRIMARY KEY, name TEXT NOT NULL, normalized TEXT NOT NULL UNIQUE
                );
                CREATE TABLE IF NOT EXISTS billing_contacts (
                    realm TEXT NOT NULL, space TEXT NOT NULL, member TEXT,
                    revision INTEGER NOT NULL, PRIMARY KEY (realm,space)
                );
                CREATE TABLE IF NOT EXISTS budget_emails (
                    realm TEXT NOT NULL, space TEXT NOT NULL, member TEXT NOT NULL,
                    enabled INTEGER NOT NULL, revision INTEGER NOT NULL,
                    period TEXT, notified TEXT NOT NULL DEFAULT '{}',
                    attempt TEXT, attempted_at TEXT, status TEXT,
                    retry_at INTEGER NOT NULL DEFAULT 0,
                    PRIMARY KEY (realm, space, member)
                );
                CREATE TABLE IF NOT EXISTS billing_accounts (
                    space TEXT PRIMARY KEY, realm TEXT NOT NULL, reference TEXT UNIQUE NOT NULL,
                    started INTEGER NOT NULL, customer TEXT UNIQUE
                );
                CREATE TABLE IF NOT EXISTS billing_event_receipts (
                    event_digest TEXT PRIMARY KEY, reference TEXT NOT NULL
                );
                CREATE INDEX IF NOT EXISTS billing_receipts_by_reference
                    ON billing_event_receipts(reference);
                CREATE TABLE IF NOT EXISTS workspace_members (
                    realm TEXT NOT NULL, space TEXT NOT NULL, email TEXT NOT NULL,
                    id TEXT NOT NULL UNIQUE, role TEXT NOT NULL, status TEXT NOT NULL,
                    expires INTEGER, configured INTEGER NOT NULL,
                    PRIMARY KEY (realm, space, email)
                );
                CREATE TABLE IF NOT EXISTS workspace_events (
                    seq INTEGER PRIMARY KEY, at TEXT, space TEXT, actor TEXT,
                    action TEXT, subject TEXT, role TEXT
                );
            """)
            db.execute(
                "INSERT OR IGNORE INTO workspaces VALUES (?,?,?)",
                (HOME, settings.tenant, settings.tenant.casefold()),
            )
            for email in self.configured:
                db.execute(
                    "INSERT OR IGNORE INTO workspace_members "
                    "VALUES (?,?,?,?, 'admin','active',NULL,1)",
                    (self.realm, HOME, email, secrets.token_hex(16)),
                )

            # A change to the configured home admins can remove access without
            # going through change(). Never revive a contact on a later restart.
            contact = db.execute(
                "SELECT m.id,m.email FROM billing_contacts c "
                "LEFT JOIN workspace_members m ON m.id=c.member AND m.realm=c.realm "
                "AND m.space=c.space WHERE c.realm=? AND c.space=? AND c.member IS NOT NULL",
                (self.realm, HOME),
            ).fetchone()
            if contact and (not contact["id"] or self._role(db, HOME, contact["email"]) != "admin"):
                db.execute(
                    "UPDATE billing_contacts SET member=NULL,revision=revision+1 "
                    "WHERE realm=? AND space=?",
                    (self.realm, HOME),
                )
                self._audit(db, HOME, "configuration", "billing_contact_cleared")

            # An administrator removed from the installation must opt in again
            # even if their address is later restored to the allowlist.
            for member, email in db.execute(
                "SELECT b.member,m.email FROM budget_emails b LEFT JOIN workspace_members m "
                "ON m.id=b.member AND m.realm=b.realm AND m.space=b.space "
                "WHERE b.realm=? AND b.space=? AND b.enabled=1",
                (self.realm, HOME),
            ).fetchall():
                if not email or self._role(db, HOME, email) != "admin":
                    self._disable_budget_emails(db, HOME, member, "configuration")

    def _disable_budget_emails(self, db, space, member, actor):
        if db.execute(
            "UPDATE budget_emails SET enabled=0,revision=revision+1,attempt=NULL "
            "WHERE realm=? AND space=? AND member=? AND enabled=1",
            (self.realm, space, member),
        ).rowcount:
            self._audit(db, space, actor, "budget_emails_disabled")

    @staticmethod
    def _audit(db, space, actor, action, email=None, role=None):
        db.execute(
            "INSERT INTO workspace_events(at,space,actor,action,subject,role) VALUES (?,?,?,?,?,?)",
            (now(), space, actor or "operator-token", action, email, role),
        )

    def _status(self, row):
        if not row or (row["configured"] and row["email"] not in self.configured):
            return "removed"
        if row["status"] == "pending" and row["expires"] <= time.time():
            return "expired"
        return row["status"]

    def _member(self, db, space, email):
        return db.execute(
            "SELECT * FROM workspace_members WHERE realm=? AND space=? AND email=?",
            (self.realm, space, email),
        ).fetchone()

    def _role(self, db, space, email):
        if email is None:  # Only the installation bearer credential has no email.
            return "admin"
        if space == HOME and self.configured and email == self.configured[0]:
            return "admin"
        row = self._member(db, space, email)
        return row["role"] if self._status(row) == "active" else None

    def role(self, space, email):
        with self.store.connection() as db:
            return self._role(db, space, email)

    def name(self, space):
        with self.store.connection() as db:
            return db.execute("SELECT name FROM workspaces WHERE id=?", (space,)).fetchone()[0]

    def ids(self):
        with self.store.connection() as db:
            return [r[0] for r in db.execute("SELECT id FROM workspaces WHERE id!=?", (HOME,))]

    def listing(self, actor):
        with self.store.connection() as db:
            db.execute("BEGIN")
            spaces = []
            for row in db.execute("SELECT id,name FROM workspaces ORDER BY rowid"):
                space = row["id"]
                role = self._role(db, space, actor)
                member = self._member(db, space, actor)
                pending = not role and self._status(member) == "pending"
                if role or pending:
                    spaces.append(
                        {
                            **dict(row),
                            "role": role or member["role"],
                            "invitation": member["id"] if pending else None,
                            "expires": member["expires"] if pending else None,
                        }
                    )
            return {
                "workspaces": spaces,
                "can_create": self._role(db, HOME, actor) == "admin",
                "company_sign_in": bool(self.configured),
                "email": actor,
            }

    def create(self, actor, name):
        with self.store.connection() as db:
            db.execute("BEGIN IMMEDIATE")
            if self._role(db, HOME, actor) != "admin":
                deny()
            if db.execute(
                "SELECT 1 FROM workspaces WHERE normalized=?", (name.casefold(),)
            ).fetchone():
                raise Conflict("There is already a workspace with that name")
            if db.execute("SELECT count(*) FROM workspaces").fetchone()[0] >= LIMIT:
                raise Conflict("This installation has reached its workspace limit")
            space = "ws-" + secrets.token_hex(8)
            db.execute("INSERT INTO workspaces VALUES (?,?,?)", (space, name, name.casefold()))
            if actor is not None:
                db.execute(
                    "INSERT INTO workspace_members VALUES (?,?,?,?,'admin','active',NULL,0)",
                    (self.realm, space, actor, secrets.token_hex(16)),
                )
            self._audit(db, space, actor, "created")
        return {"id": space, "name": name}

    def _admin(self, db, space, actor):
        if self._role(db, space, actor) != "admin":
            deny()
        if not db.execute("SELECT 1 FROM workspaces WHERE id=?", (space,)).fetchone():
            raise KeyError(space)

    def _protected(self, space, email):
        return space == HOME and self.configured and email == self.configured[0]

    def members(self, space, actor):
        with self.store.connection() as db:
            db.execute("BEGIN")
            self._admin(db, space, actor)
            members = []
            for row in db.execute(
                "SELECT * FROM workspace_members WHERE realm=? AND space=? ORDER BY rowid",
                (self.realm, space),
            ):
                protected = self._protected(space, row["email"])
                status = "active" if protected else self._status(row)
                if status != "removed":
                    members.append(
                        {
                            "id": row["id"],
                            "email": row["email"],
                            "status": status,
                            "role": "admin" if protected else row["role"],
                            "expires": row["expires"] if status != "active" else None,
                            "protected": bool(protected),
                        }
                    )
            return members

    def invite(self, space, actor, spec):
        with self.store.connection() as db:
            db.execute("BEGIN IMMEDIATE")
            self._admin(db, space, actor)
            if not self.configured:
                raise Conflict("Set up company sign-in before inviting people")
            email = spec.email
            old = self._member(db, space, email)
            if self._protected(space, email) or self._status(old) in {"pending", "active"}:
                raise Conflict("This person is already a member or has a pending invite")
            invitation = secrets.token_hex(16)
            db.execute(
                "INSERT OR REPLACE INTO workspace_members VALUES (?,?,?,?,?,'pending',?,?)",
                (
                    self.realm,
                    space,
                    email,
                    invitation,
                    spec.role,
                    int(time.time()) + LIFETIME,
                    int(space == HOME and email in self.configured),
                ),
            )
            self._audit(db, space, actor, "invited", email, spec.role)
            return {"id": invitation}

    def accept(self, space, actor, identifier):
        with self.store.connection() as db:
            db.execute("BEGIN IMMEDIATE")
            row = self._member(db, space, actor)
            if self._status(row) != "pending" or row["id"] != identifier:
                deny()
            db.execute(
                "UPDATE workspace_members SET status='active',expires=NULL WHERE id=?",
                (identifier,),
            )
            self._audit(db, space, actor, "joined", actor, row["role"])
            return {"id": space}

    def billing_contact(self, space, actor, change=None):
        """Point at an active admin without copying addresses into payment records."""
        if not actor:
            deny()
        with self.store.connection() as db:
            db.execute("BEGIN IMMEDIATE" if change else "BEGIN")
            self._admin(db, space, actor)
            key = (self.realm, space)
            admins = {
                row["id"]: row["email"]
                for row in db.execute(
                    "SELECT * FROM workspace_members WHERE realm=? AND space=? ORDER BY email",
                    key,
                )
                if self._protected(space, row["email"])
                or (self._status(row) == "active" and row["role"] == "admin")
            }
            saved = db.execute(
                "SELECT member,revision FROM billing_contacts WHERE realm=? AND space=?", key
            ).fetchone()
            member, revision = saved if saved else (None, 0)
            if change:
                if change.expected_revision != revision:
                    raise Conflict("Billing contact changed. Refresh and try again.")
                member = change.member
                if member is not None and member not in admins:
                    raise Conflict("Select an active workspace admin.")
                revision += 1
                db.execute(
                    "INSERT OR REPLACE INTO billing_contacts VALUES(?,?,?,?)",
                    (*key, member, revision),
                )
                self._audit(db, space, actor, "billing_contact", admins.get(member))
            return {
                "admins": admins,
                "member": member if member in admins else None,
                "revision": revision,
            }

    def change(self, space, actor, identifier, role):
        with self.store.connection() as db:
            db.execute("BEGIN IMMEDIATE")
            self._admin(db, space, actor)
            row = db.execute(
                "SELECT * FROM workspace_members WHERE realm=? AND space=? AND id=?",
                (self.realm, space, identifier),
            ).fetchone()
            if self._status(row) == "removed":
                raise KeyError(identifier)
            email = row["email"]
            if self._protected(space, email) or email == actor:
                raise Conflict("You cannot change your own access or the recovery administrator")
            if role and self._status(row) != "active":
                raise Conflict("Cancel the invitation and invite again with the new role")
            if self._role(db, space, email) == "admin" and role != "admin" and actor is None:
                others = db.execute(
                    "SELECT email FROM workspace_members WHERE realm=? AND space=? AND id!=?",
                    (self.realm, space, identifier),
                )
                if not any(self._role(db, space, other[0]) == "admin" for other in others):
                    raise Conflict("Add another active administrator first")
            if role:
                db.execute("UPDATE workspace_members SET role=? WHERE id=?", (role, identifier))
            else:
                db.execute(
                    "UPDATE workspace_members SET status='removed',expires=NULL WHERE id=?",
                    (identifier,),
                )
            if role != "admin":
                self._disable_budget_emails(db, space, identifier, actor)
                db.execute(
                    "UPDATE billing_contacts SET member=NULL,revision=revision+1 "
                    "WHERE realm=? AND space=? AND member=?",
                    (self.realm, space, identifier),
                )
            self._audit(db, space, actor, "role_changed" if role else "removed", email, role)
            return {"id": identifier}
