"""Attribute a single managed endpoint's time to observed tokens, without billing it."""

from decimal import Decimal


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
    startup = run["progress"].get("endpoint_startup_ms")
    if startup:
        result["startup_estimated_usd"] = format(rate * startup / 3_600_000, ".8f")
    usage = evaluation.get("tokens") or {}
    prompt, completion = usage.get("prompt"), usage.get("completion")
    if (
        evaluation.get("usage_incomplete")
        or evaluation.get("errors") != 0
        or not all(type(x) is int and x > 0 for x in (prompt, completion))
    ):
        return result or None
    elapsed = evaluation.get("evaluation_elapsed_ms")
    if elapsed and elapsed > 0:
        result["evaluation"] = _window(rate, Decimal(str(elapsed)) / 1000, prompt, completion)
    # Only a completed cleanup gives us the end of the serving window. Use the
    # complete endpoint index, never the truncated recent-requests feed.
    if not serving.get("seconds"):
        return result or None
    row = db.execute(
        """SELECT COUNT(*) AS requests,
               COUNT(*) FILTER (WHERE status='completed'
                   AND json_type(body, '$.usage.prompt_tokens')='integer'
                   AND json_type(body, '$.usage.completion_tokens')='integer'
                   AND json_extract(body, '$.usage.prompt_tokens') > 0
                   AND json_extract(body, '$.usage.completion_tokens') > 0) AS measured,
               TOTAL(json_extract(body, '$.usage.prompt_tokens')) AS prompt,
               TOTAL(json_extract(body, '$.usage.completion_tokens')) AS completion
           FROM inference_requests WHERE endpoint=?""",
        (model,),
    ).fetchone()
    if row["measured"] == row["requests"]:
        # Count every prompt once, including batched requests. Summing receipt
        # durations would count the same GPU seconds several times.
        result["session"] = _window(
            rate,
            Decimal(str(serving["seconds"])),
            prompt + int(row["prompt"]),
            completion + int(row["completion"]),
        )
        result["session"]["served_requests"] = row["requests"]
    return result or None
