"""Compare versioned development graders using retained, host-captured answers only."""

import json
from collections import Counter
from typing import Literal

from pydantic import StrictBool, model_validator

from .comparison_traces import capture_policy
from .environment_runtime import canonical, parse_action
from .learning_models import Contract, Digest
from .source_data import encode, sha
from .store import Conflict, now
from .traces import TraceService

Grader = Literal["text-v1", "label-v1", "json-v1"]


class SaveRegrade(Contract):
    grader: Grader
    approval_digest: Digest
    approved: StrictBool

    @model_validator(mode="after")
    def approved_preview(self):
        if not self.approved:
            raise ValueError("Review and approve the score changes first.")
        return self


def grade(answer, expected, grader):
    """Closed set of versioned, deterministic rules. Never accept executable grader code."""
    if grader == "label-v1":
        return " ".join(answer.split()).casefold() == " ".join(expected.split()).casefold()
    if grader == "text-v1":
        return answer.strip() == expected.strip()
    if grader == "json-v1":
        try:
            return canonical(parse_action(answer)) == canonical(parse_action(expected))
        except (ValueError, RecursionError, OverflowError):
            return False
    raise ValueError("Unknown grader")


def _change_reason(answer, reference, grader, after):
    if not after:
        return "literal_text"
    if grader == "json-v1":
        return "json_structure"
    if answer.strip().casefold() == reference.strip().casefold():
        return "case"
    if answer.split() == reference.split():
        return "whitespace"
    return "case_and_whitespace"


def _capture_status(contract):
    if contract["mode"] == "off":
        return "capture_off"
    if contract["mode"] == "metadata":
        return "metadata_only"
    if contract["mode"] == "content" and "output" in contract["fields"]:
        return "output_requested"
    return "output_excluded"


def regrade_capture(plan):
    """Describe the reviewed settings, without promising any answer will survive retention."""
    spec = plan["spec"]
    if (
        spec["split"] != "dev"
        or spec["protocol"] not in {"direct_answer", "json_actions"}
        or spec.get("prompt_search")
        or spec.get("evaluation_policy_id")
    ):
        return {}
    return {name: _capture_status(contract) for name, contract in plan["capture_contracts"].items()}


def _answer(db, report, manifest, case, entry):
    """Don't recapture, call a provider, accept client output or read unrelated trace content."""
    plan, name = report["plan"], case["model"]
    contract = plan["capture_contracts"][name]
    link = entry.get("captured_trace")
    if (
        _capture_status(contract) != "output_requested"
        or entry["status"] != "completed"
        or entry.get("finish_reason") in {"length", "content_filter", "error"}
        or not link
        or link["status"] != "pending"
    ):
        return None
    row = db.execute(
        "SELECT * FROM traces WHERE id=? AND trace_id=? AND status='pending' "
        "AND expires_at>? AND redactions=0",
        (link["id"], entry["id"], now()),
    ).fetchone()
    if not row:
        return None
    record = TraceService._record(row, db=db)
    body = record["body"]
    consent = body.get("consent") or {}
    provenance = record.get("comparison") or {}
    if (
        provenance.get("run_id") != report["id"]
        or provenance.get("environment_id") != manifest["id"]
        or provenance.get("split") != "dev"
        or body.get("request_id") != entry["id"]
        or body.get("trace_id") != entry["id"]
        or body.get("outcome") != "completed"
        or body.get("source_kind") != "inference"
        or body.get("model") != plan["model_contracts"][name]["model_revision"]
        or body.get("release") != name
        or body.get("evidence_kind") != manifest["evidence_kind"]
        or body.get("project") != contract["project"]
        or body.get("workflow") != contract["workflow"]
        or consent.get("policy")
        != capture_policy(manifest, evaluation_only=contract.get("evaluation_only", False))
        or "evaluation" not in manifest["policy"]["allowed_uses"]
        or "output" not in consent.get("fields", [])
    ):
        return None
    answer = (body.get("content") or {}).get("output")
    if plan["spec"]["protocol"] == "json_actions":
        try:
            action = parse_action(answer)
        except (ValueError, RecursionError, OverflowError):
            return None
        answer = action["final"] if isinstance(action, dict) and set(action) == {"final"} else None
    return (answer, record["digest"]) if isinstance(answer, str) and answer.strip() else None


