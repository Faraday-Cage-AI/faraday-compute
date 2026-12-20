"""Estimate a managed endpoint's cost per request and per token, without billing it."""

from decimal import Decimal
from math import isfinite


def _duration(value):
    if type(value) in (int, float) and isfinite(value) and value >= 0:
        return Decimal(str(value))
    return None


def _graded(evaluation, amount, startup):
    """Use timed cases, including failed work, even if token receipts are missing."""
    total, passed, errors = (evaluation.get(k) for k in ("total", "passed", "errors"))
    if (
        any(type(n) is not int or n < 0 for n in (total, passed, errors))
        or total == 0
        or passed + errors > total
    ):
        return None

    def per_thousand(cost):
        return format(cost * 1000 / passed, ".8f") if passed else None

    return {
        "total": total,
        "passed": passed,
        "errors": errors,
        "estimated_usd": format(amount, ".8f"),
        "usd_per_1000_passed": per_thousand(amount),
        "usd_per_1000_passed_with_startup": (
            per_thousand(amount + startup) if startup is not None else None
        ),
    }


def _window(rate, seconds, prompt, completion):
    amount = rate * seconds / 3600
    return {
        "prompt_tokens": prompt,
        "completion_tokens": completion,
        "estimated_usd": format(amount, ".8f"),
        "effective_usd_per_million": format(amount * 1_000_000 / (prompt + completion), ".4f"),
    }


def inference_economics(db, run):
    """Separate the test window from the whole lease. Both include the same test tokens."""
    serving = run.get("compute_estimates", {}).get("serving", {})
    evaluation = run["progress"].get("evaluation") or {}
    model = "managed-" + run["id"]
    if not serving.get("hourly_usd") or evaluation.get("model") != model:
        return None
    rate = Decimal(serving["hourly_usd"])
    result = {}
    startup_ms = _duration(run["progress"].get("endpoint_startup_ms"))
    startup = rate * startup_ms / 3_600_000 if startup_ms is not None else None
    if startup is not None:
        result["startup_estimated_usd"] = format(startup, ".8f")
    usage = evaluation.get("tokens") or {}
    prompt, completion = usage.get("prompt"), usage.get("completion")
    valid_tokens = (
        not evaluation.get("usage_incomplete")
        and evaluation.get("errors") == 0
        and all(type(x) is int and x > 0 for x in (prompt, completion))
    )
    elapsed = _duration(evaluation.get("evaluation_elapsed_ms"))
    if elapsed:
        if graded := _graded(evaluation, rate * elapsed / 3_600_000, startup):
            result["graded"] = graded
        if valid_tokens:
            result["evaluation"] = _window(rate, elapsed / 1000, prompt, completion)
    # Only a completed cleanup gives us the end of the serving window. Use the
    # complete endpoint index, never the truncated recent-requests feed.
    if not serving.get("seconds"):
        return result or None
    row = db.execute(
        """SELECT COUNT(*) AS requests,
               COUNT(*) FILTER (WHERE status='completed') AS completed,
               COUNT(*) FILTER (WHERE status='pending') AS pending,
               COUNT(*) FILTER (WHERE status='completed'
                   AND CASE WHEN json_type(body, '$.usage.prompt_tokens')='integer'
                       AND json_type(body, '$.usage.completion_tokens')='integer'
                       THEN json_extract(body, '$.usage.prompt_tokens')::numeric > 0
                       AND json_extract(body, '$.usage.completion_tokens')::numeric > 0
                   END) AS measured,
               COALESCE(SUM(CASE WHEN json_type(body, '$.usage.prompt_tokens')
                   IN ('integer', 'real')
                   THEN json_extract(body, '$.usage.prompt_tokens')::numeric END), 0)::float8
                   AS prompt,
               COALESCE(SUM(CASE WHEN json_type(body, '$.usage.completion_tokens')
                   IN ('integer', 'real')
                   THEN json_extract(body, '$.usage.completion_tokens')::numeric END), 0)::float8
                   AS completion
           FROM inference_requests WHERE endpoint=?""",
        (model,),
    ).fetchone()
    seconds = Decimal(str(serving["seconds"]))
    if row["requests"] and not row["pending"]:
        # Only delivered responses divide the lease. Failed and unknown
        # requests still cost time. Quality needs a separate task grader.
        completed = row["completed"]
        result["delivery"] = {
            "requests": row["requests"],
            "completed": completed,
            "estimated_usd_per_1000_completed": (
                format(rate * seconds * 1000 / (3600 * completed), ".8f") if completed else None
            ),
        }
    if valid_tokens and row["measured"] == row["requests"]:
        # Count every prompt once, including batched requests. Summing receipt
        # durations would count the same GPU seconds several times.
        result["session"] = _window(
            rate,
            seconds,
            prompt + int(row["prompt"]),
            completion + int(row["completion"]),
        )
        result["session"]["served_requests"] = row["requests"]
    return result or None
