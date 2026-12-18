"""Deterministic, operator-defined checks over consented replies. Never a training label."""

import json
import math
from collections import Counter
from typing import Annotated, Literal
from uuid import UUID

from pydantic import Field, StrictBool, model_validator

from .connectors import strict_json
from .evaluator import score_answer
from .learning_models import Contract, Digest, Name
from .numeric_checks import NumericCheck, numeric_issue, operands
from .order_practice import order_decision
from .portable_runtime import content_digest
from .store import Conflict, now
from .trace_redaction import KEY, redact

Identifier = Annotated[str, Field(pattern=r"^[a-zA-Z][a-zA-Z0-9_-]{0,39}$")]
Kind = Literal["text", "integer", "count", "number", "boolean", "object", "array"]
Issue = Literal[
    "invalid_json",
    "not_object",
    "missing_field",
    "wrong_type",
    "unexpected_label",
    "wrong_order_decision",
    "wrong_decision",
    "wrong_difference",
    "wrong_extraction",
]


class AnswerCheckRule(Contract):
    mode: Literal["off", "json", "labels", "order_release", "numeric"]
    # Preserve existing rules on the wire and in approval digests.
    numeric: NumericCheck | None = Field(default=None, exclude_if=lambda v: v is None)
    fields: dict[Identifier, Kind] = Field(default_factory=dict, max_length=16)
    labels: list[Identifier] = Field(default_factory=list, max_length=20)

    @model_validator(mode="after")
    def valid(self):
        if (self.mode == "numeric") != (self.numeric is not None):
            raise ValueError("Provide a numeric rule only for numeric checks")
        if self.mode != "json" and self.fields:
            raise ValueError("Only JSON checks use required fields")
        if self.mode == "labels":
            if len(self.labels) < 2 or len(set(self.labels)) != len(self.labels):
                raise ValueError("Use 2 to 20 distinct labels")
        elif self.labels:
            raise ValueError("Only label checks use labels")
        if any(KEY.search(k) or redact(k)[1] for k in (*self.fields, *self.labels)):
            raise ValueError("Use public field names and category labels only")
        return self


class AnswerCheckSettings(Contract):
    revision: int = Field(ge=0)
    rule: AnswerCheckRule


class AnswerCheckChange(Contract):
    endpoint_digest: Digest
    revision: int = Field(ge=0, strict=True)
    rule: AnswerCheckRule


class AnswerCheckSave(AnswerCheckChange):
    approved: StrictBool
    approval_digest: Digest


class AnswerCheckCounts(Contract):
    requests: int = 0
    checked: int = 0
    flagged: int = 0
    caught: int = 0
    missed: int = 0
    false_alarms: int = 0
    correct_passes: int = 0


class AnswerCheckReason(Contract):
    issue: Issue
    field: Identifier | None
    count: int = Field(gt=0)


class AnswerCheckFlag(Contract):
    request_id: UUID
    trace_id: UUID
    issue: Issue
    field: Identifier | None
    grade: Literal["correct", "incorrect", "ungraded"]
    reviewable: bool


class AnswerCheckResults(Contract):
    current: AnswerCheckCounts
    previous: AnswerCheckCounts
    reasons: list[AnswerCheckReason]
    flags: list[AnswerCheckFlag] = Field(max_length=256)


class AnswerCheckReport(Contract):
    endpoint: Name
    endpoint_digest: Digest
    scope: Literal["available", "capture_off", "output_denied", "evaluation_denied"]
    settings: AnswerCheckSettings
    results: AnswerCheckResults


class AnswerCheckPreview(Contract):
    report: AnswerCheckReport
    approval_digest: Digest
    model_requests: Literal[0] = 0


def scope(cfg):
    policy = cfg.get("trace")
    if not policy:
        return "capture_off"
    consent = policy.get("consent") or {}
    if "output" not in consent.get("fields", []):
        return "output_denied"
    if "evaluation" not in consent["policy"]["allowed_uses"]:
        return "evaluation_denied"
    return "available"


def settings(db, profile):
    endpoint = profile["config"]["name"]
    row = db.execute(
        "SELECT body FROM inference_answer_checks WHERE endpoint=?", (endpoint,)
    ).fetchone()
    if not row:
        return AnswerCheckSettings(revision=0, rule=AnswerCheckRule(mode="off"))
    try:
        value = strict_json(row["body"])
        digest = value.pop("digest")
        if (
            content_digest(value) != digest
            or value["endpoint_digest"] != profile["digest"]
            or value["endpoint"] != endpoint
        ):
            raise Conflict("Check the saved answer check")
        return AnswerCheckSettings.model_validate(value["settings"])
    except (TypeError, KeyError, AttributeError, ValueError, RecursionError) as exc:
        raise Conflict("Check the saved answer check") from exc


def verify(tenant, profile, current, change):
    if change.endpoint_digest != profile["digest"] or current.revision != change.revision:
        raise Conflict("Answer checks changed. Refresh before previewing again.")
    if change.rule.mode != "off" and scope(profile["config"]) != "available":
        raise Conflict("This endpoint needs output capture and evaluation permission.")
    if (
        change.rule.mode in ("order_release", "numeric")
        and "input" not in profile["config"]["trace"]["consent"]["fields"]
    ):
        raise Conflict("Decision checks require input capture for evaluation.")
    return content_digest(
        {
            "action": "set_answer_checks",
            "tenant": tenant,
            "endpoint": profile["config"]["name"],
            "endpoint_digest": profile["digest"],
            "previous": current.model_dump(mode="json"),
            "rule": change.rule.model_dump(mode="json"),
        }
    )


