"""Managed GPU reservations and read-only time limits for compact training previews."""

from decimal import ROUND_CEILING, Decimal

from pydantic import TypeAdapter

from .inference_budget import USD

_usd = TypeAdapter(USD)

MIN_STAGE_SECONDS = 60


def training_caps(rates, instances, ceiling):
    """Validate explicit operator ceilings for single-instance training runs.

    Prices alone only order placements. A cheaper hold needs a separate ceiling
    covering *both* stages, with no ability to fall back to a different instance.
    """
    if not rates or "pinned_training_hourly_usd" not in rates:
        return {}
    caps = rates["pinned_training_hourly_usd"]
    if not isinstance(caps, dict) or not caps or not caps.keys() <= set(instances):
        raise ValueError("Expected training ceilings for approved GPU instances")
    result = {}
    for name in instances:
        if name not in caps:
            continue
        values = [caps[name], rates["training"][name], rates["serving"][name]]
        if not all(isinstance(v, str) for v in values):
            raise ValueError("Expected quoted hourly rates")
        cap, train, serve = map(_usd.validate_python, values)
        if not (0 < train <= cap <= ceiling and 0 < serve <= cap):
            raise ValueError("GPU training ceiling must cover both stages within the pool limit")
        result[name] = cap
    return result


def lowest_training_cap(caps, ceiling):
    """Tie-break using the configured placement order. Prefer automatic on a tie."""
    name = min(caps, key=caps.get, default=None)
    return name if name and caps[name] < ceiling else None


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


def training_pricing(request, *, execution, rate, selected):
    """Full compute windows in dispatch order. Holds, credits and bills stay separate.

    Per Datta, Roma FC-19 and FC-63, Dec 22, 2026, show both training and evaluation
    costs before approval. Each stage may land on a different approved GPU.
    """
    from .managed_sagemaker_contracts import placement_order

    def price(value):
        if not isinstance(value, str):
            raise ValueError("Expected a quoted USD rate")
        return _usd.validate_python(value)

    prices = rate.get("gpu_rates")
    instances = rate.get("instance_types", [])
    if execution == "aws-sagemaker":
        if prices is None:
            return None  # The admission ceiling alone is not a device price.
        if (
            not isinstance(instances, list)
            or not instances
            or any(not isinstance(name, str) or not name for name in instances)
            or len(set(instances)) != len(instances)
            or (selected is not None and selected not in instances)
        ):
            raise ValueError("Expected approved GPU instances")
    elif execution == "kubernetes":
        if instances or prices is not None or selected:
            raise ValueError("Unexpected cluster GPU price table")
    else:
        return None
    cleanup = rate["cleanup_seconds"]
    ceiling = price(rate["hourly_usd"])
    overhead = price(rate["run_overhead_usd"])
    if (
        type(cleanup) is not int
        or cleanup < 0
        or (execution == "kubernetes" and cleanup)
        or ceiling <= 0
        or overhead < 0
    ):
        raise ValueError("Invalid compute rates or cleanup time")
    train = request.training_timeout_seconds
    serve = 0 if request.recipe.method == "reward" else request.serving_seconds

    def stage_options(stage, limit):
        table = prices[stage] if prices is not None else None
        if prices is not None and (
            not isinstance(table, dict)
            or set(table) != set(instances)
            or any(not 0 < price(value) <= ceiling for value in table.values())
        ):
            raise ValueError("GPU price outside the approved pool")
        order = placement_order(instances, selected=selected, l4_only=False, prices=table)
        result = []
        for instance in order or [None]:
            hourly = table[instance] if instance else rate["hourly_usd"]
            amount = stage_amounts(
                train, serve, rate=Decimal(hourly), overhead=overhead, cleanup=cleanup
            )[stage]
            if amount > limit:
                raise ValueError("Stage estimate exceeds its allowance")
            result.append(
                {
                    **({"instance_type": instance} if instance else {}),
                    "hourly_usd": hourly,
                    "full_stage_usd": format(amount, ".6f"),
                }
            )
        return result

    training = stage_options("training", request.max_training_usd)
    serving = stage_options("serving", request.max_serving_usd) if serve else []

    def total(index):
        amount = Decimal(training[index]["full_stage_usd"])
        if serving:
            amount += Decimal(serving[index]["full_stage_usd"])
        return format(amount, ".6f")

    return {
        "training_seconds": train,
        "serving_seconds": serve,
        "cleanup_seconds": cleanup,
        "overhead_usd": rate["run_overhead_usd"],
        "training": training,
        "serving": serving,
        "lowest_compute_usd": total(0),
        "highest_compute_usd": total(-1),
    }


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
