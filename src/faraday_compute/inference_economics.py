"""Estimate a managed endpoint's cost per request and per token, without billing it."""

from datetime import datetime, timedelta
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


def _evaluation_tokens(evaluation):
    usage = evaluation.get("tokens") or {}
    tokens = usage.get("prompt"), usage.get("completion")
    if (
        not evaluation.get("usage_incomplete")
        and evaluation.get("errors") == 0
        and all(type(x) is int and x > 0 for x in tokens)
    ):
        return tokens
    return None


def _evaluation(run, rate, evaluation, serving):
    result = {}
    startup_ms = _duration(run["progress"].get("endpoint_startup_ms", serving.get("startup_ms")))
    startup = rate * startup_ms / 3_600_000 if startup_ms is not None else None
    if startup is not None:
        result["startup_estimated_usd"] = format(startup, ".8f")
    elapsed = _duration(evaluation.get("evaluation_elapsed_ms"))
    if elapsed:
        if graded := _graded(evaluation, rate * elapsed / 3_600_000, startup):
            result["graded"] = graded
        if tokens := _evaluation_tokens(evaluation):
            result["evaluation"] = _window(rate, elapsed / 1000, *tokens)
    return result


def _open_seconds(receipts, end, seconds):
    """Union of settled intervals, never the sum of overlapping batch latencies."""
    if not receipts or not seconds or not end:
        return None
    try:
        stop = datetime.fromisoformat(end)
        start = stop - timedelta(microseconds=int(seconds * 1_000_000))
        spans = []
        for row in receipts:
            if row["status"] not in {"completed", "failed"}:
                return None
            begin = datetime.fromisoformat(row["started_at"])
            finish = datetime.fromisoformat(row["finished_at"])
            if begin.tzinfo is None or not start <= begin < finish <= stop:
                return None
            spans.append((begin, finish))
    except (ValueError, TypeError, OverflowError):
        return None
    elapsed = timedelta()
    through = start
    for begin, finish in sorted(spans):
        if finish > through:
            elapsed += finish - max(through, begin)
            through = finish
    return Decimal(elapsed // timedelta(microseconds=1)) / 1_000_000


def _tokens(rows):
    prompt = completion = 0
    for row in rows:
        usage = row["usage"]
        if not isinstance(usage, dict):
            return None
        p, c = usage.get("prompt_tokens"), usage.get("completion_tokens")
        if not all(type(n) is int and 0 < n <= 10**12 for n in (p, c)):
            return None
        prompt += p
        completion += c
    return (prompt, completion)


def _recorded(run):
    for charge in run.get("compute", []):
        if charge["stage"] == "serving" and charge["recorded_charge_usd"] is not None:
            return Decimal(charge["recorded_charge_usd"])
    return None


def _traffic(rows, run, rate, seconds, recorded):
    # Include all serving overhead in the numerator. Only replies delivered on
    # the normal endpoint (including live canary lanes) count as output.
    customer = [r for r in rows if r["lane"] != "shadow"]
    if not customer:
        return None
    completed = [r for r in customer if r["status"] == "completed"]
    result = {
        "requests": len(customer),
        "completed": len(completed),
        "shadow_requests": len(rows) - len(customer),
    }
    if seconds:
        result["session_seconds"] = float(seconds)
    amount = recorded
    if amount is not None:
        result["basis"] = "recorded"
    elif rate and seconds:
        amount = rate * seconds / 3600
        result["basis"] = "estimated"
    else:
        result["basis"] = "unpriced"
    if amount is not None:
        result["session_usd"] = format(amount, ".8f")
        if completed:
            result["usd_per_1000_completed"] = format(amount * 1000 / len(completed), ".8f")
    # A partial denominator understates usage and overstates the price.
    tokens = _tokens(completed)
    if tokens and completed:
        result["prompt_tokens"], result["completion_tokens"] = tokens
        if amount is not None:
            result["usd_per_million"] = format(amount * 1_000_000 / sum(tokens), ".4f")
    opened = _open_seconds(customer, run.get("updated_at"), seconds)
    if opened:
        result["request_seconds"] = float(opened)
        if rate:
            active = rate * opened / 3600
            result["request_estimated_usd"] = format(active, ".8f")
            if tokens and completed:
                result["request_estimated_usd_per_million"] = format(
                    active * 1_000_000 / sum(tokens), ".4f"
                )
    return result


def inference_economics(db, run, *, cleanup_complete=False, evaluation_only=False):
    """Separate evaluation, the full lease and delivery to callers. Never write a charge."""
    serving = run.get("compute_estimates", {}).get("serving", {})
    evaluation = run["progress"].get("evaluation") or {}
    model = "managed-" + run["id"]
    if evaluation.get("model") != model:
        return None
    rate = Decimal(serving["hourly_usd"]) if serving.get("hourly_usd") else None
    result = _evaluation(run, rate, evaluation, serving) if rate else {}
    # Saved comparisons only need the evaluation. Avoid reading up to 10,000
    # unrelated inference receipts for every checkpoint in the table.
    if evaluation_only:
        return result or None
    seconds = _duration(serving.get("seconds"))
    recorded = _recorded(run)
    # A completed cleanup supplies the end of the window. Reconciled charges
    # can also price older sessions without a saved duration or price table.
    published = (run["progress"].get("endpoint") or {}).get("model") == model
    # Older cluster records may prove cleanup without a saved creation time.
    # A published endpoint alone does not establish that traffic has stopped.
    if not seconds and recorded is None and not (published and cleanup_complete):
        return result or None
    if not published and not rate:
        return result or None
    # The endpoint limit is 10,000. Read all its receipts in one snapshot,
    # projecting just the accounting fields, independent of the recent feed.
    rows = db.execute(
        """WITH requests AS MATERIALIZED (
              SELECT status, body::jsonb AS receipt FROM inference_requests WHERE endpoint=?
           )
           SELECT status, receipt->'usage' AS usage, receipt->>'started_at' AS started_at,
                  receipt->>'finished_at' AS finished_at, receipt->>'rollout_lane' AS lane
           FROM requests""",
        (model,),
    ).fetchall()
    if any(row["status"] == "pending" for row in rows):
        return result or None

    if published and (traffic := _traffic(rows, run, rate, seconds, recorded)):
        result["traffic"] = traffic
    if not rate or not seconds:
        return result or None

    # Preserve the legacy whole-session windows used by checkpoint comparisons.
    completed = sum(row["status"] == "completed" for row in rows)
    if rows:
        result["delivery"] = {
            "requests": len(rows),
            "completed": completed,
            "estimated_usd_per_1000_completed": (
                format(rate * seconds * 1000 / (3600 * completed), ".8f") if completed else None
            ),
        }
    valid = _evaluation_tokens(evaluation)
    if valid and completed == len(rows) and (tokens := _tokens(rows)):
        result["session"] = _window(rate, seconds, valid[0] + tokens[0], valid[1] + tokens[1])
        result["session"]["served_requests"] = len(rows)
    return result or None
