"""Read-only request limits for training and serving, with unchanged compute."""

from decimal import Decimal


def request_fit(workflow, blocks, *, host_cap=None):
    """Largest lower serving count that fits every reported limit, including zero."""
    count = workflow["serving_requests"]
    limits = workflow["limits_usd"]
    requests = Decimal(limits["requests"])
    total = Decimal(limits["combined"])
    return _fit(count, requests, total, blocks, host_cap)


def serving_fit(count, inference, compute, blocks, *, host_cap=None):
    """A serving lease must leave room for at least one inference request."""
    fit = _fit(count, inference, compute + inference, blocks, host_cap)
    return fit if fit and fit["serving_requests"] > 0 else None


def _fit(count, requests, total, blocks, host_cap):
    if not count or requests <= 0 or requests > total:
        return None
    # Each request reserves a whole number of microdollars. Never approximate
    # the rate or use a rounded amount to decide whether another one fits.
    unit, remainder = divmod(requests * 1_000_000, count)
    if remainder:
        return None
    fixed = total - requests
    remaining = requests
    for block in blocks:
        reason = block["reason"]
        if reason not in {"requests", "workspace", "project"}:
            return None
        # Monthly scopes include the GPU hold and the incremental storage
        # reserve for this scope. Only the request portion can change.
        required = Decimal(block["required_usd"])
        if required < requests or (reason == "requests" and required != requests):
            return None
        available = Decimal(block["available_usd"])
        remaining = min(remaining, available - (required - requests))
    if host_cap is not None:
        remaining = min(remaining, host_cap - fixed)
    if remaining < 0 or remaining >= requests:
        return None
    fits = int(remaining * 1_000_000 // unit)
    cost = unit * fits / 1_000_000
    return {
        "serving_requests": fits,
        "inference_hold_usd": format(cost, ".6f"),
        "total_hold_usd": format(fixed + cost, ".6f"),
    }