def verified_development_replies(service, db, run_id):
    """Resolve retained finals inside this transaction. Never serialize the records directly."""
    report = service.report(run_id, db)
    plan, spec = report["plan"], report["plan"]["spec"]
    if (
        report["id"] != run_id
        or report["status"] != "completed"
        or (report.get("execution") or {}).get("state", "completed") != "completed"
        or spec["split"] != "dev"
        or spec["protocol"] not in {"direct_answer", "json_actions"}
        or spec.get("prompt_search")
        or spec.get("evaluation_policy_id")
        or not plan.get("approval_digest")
        or service.approval_digest(plan) != plan["approval_digest"]
    ):
        raise Conflict("Choose a completed development run with fixed prompts and text replies.")
    manifest = service.artifacts.load("environments", plan["environment_id"])
    service.eligibility.require(manifest, db)
    tasks = {t["id"]: t for t in service.artifacts.tasks(manifest["id"], "dev")}
    trials = {
        (b["model"], b["id"], t): b["repetition"]
        for b in plan["batches"]
        if b["phase"] == "measured"
        for t in b["task_ids"]
    }
    replies = {}
    for entry in report["request_evidence"]:
        if entry["phase"] == "measured" and entry["status"] == "completed":
            key = (entry["endpoint"], entry["batch_id"], entry["task_id"], entry["step"])
            if key in replies:
                raise Conflict("Duplicate response evidence.")
            replies[key] = entry
    verified, skipped = [], Counter()
    unavailable = Counter()
    capture = regrade_capture(plan)
    for case in report["cases"]:
        if case.get("phase") != "measured":
            continue
        model, task = case["model"], tasks[case["task_id"]]
        key = model, case["batch_id"], task["id"]
        if trials.pop(key, None) != case["repetition"]:
            raise Conflict("Unexpected comparison case.")
        if case["status"] == "model_request_failed_or_blocked":
            skipped["delivery_failed"] += 1
            continue
        if case["status"] not in {"passed", "incorrect"}:
            skipped["no_final_answer"] += 1
            continue
        entry = replies.get((*key, len(task["calls"]) + 1))
        if (
            not entry
            or entry["repetition"] != case["repetition"]
            or case["requests"] != entry["step"]
            or case["passed"] is not (case["status"] == "passed")
            or (
                plan["execution_contract"]["engine"] == "harbor" and not case.get("harbor_verified")
            )
        ):
            raise Conflict("Cannot verify the original score.")
        retained = _answer(db, report, manifest, case, entry)
        if not retained:
            skipped["unavailable"] += 1
            # Disclose the approved capture setting only. Keep redaction, withdrawal,
            # expiry and missing evidence indistinguishable.
            reason = capture[model]
            unavailable["not_available" if reason == "output_requested" else reason] += 1
            continue
        answer, digest = retained
        reference = task["expected"]
        original = "json-v1" if task["metric"] == "json_match" else "text-v1"
        if grade(answer, reference, original) != case["passed"]:
            raise Conflict("Retained evidence disagrees with the saved grade.")
        verified.append((task, case, entry, answer, digest))
    skipped["missing"] += len(trials)
    return report, manifest, verified, +skipped, unavailable


def _scores(service, db, run_id, grader):
    report, manifest, verified, skipped, unavailable = verified_development_replies(
        service, db, run_id
    )
    plan, rows, sources = report["plan"], [], []
    spec = plan["spec"]
    for task, case, entry, answer, digest in verified:
        model, reference = case["model"], task["expected"]
        if grader == "json-v1" and not grade(reference, reference, grader):
            raise Conflict("JSON grading requires valid JSON reference answers.")
        sources.append([entry["id"], digest])
        after = grade(answer, reference, grader)
        rows.append(
            {
                "model": model,
                "request_id": entry["id"],
                "task_id": task["id"],
                "repetition": case["repetition"],
                "before": case["passed"],
                "after": after,
                "reason": _change_reason(answer, reference, grader, after)
                if after != case["passed"]
                else None,
            }
        )

    def totals(selected):
        return {
            "graded": len(selected),
            "before": sum(r["before"] for r in selected),
            "after": sum(r["after"] for r in selected),
        }

    # Coverage may differ after a timeout or withdrawal. Compare only the
    # intersection by task AND trial, even when model totals happen to match.
    groups = {name: {} for name in spec["models"]}
    for row in rows:
        key = row["task_id"], row["repetition"]
        group = groups[row["model"]]
        if key in group:
            raise Conflict("Duplicate task and trial for this model.")
        group[key] = row
    common = set.intersection(*(set(group) for group in groups.values()))
    models = [{"model": name, **totals(group.values())} for name, group in groups.items()]
    result = {
        "run_id": run_id,
        "grader": grader,
        "original_metric": manifest["metric"],
        "rows": models,
        "graded": len(rows),
        "excluded": dict(+skipped),
        "changes": [r for r in rows if r["before"] != r["after"]],
        "model_requests_made": 0,
    }
    if len(groups) > 1:
        result["matched_rows"] = [
            {"model": name, **totals([group[k] for k in common])} for name, group in groups.items()
        ]
    result["approval_digest"] = sha(encode([plan["approval_digest"], result, sources, rows]))
    # This explanation is derived from the approved plan. Preserve existing
    # approval digests so a read-only upgrade cannot invalidate a reviewed score.
    if unavailable:
        result["unavailable_by_reason"] = dict(unavailable)
    return result, sources


def regrade(service, run_id, grader, *, save=None):
    """Save only scores, identities and digests. Recheck consent at the write boundary."""
    with service.store.connection() as db:
        db.execute("BEGIN IMMEDIATE" if save else "BEGIN")
        result, sources = _scores(service, db, run_id, grader)
        digest = result["approval_digest"]
        if save:
            if not sources or save.approval_digest != digest or save.grader != grader:
                raise Conflict("Answers or permissions changed. Review a fresh preview.")
            db.execute(
                "INSERT INTO environment_regrades VALUES (?,?,?,?,?) ON CONFLICT DO NOTHING",
                (run_id, digest, now(), json.dumps(result), json.dumps(sources)),
            )
        available = {tuple(source) for source in sources}
        history = []
        for row in db.execute(
            "SELECT * FROM environment_regrades WHERE run_id=? ORDER BY rowid DESC", (run_id,)
        ):
            if all(tuple(item) in available for item in json.loads(row["sources"])):
                history.append({**json.loads(row["body"]), "saved_at": row["created_at"]})
        return {**result, "history": history}
