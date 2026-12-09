"""Bounded, operator-only correlation of producer-reported request steps."""

from .store import Conflict
from .trace_context import TraceContext

LIMIT = 100


def create_index(db):
    db.executescript("""
        CREATE TABLE IF NOT EXISTS trace_contexts (
            record_id TEXT PRIMARY KEY, project TEXT NOT NULL, evidence_kind TEXT NOT NULL,
            trace_id TEXT NOT NULL, span_id TEXT NOT NULL, parent_span_id TEXT,
            UNIQUE(project,evidence_kind,trace_id,span_id)
        );
        CREATE INDEX IF NOT EXISTS trace_context_lookup
            ON trace_contexts(project,evidence_kind,trace_id);
    """)


def check_unique(db, capture):
    context = capture.context
    if (
        context
        and db.execute(
            "SELECT 1 FROM trace_contexts WHERE project=? AND evidence_kind=? "
            "AND trace_id=? AND span_id=?",
            (capture.project, capture.evidence_kind, context.trace_id, context.span_id),
        ).fetchone()
    ):
        raise Conflict("This distributed step already names a different capture")


def add(db, identifier, capture):
    context = capture.context
    if context is not None:
        db.execute(
            "INSERT INTO trace_contexts VALUES(?,?,?,?,?,?)",
            (
                identifier,
                capture.project,
                capture.evidence_kind,
                context.trace_id,
                context.span_id,
                context.parent_span_id,
            ),
        )


def _checked_context(record, index):
    try:
        context = TraceContext.model_validate(record["body"]["context"])
        expected = (
            record["id"],
            record["project"],
            record["body"]["evidence_kind"],
            context.trace_id,
            context.span_id,
            context.parent_span_id,
        )
        if index is None or tuple(index) != expected:
            raise ValueError("Index mismatch")
        return context
    except (KeyError, TypeError, ValueError):
        raise Conflict("Trace relationship integrity check failed") from None


def _cycles(items):
    parents = {item["span_id"]: item["parent_span_id"] for item in items}
    found = set()
    for start in parents:
        path, current = [], start
        while current in parents and current not in path:
            path.append(current)
            current = parents[current]
        if current in path:
            found.update(path[path.index(current) :])
    return sorted(found)


def related(service, identifier):
    with service.store.connection() as db:
        db.execute("BEGIN IMMEDIATE")
        service._expire(db)
        anchor = service._record(service._row(db, identifier), db=db)
        result = dict(
            anchor_id=anchor["id"],
            project=anchor["project"],
            evidence_kind=anchor["body"]["evidence_kind"],
            context=None,
            items=[],
            total=0,
            limit=LIMIT,
            truncated=False,
            missing_parents=[],
            cycle_spans=[],
            errors=[],
        )
        if anchor["body"].get("context") is None:
            return result
        context = _checked_context(
            anchor,
            db.execute(
                "SELECT * FROM trace_contexts WHERE record_id=?", (anchor["id"],)
            ).fetchone(),
        )
        result["context"] = context.model_dump(mode="json")
        params = (anchor["project"], anchor["body"]["evidence_kind"], context.trace_id)
        result["total"] = db.execute(
            "SELECT COUNT(*) FROM trace_contexts WHERE project=? "
            "AND evidence_kind=? AND trace_id=?",
            params,
        ).fetchone()[0]
        rows = db.execute(
            "SELECT * FROM trace_contexts WHERE project=? AND evidence_kind=? AND trace_id=? "
            "ORDER BY (record_id=?) DESC,record_id LIMIT ?",
            (*params, anchor["id"], LIMIT),
        ).fetchall()
        result["truncated"] = result["total"] > LIMIT
        for index in rows:
            try:
                record = service._record(service._row(db, index["record_id"]), db=db)
                step = _checked_context(record, index)
                body = record["body"]
                result["items"].append(
                    dict(
                        id=record["id"],
                        trace_id=record["trace_id"],
                        span_id=step.span_id,
                        parent_span_id=step.parent_span_id,
                        workflow=body["workflow"],
                        operation=body.get("operation"),
                        source_kind=body["source_kind"],
                        source_ref=body["source_ref"],
                        model=body.get("model"),
                        code_revision=body.get("code_revision"),
                        outcome=body["outcome"],
                        duration_ms=body.get("duration_ms"),
                        status=record["status"],
                        created_at=record["created_at"],
                        expires_at=record["expires_at"],
                    )
                )
            except (KeyError, TypeError, ValueError, Conflict):
                result["errors"].append(
                    {"id": index["record_id"], "error": "Trace relationship integrity check failed"}
                )
        spans = {item["span_id"] for item in result["items"]}
        result["missing_parents"] = sorted(
            {
                item["parent_span_id"]
                for item in result["items"]
                if item["parent_span_id"] is not None and item["parent_span_id"] not in spans
            }
        )
        result["cycle_spans"] = _cycles(result["items"])
        return result
