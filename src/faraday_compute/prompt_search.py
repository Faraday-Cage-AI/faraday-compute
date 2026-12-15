"""Bounded dev-only prompt search. No labels or examples are injected into requests."""

from collections import Counter

from .environment_metrics import measurements
from .environment_runtime import canonical, parse_action


def response_shape(training):
    # Select only a fixed format instruction. Never interpolate example text, even
    # when all training answers agree. Ambiguous formats use the generic template.
    examples = [t["expected"].strip() for t in training]
    if len(examples) >= 3 and all(s.isascii() and s.isalpha() for s in examples):
        if all(s.islower() for s in examples):
            return "one lowercase word"
        if all(s.isupper() for s in examples):
            return "one uppercase word"
    return None


def constant_ceiling(tasks):
    # Hindsight diagnostic for the selected dev slice. This is the best possible
    # score for any single constant reply, not a deployable predictor.
    def label(task):
        text = task["expected"].strip()
        return canonical(parse_action(text)) if task["metric"] == "json_match" else text

    return max(Counter(map(label, tasks)).values(), default=0)


def schedule(original, metric, training, dev):
    # Each prefix and the task order are included in the approval digest. The operator
    # applies this prefix to the one outgoing user message, never to the graded task.
    concise = "Return only the answer. Omit explanations and Markdown.\n\n"
    strict = (
        "Return one valid JSON value in the requested shape. Preserve names, order and types. "
        "Do not include Markdown, commentary, or extra keys.\n\n"
        if metric == "json_match"
        else "Check the requested format, spelling, and capitalization. "
        "Reply with the exact requested value only, without a label or explanation.\n\n"
    )
    if metric == "exact_match" and (shape := response_shape(training)):
        concise = f"Return only {shape}. Omit punctuation and explanations.\n\n"
        strict = (
            "Check each condition against the given facts, including equality and exceptions. "
            f"Apply the requested rule. Return exactly {shape} and nothing else.\n\n"
        )
    ceiling = constant_ceiling(dev)
    return [
        {
            **original,
            "id": index,
            "phase": "candidate" if index else "measured",
            "constant_ceiling": ceiling,
            "prompt_prefix": prefix,
            "variant": name,
        }
        for index, (name, prefix) in enumerate(
            (("original", ""), ("concise", concise), ("format", strict))
        )
    ]


def completed_round(report, batch):
    cases = [c for c in report["cases"] if c["batch_id"] == batch["id"]]
    if (
        len(cases) != len(batch["task_ids"])
        or {c["task_id"] for c in cases} != set(batch["task_ids"])
        or any(
            c["model"] != batch["model"]
            or c["phase"] != batch["phase"]
            or c["requests"] != 1
            or c["status"] not in ("passed", "incorrect", "invalid_action")
            or c["passed"] != (c["status"] == "passed")
            or (
                report["plan"]["execution_contract"]["engine"] == "harbor"
                and c.get("harbor_verified") is not True
            )
            for c in cases
        )
    ):
        return None
    return {c["task_id"] for c in cases if c["passed"]}


def baseline_metrics(report):
    # The usual comparison row describes the unmodified endpoint. The full ledger,
    # including every attempted alternative, remains on the parent report.
    def baseline(rows):
        return [r for r in rows if r.get("batch_id") == 0]

    view = {
        **report,
        "plan": {**report["plan"], "batches": report["plan"]["batches"][:1]},
        "cases": baseline(report["cases"]),
        "request_ids": [a["id"] for a in baseline(report["request_attempts"])],
        "request_evidence": baseline(report["request_evidence"]),
    }
    return {**measurements(view), "scope": "original_prompt"}


def results(report):
    plan = report["plan"]
    ceiling = plan["batches"][0].get("constant_ceiling")
    rounds, incumbent, best = [], None, set()
    for batch, row in zip(plan["batches"], report["batches"], strict=False):
        if row["id"] != batch["id"] or row["status"] != "completed":
            break
        passed = completed_round(report, batch)
        if passed is None:
            break
        above_constant = ceiling is None or len(passed) > ceiling
        improved = incumbent is None or (above_constant and passed > best)
        lost = len(best - passed)
        if improved:
            incumbent, best = batch, passed
        rounds.append(
            {
                "variant": batch["variant"],
                "passed": len(passed),
                "lost": lost,
                "accepted": improved and above_constant,
                "elapsed_ms": row["elapsed_ms"],
            }
        )
    perfect = len(best) == plan["unique_tasks_per_model"]
    finished = (
        report["status"] == "completed"
        and (not report.get("execution") or report["execution"]["state"] == "completed")
        and (perfect or len(rounds) == len(plan["batches"]))
        and len(rounds) == len(report["batches"])
    )
    recommended = finished and (ceiling is None or len(best) > ceiling)
    return {
        "constant_ceiling": ceiling,
        "rounds": rounds,
        "complete": finished,
        "reason": ("perfect" if perfect else "limit") if finished else None,
        "selected": incumbent["variant"] if recommended else None,
        "prefix": incumbent["prompt_prefix"] if recommended else None,
    }