def save(service, name, change, actor):
    with service.store.connection() as db:
        db.execute("BEGIN IMMEDIATE")
        row = db.execute("SELECT * FROM inference_endpoints WHERE name=?", (name,)).fetchone()
        if row is None:
            raise KeyError(name)
        profile = service._describe(db, row)
        if profile["config"]["name"] != name:
            raise Conflict("Endpoint identity changed")
        current = settings(db, profile)
        digest = verify(service.traces.settings.tenant, profile, current, change)
        if not change.approved or change.approval_digest != digest:
            raise Conflict("Approve the exact answer check preview")
        updated = AnswerCheckSettings(revision=current.revision + 1, rule=change.rule)
        record = {
            "endpoint": name,
            "endpoint_digest": profile["digest"],
            "actor": actor,
            "at": now(),
            "settings": updated.model_dump(mode="json"),
            "approval_digest": digest,
        }
        record["digest"] = content_digest(record)
        db.execute(
            "INSERT INTO inference_answer_checks(endpoint,body) VALUES(?,?) "
            "ON CONFLICT(endpoint) DO UPDATE SET body=excluded.body",
            (name, json.dumps(record)),
        )
        return updated


def matches(value, kind):
    if kind == "count":
        return type(value) is int and value >= 0
    if kind == "number":
        return type(value) in (int, float)
    if kind == "text":
        return isinstance(value, str) and bool(value.strip())
    return type(value) is {"integer": int, "boolean": bool, "object": dict, "array": list}[kind]


def finite(value):
    if isinstance(value, dict):
        return all(finite(v) for v in value.values())
    if isinstance(value, list):
        return all(finite(v) for v in value)
    return not isinstance(value, float) or math.isfinite(value)


def check(rule, answer, *, decision=None, values=None):
    """Report one primary problem per reply, independent of configuration key order."""
    if rule.mode == "off":
        return None
    if rule.mode == "numeric":
        if values is None:
            raise ValueError("Verified inputs are required")
        problem = numeric_issue(rule.numeric, values, answer)
        return (problem, None) if problem else None
    if rule.mode == "order_release":
        if decision is None:
            raise ValueError("A verified order is required")
        if answer.strip() not in ("ship", "hold"):
            return "unexpected_label", None
        return None if answer.strip() == decision else ("wrong_order_decision", None)
    if rule.mode == "labels":
        return None if answer.strip() in rule.labels else ("unexpected_label", None)
    try:
        value = strict_json(answer)
        if not finite(value):
            return "invalid_json", None
    except (TypeError, ValueError, RecursionError, OverflowError):
        return "invalid_json", None
    if not isinstance(value, dict):
        return "not_object", None
    for key, kind in sorted(rule.fields.items()):
        if key not in value:
            return "missing_field", key
        if not matches(value[key], kind):
            return "wrong_type", key
    return None


class Tally:
    """Keep identifiers for the current page only. Neither window keeps reply text."""

    def __init__(self, rule, n, previous=0):
        self.rule = rule
        self.current = AnswerCheckCounts(requests=n)
        self.previous = AnswerCheckCounts(requests=previous)
        self.reasons = Counter()
        self.flags = []

    def observe(
        self, request_id, trace_id, answer, score, reviewable, *, previous=False, prompt=None
    ):
        if self.rule.mode == "off":
            return
        decision = None
        values = None
        if self.rule.mode == "numeric":
            values = operands(self.rule.numeric, prompt)
            if values is None:
                return
        if self.rule.mode == "order_release":
            decision = order_decision(prompt) if isinstance(prompt, str) else None
            if decision is None:
                return  # An unrecognized or unavailable worksheet is outside coverage.
        bucket = self.previous if previous else self.current
        issue = check(self.rule, answer, decision=decision, values=values)
        bucket.checked += 1
        if issue:
            bucket.flagged += 1
            bucket.caught += int(score is False)
            bucket.false_alarms += int(score is True)
            if not previous:
                self.reasons[issue] += 1
                self.flags.append(
                    AnswerCheckFlag(
                        request_id=request_id,
                        trace_id=trace_id,
                        issue=issue[0],
                        field=issue[1],
                        reviewable=reviewable,
                        grade={True: "correct", False: "incorrect", None: "ungraded"}[score],
                    )
                )
        else:
            bucket.missed += int(score is False)
            bucket.correct_passes += int(score is True)

    def report(self):
        return AnswerCheckResults(
            current=self.current,
            previous=self.previous,
            reasons=[
                AnswerCheckReason(issue=issue, field=key, count=count)
                for (issue, key), count in self.reasons.most_common()
            ],
            flags=self.flags,
        )


class AnswerCheckExample(Contract):
    synthetic: Literal[True] = True
    model_requests: Literal[0] = 0
    rule: AnswerCheckRule
    results: AnswerCheckCounts
    reasons: list[AnswerCheckReason]


def example():
    """Run the real checker on fixed examples, with no endpoint or trace storage."""
    rule = AnswerCheckRule(mode="json", fields={"units": "count", "decision": "text"})
    rows = [
        '{"decision":"ship","units":3}',
        '{"decision":"hold","units":3}',
        '{"decision":"ship","units":-3}',
        '{"decision":"ship","units":"3"}',
        '{"decision":"ship"}',
        "ship 3",
    ]
    tally = Tally(rule, len(rows))
    for i, row in enumerate(rows):
        tally.observe(
            UUID(int=i), UUID(int=i), row, score_answer(row, rows[0], "json_match"), False
        )
    # Example identifiers do not designate operator resources.
    return AnswerCheckExample(rule=rule, results=tally.current, reasons=tally.report().reasons)
