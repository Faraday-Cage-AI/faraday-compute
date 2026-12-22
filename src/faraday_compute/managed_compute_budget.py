"""Managed GPU reservations and read-only time limits for compact training previews."""

from decimal import ROUND_CEILING, Decimal

MIN_STAGE_SECONDS = 60


def stage_amounts(training, serving, *, rate, overhead, cleanup, serving_only=False):
    """Round each stage up separately. Delayed cleanup stays funded on both stages."""
    amounts = {
        "training": Decimal(training + cleanup) * rate / 3600 + overhead,
        "serving": Decimal(serving + cleanup) * rate / 3600,
    }
    if serving_only:
        amounts.pop("training")
        amounts["serving"] += overhead
    return {k: v.quantize(Decimal("0.000001"), rounding=ROUND_CEILING) for k, v in amounts.items()}


def session_pricing(*, seconds, cleanup, overhead, hourly, instances, prices, selected, l4_only):
    """Full-window estimates before credits, separate from the ceiling used for holds."""
    from .managed_sagemaker_contracts import placement_order

    if instances and not prices:
        # An AWS safety ceiling is not a quoted instance rate.
        return None
    order = placement_order(instances, selected=selected, l4_only=l4_only, prices=prices)
    options = []
    for name in order or [None]:  # One operator-priced pool on Kubernetes.
        rate = Decimal(prices[name]) if name else hourly
        amount = stage_amounts(
            0, seconds, rate=rate, overhead=overhead, cleanup=cleanup, serving_only=True
        )["serving"]
        options.append(
            {
                **({"instance_type": name} if name else {}),
                "hourly_usd": str(rate),
                "full_session_usd": format(amount, ".6f"),
            }
        )
    return {"overhead_usd": str(overhead), "options": options}


def serving_preview_limit(*, available, seconds, rate, overhead, cleanup):
    """Suggest a shorter saved-model preview within the current compute allowance.

    Use the same cleanup, one-time overhead and rounding as launch. Request funding,
    workspace caps and capacity are checked separately by the mandatory live quote.
    """
    return _shorter_window(
        available,
        MIN_STAGE_SECONDS,
        min(900, seconds),
        rate=rate,
        overhead=overhead,
        cleanup=cleanup,
    )


def _shorter_window(available, low, high, *, rate, overhead, cleanup):
    def fits(duration):
        amount = stage_amounts(
            0, duration, rate=rate, overhead=overhead, cleanup=cleanup, serving_only=True
        )
        return amount["serving"] <= available

    if low >= high or fits(high) or not fits(low):
        return None
    while low < high:
        mid = (low + high + 1) // 2
        if fits(mid):
            low = mid
        else:
            high = mid - 1
    return low


def evaluation_budget(seconds, blocks, *, minimum, rate, overhead, cleanup, host_cap=None):
    """Price one shorter check. All limits apply to the same evaluation hold."""
    if not MIN_STAGE_SECONDS <= minimum <= seconds or rate <= 0:
        return None

    def cost(duration):
        return stage_amounts(
            0, duration, rate=rate, overhead=overhead, cleanup=cleanup, serving_only=True
        )["serving"]

    requested = cost(seconds)
    limit = requested
    for block in blocks:
        if block["reason"] not in {"workspace", "project", "compute"}:
            return None  # A shorter deadline cannot clear a concurrency limit.
        if Decimal(block["required_usd"]) != requested:
            return None
        limit = min(limit, requested - Decimal(block["shortfall_usd"]))
    if host_cap is not None:
        limit = min(limit, host_cap)
    if limit >= requested:
        return None
    floor = cost(minimum)
    result = {
        "minimum_seconds": minimum,
        "minimum_hold_usd": format(floor, ".6f"),
        "minimum_shortfall_usd": format(max(Decimal(0), floor - limit), ".6f"),
    }
    if duration := _shorter_window(
        limit, minimum, seconds, rate=rate, overhead=overhead, cleanup=cleanup
    ):
        result.update(serving_seconds=duration, max_serving_usd=format(cost(duration), ".6f"))
    return result


def minimum_text_compute(*, rate, overhead, cleanup):
    """Lower bound for a new guided LoRA text run, including both cleanup windows."""
    amounts = stage_amounts(
        MIN_STAGE_SECONDS, MIN_STAGE_SECONDS, rate=rate, overhead=overhead, cleanup=cleanup
    )
    return sum(amounts.values())


def stage_budget(plan, blocks, *, rate, overhead, cleanup, training, serving, host_cap=None):
    """Find a shorter equal deadline for both stages, with no post-evaluation requests.

    Only for new compact text runs. The full form has independently declared spending
    caps, which cannot be inferred from deadlines. A result never authorizes a run.
    """
    high = min(training, serving, 900)
    if high < MIN_STAGE_SECONDS or plan.get("engine") != "text" or rate <= 0:
        return None

    def cost(a, b):
        return sum(stage_amounts(a, b, rate=rate, overhead=overhead, cleanup=cleanup).values())

    limits = plan["limits_usd"]
    compute = cost(training, serving)
    archive = Decimal(limits.get("archive", "0"))
    requests = Decimal(limits["requests"])
    if compute + archive + requests != Decimal(limits["combined"]):
        return None

    # All constraints apply to the same dollars. A project's storage rounding can
    # differ from the workspace's. Preserve the exact increment from each check.
    ceiling = compute
    for block in blocks:
        reason = block["reason"]
        if reason == "requests":
            continue
        if reason not in {"compute", "project", "workspace"}:
            return None
        before = compute if reason == "compute" else compute + requests
        if Decimal(block["required_usd"]) < before:
            return None
        ceiling = min(ceiling, before - Decimal(block["shortfall_usd"]))
    if host_cap is not None:
        ceiling = min(ceiling, host_cap - archive)
    if ceiling >= compute:
        return None

    low = MIN_STAGE_SECONDS
    minimum = minimum_text_compute(rate=rate, overhead=overhead, cleanup=cleanup)
    result = {
        "minimum_compute_usd": format(minimum, ".6f"),
        "minimum_shortfall_usd": format(max(minimum - ceiling, Decimal(0)), ".6f"),
    }
    if minimum > ceiling:
        return result

    # Costs are monotone but rounding creates plateaus. Check the last whole
    # second against admission arithmetic instead of dividing a rounded price.
    while low < high:
        mid = (low + high + 1) // 2
        if cost(mid, mid) <= ceiling:
            low = mid
        else:
            high = mid - 1
    adjusted = cost(low, low)
    return {
        **result,
        "stage_limit_seconds": low,
        "serving_requests": 0,
        "compute_hold_usd": format(adjusted, ".6f"),
        "total_hold_usd": format(adjusted + archive, ".6f"),
    }
