"""Check grants for applications already using the name, without issuing access."""

from typing import Literal
from uuid import UUID

from pydantic import Field, model_validator

from .inference_credentials import InferenceCredentialError
from .learning_models import Contract, Name
from .store import Conflict, now


def permits(grants, binding):
    grant = grants.get(binding["endpoint"])
    return bool(
        grant
        and grant["digest"] == binding["endpoint_digest"]
        and grant["budget_digest"] == binding["budget_digest"]
    )


def discoverable(alias, project, grants):
    """Never advertise a name that can send the caller to an unapproved target."""
    if alias["project"] != project or not permits(grants, alias):
        return False
    stage = alias.get("rollout")
    return not stage or stage["percent"] in (0, 100) or permits(grants, stage["candidate"])


class Issue(Contract):
    id: UUID
    name: Name | None
    missing: Literal["candidate", "baseline", "both", "unverified"]


class Access(Contract):
    checked: int = Field(ge=0, le=500, strict=True)
    issues: list[Issue] = Field(max_length=500)

    @model_validator(mode="after")
    def counts(self):
        if len(self.issues) > self.checked or len({i.id for i in self.issues}) != len(self.issues):
            raise ValueError("Inconsistent application access counts")
        return self

    def summary(self, percent):
        # At 100% only the candidate receives traffic. Missing baseline grants
        # still matter to the operator for recovery, but must never veto rollback.
        return {
            "checked": self.checked,
            "blocked": sum(i.missing != "baseline" or percent < 100 for i in self.issues),
            "rollback_risk": sum(i.missing != "candidate" for i in self.issues),
        }


MESSAGE = "Check application access before moving traffic. Review the affected grants in Studio."


class AccessBlocked(Conflict):
    def __init__(self):
        super().__init__(MESSAGE)


def check(db, credentials, alias, stage):
    # A grant is scoped to endpoints, not aliases. Limit the check to callers
    # with a receipt on this exact name and pair. Direct calls and other names
    # must never block a release. Request IDs are recorded even while pending.
    baseline, candidate = stage["baseline"], stage["candidate"]
    rows = db.execute(
        """
        SELECT c.*, (SELECT count(*) FROM inference_credential_requests u
                     WHERE u.credential_id=c.id) AS used
        FROM inference_credentials c
        WHERE c.revoked_at IS NULL AND c.expires_at>? AND EXISTS (
            SELECT 1 FROM inference_credential_requests u
            JOIN inference_requests r ON r.id=u.request_id
            WHERE u.credential_id=c.id AND r.endpoint IN (?,?)
              AND r.body::jsonb->>'model'=? AND r.body::jsonb->>'alias_revision' IS NOT NULL
        ) ORDER BY c.rowid
        """,
        (now(), baseline["endpoint"], candidate["endpoint"], alias["name"]),
    ).fetchall()
    issues = []
    checked = 0
    for row in rows:
        try:
            spec, _ = credentials._policy(row)
        except InferenceCredentialError:
            checked += 1
            issues.append(Issue(id=row["id"], name=None, missing="unverified"))
            continue
        # Request exhaustion is permanent. A spending hold can be reconciled,
        # so a temporarily low balance does not remove a caller from review.
        if row["used"] >= spec.max_requests:
            continue
        checked += 1
        grants = {
            m.endpoint: m.model_dump() for m in spec.models if spec.project == alias["project"]
        }
        old, new = permits(grants, baseline), permits(grants, candidate)
        if not (old and new):
            missing = "candidate" if old else "baseline" if new else "both"
            issues.append(Issue(id=row["id"], name=spec.name, missing=missing))
    return Access(checked=checked, issues=issues)
