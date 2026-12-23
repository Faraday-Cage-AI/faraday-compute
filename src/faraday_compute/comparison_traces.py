"""Server-recorded comparison provenance, separate from producer-supplied trace fields."""

import json
from typing import Literal
from uuid import UUID

from pydantic import TypeAdapter

from .db import DatabaseError
from .learning_models import Contract, Digest
from .portable_runtime import content_digest
from .store import Conflict, now

BOUNDARY = (
    "Comparison captures are evaluation evidence, not new training examples. "
    "Use separately reviewed production or training examples."
)


class ComparisonSource(Contract):
    run_id: UUID
    environment_id: Digest
    split: Literal["dev", "test"]


class PromptSource(Contract):
    run_id: UUID
    prompt_set: Digest
    split: Literal["dev"] = "dev"


SOURCE = TypeAdapter(ComparisonSource | PromptSource)


def _exists(db, table):
    return (
        db.execute(
            "SELECT 1 FROM information_schema.tables "
            "WHERE table_schema=current_schema() AND table_name=?",
            (table,),
        ).fetchone()
        is not None
    )


def register(db, report):
    """Commit source bindings in the same transaction as the pre-dispatch journal."""
    identifiers = report.get("request_ids", [])
    if not identifiers:
        return
    try:
        source = ComparisonSource(
            run_id=report["id"],
            environment_id=report["plan"]["environment_id"],
            split=report["plan"]["spec"]["split"],
        ).model_dump(mode="json")
        identifiers = [str(UUID(value)) for value in identifiers]
        if len(identifiers) > 256 or len(set(identifiers)) != len(identifiers):
            raise ValueError()
    except (KeyError, ValueError, TypeError, AttributeError):
        raise Conflict("Comparison trace provenance cannot be established") from None
    register_requests(db, source, identifiers)


def register_requests(db, source, identifiers):
    for identifier in identifiers:
        digest = content_digest({"request_id": identifier, **source})
        previous = db.execute(
            "SELECT body,digest FROM comparison_trace_sources WHERE request_id=?", (identifier,)
        ).fetchone()
        if previous:
            try:
                original = SOURCE.validate_json(previous["body"]).model_dump(mode="json")
                valid = content_digest({"request_id": identifier, **original}) == previous["digest"]
            except ValueError:
                valid = False
            if (
                "prompt_set" in source
                or not valid
                or (original["run_id"] == source["run_id"] and original != source)
            ):
                raise Conflict("Comparison trace provenance changed; inspect the saved report")
            # Another report can record a rejected attempt to reuse the same ID.
            # Preserve the first comparison claim; never relabel the original capture.
        else:
            db.execute(
                "INSERT INTO comparison_trace_sources VALUES(?,?,?)",
                (identifier, json.dumps(source), digest),
            )


def backfill(db):
    """Index a legacy journal that predates comparison provenance. Run once, on import."""
    if _exists(db, "environment_benchmarks"):
        for row in db.execute("SELECT body FROM environment_benchmarks"):
            try:
                report = json.loads(row["body"])
                register(db, report)
            except (ValueError, TypeError, AttributeError, RecursionError):
                raise Conflict(
                    "Repair the comparison journal before enabling trace reuse"
                ) from None


def verified_source(identifier, body, digest):
    """Validate an indexed source and its binding to this request."""
    source = SOURCE.validate_json(body).model_dump(mode="json")
    if content_digest({"request_id": identifier, **source}) != digest:
        raise ValueError("Invalid comparison source")
    return source


def inspect(db, body):
    """Look up known request identities; clients cannot submit or erase this provenance."""
    sources = []
    try:
        identifiers = sorted(
            {
                str(UUID(value))
                for value in (body.get("request_id"), body.get("trace_id"))
                if value is not None
            }
        )
        for identifier in identifiers:
            row = db.execute(
                "SELECT body,digest FROM comparison_trace_sources WHERE request_id=?",
                (identifier,),
            ).fetchone()
            if row is None:
                # Read legacy journals too, including reports created by an older
                # CLI after startup. Missing index rows must not permit training.
                if (
                    _exists(db, "prompt_comparisons")
                    and db.execute(
                        "SELECT 1 FROM prompt_comparisons "
                        "WHERE (body::jsonb -> 'requests') @> ?::jsonb LIMIT 1",
                        (json.dumps([identifier]),),
                    ).fetchone()
                ):
                    raise ValueError()
                if _exists(db, "environment_benchmarks"):
                    for legacy in db.execute(
                        "SELECT body FROM environment_benchmarks "
                        "WHERE strpos(body,?)>0 ORDER BY rowid",
                        (identifier,),
                    ):
                        report = json.loads(legacy["body"])
                        if identifier in report["request_ids"]:
                            sources.append(
                                ComparisonSource(
                                    run_id=report["id"],
                                    environment_id=report["plan"]["environment_id"],
                                    split=report["plan"]["spec"]["split"],
                                ).model_dump(mode="json")
                            )
                            break
                continue
            sources.append(verified_source(identifier, row["body"], row["digest"]))
        if not sources:
            return None
        if any(source != sources[0] for source in sources):
            raise ValueError()
        return {**sources[0], "state": "evaluation", "training_allowed": False, "reason": BOUNDARY}
    except (DatabaseError, ValueError, TypeError, KeyError, AttributeError, RecursionError):
        return {
            "state": "unavailable",
            "training_allowed": False,
            "reason": "Comparison provenance cannot be verified. Ask the operator to inspect it.",
        }


def captured_trace(db, request_id):
    """Return a link to host-captured evidence, never prompts, answers or a delivery claim."""
    rows = db.execute(
        "SELECT t.id,t.status,t.expires_at FROM traces t JOIN trace_events e "
        "ON e.trace_id=t.id AND e.action='captured' AND e.actor='host-inference' "
        "WHERE t.trace_id=? LIMIT 2",
        (request_id,),
    ).fetchall()
    if len(rows) != 1:
        return None
    row = rows[0]
    status = (
        "expired" if row["expires_at"] <= now() and row["status"] != "revoked" else row["status"]
    )
    return {"id": row["id"], "status": status, "training_allowed": False}


def capture_policy(manifest, *, evaluation_only):
    """Keep every source restriction. A review endpoint can drop training permission."""
    policy = manifest["policy"]
    if evaluation_only:
        if not manifest.get("dataset_id") or "evaluation" not in policy["allowed_uses"]:
            raise Conflict("Review replies on a dataset approved for evaluation.")
        return {**policy, "allowed_uses": ["evaluation"]}
    return policy


def capture_contract(endpoint, manifest, *, blind_review=False):
    policy = endpoint["config"].get("trace")
    if not policy:
        return {"mode": "off", "fields": [], "training_allowed": False}, True
    consent = policy.get("consent")
    # Opt in only for dataset blind reviews. Bind the narrower policy in the
    # approval so evidence verification can require that exact policy later.
    evaluation_only = bool(
        blind_review and consent and consent["policy"]["allowed_uses"] == ["evaluation"]
    )
    compatible = (
        policy["project"] == manifest["policy"]["project"]
        and policy["evidence_kind"] == manifest["evidence_kind"]
        and (
            not consent
            or consent["policy"] == capture_policy(manifest, evaluation_only=evaluation_only)
        )
    )
    return {
        "mode": "content" if consent else "metadata",
        "project": policy["project"],
        "workflow": policy["workflow"],
        "fields": consent["fields"] if consent else [],
        "retention_days": consent["retention_days"] if consent else 7,
        "training_allowed": False,
        **({"evaluation_only": True} if evaluation_only else {}),
    }, compatible
