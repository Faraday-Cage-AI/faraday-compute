"""Choose the cheapest compatible measured route within each approved workload.

Input is an operator-pinned, versioned study. Never accept prices, availability,
correctness or model identities from the browser. No sub-batch extrapolation.
"""

import base64
import json
import math
import os
import zlib
from datetime import UTC, date, datetime
from decimal import Decimal

DAY_LIMIT = 7

# Optional restrictions apply only to inference comparisons. The operator's
# pinned baseline, pricing and connection checks always run first.
INFERENCE_LIMITS = {
    "min_accuracy_bps": (0, 10_000, "Minimum exact accuracy in basis points. 9500 means 95%."),
    "max_false_releases": (0, 1_000_000_000, "Maximum false releases in one measured window."),
    "max_p95_ms": (1, 86_400_000, "Maximum measured p95 latency in milliseconds."),
}


def validate_limits(limits):
    if not isinstance(limits, dict) or any(
        k not in INFERENCE_LIMITS
        or type(v) is not int
        or not INFERENCE_LIMITS[k][0] <= v <= INFERENCE_LIMITS[k][1]
        for k, v in limits.items()
    ):
        raise ValueError("Invalid inference requirements")


def misses_target(option, samples, limits):
    # Compare exact counts before multiplying by projected traffic. Repeating a
    # benchmark never increases the amount of independent accuracy evidence.
    if option["correct"] * 10_000 < samples * limits.get("min_accuracy_bps", 0):
        return "Below requested accuracy"
    if "max_false_releases" in limits and option["unsafe"] > limits["max_false_releases"]:
        return "Above requested false release limit"
    if "max_p95_ms" in limits and option["p95_ms"] > limits["max_p95_ms"]:
        return "Above requested p95 limit"
    return None


def number(value):
    if type(value) not in (int, float) or not math.isfinite(value) or value < 0:
        raise ValueError("Invalid measured value")
    return Decimal(str(value))


def charges(option, windows, idle):
    """Price one allocation. Keep fixed fees separate from charges per measured window."""
    rate = number(option["hourly_usd"])
    if not rate:
        raise ValueError("Missing hourly rate")
    # Always charge a cold allocation unless residency has been independently proven.
    measured = number(option["seconds"])
    if not measured:
        raise ValueError("Missing processing time")
    work = measured * windows
    overhead = number(option["overhead_s"])
    seconds = work + overhead + idle
    quantum = number(option["billing_increment_s"])
    if quantum <= 0 or not seconds:
        raise ValueError("Invalid workload window")
    billable = max(number(option["minimum_s"]), quantum * math.ceil(seconds / quantum))
    fixed = number(option["transfer_usd"]) + number(option["other_usd"])
    usage = number(option.get("per_window_usd", 0)) * windows
    return dict(
        billable_seconds=billable,
        work_usd=work * rate / 3600,
        overhead_usd=overhead * rate / 3600,
        idle_usd=idle * rate / 3600,
        billing_floor_usd=(billable - seconds) * rate / 3600,
        fixed_usd=fixed,
        usage_usd=usage,
        total_usd=billable * rate / 3600 + fixed + usage,
    )


def price(workload, option, windows, idle):
    train = workload["operation"] == "train"
    if train and (windows != 1 or "per_window_usd" in option):
        raise ValueError("Invalid workload window")
    if workload.get("require_window_cost") is True and "per_window_usd" not in option:
        raise ValueError("Missing recurring charges")
    total = charges(option, windows, idle)["total_usd"]
    if train:
        return total, total
    correct = number(option["correct"])
    if correct <= 0 or correct > number(workload["samples"]):
        raise ValueError("Invalid quality measurement")
    return total, total * 1000 / (correct * windows)


def measurement_issue(workload, option):
    """Check the actual sample window before adding repeats, startup or idle time."""
    train = workload["operation"] == "train"
    # Historical studies predate the explicit capacity field. Never mix a
    # commitment or spot quote into the live on-demand ranking.
    if any(
        row.get(k, "on_demand") != "on_demand"
        for row in (workload, option)
        for k in ("capacity_type", "rental_type")
    ):
        return "On-demand capacity required"
    fields = ("id", "sku", "region") if train else ("id", "sku", "region", "batching")
    if any(not isinstance(option[k], str) or not option[k].strip() for k in fields):
        return "Incomplete evidence"
    samples = workload["samples"]
    correct = option["best_correct" if train else "correct"]
    if (
        type(samples) is not int
        or samples <= 0
        or type(correct) is not int
        or not 0 <= correct <= samples
        or type(option["failures"]) is not int
    ):
        return "Invalid sample counts"
    if (not train or "max_unsafe" in workload) and (
        type(option["unsafe"]) is not int or not 0 <= option["unsafe"] <= samples - correct
    ):
        return "Invalid error counts"

    # Older, pre-reviewed studies bind the model and traffic via workload_id.
    # Never infer a missing dimension when the policy explicitly requires one.
    if "model" in workload and (
        not isinstance(workload["model"], str)
        or not workload["model"].strip()
        or option["model"] != workload["model"]
    ):
        return "Different model"
    if "concurrency" in workload and (
        type(workload["concurrency"]) is not int
        or type(option["concurrency"]) is not int
        or option["concurrency"] != workload["concurrency"]
        or option["concurrency"] <= 0
    ):
        return "Different concurrency"
    if "min_memory_gib" in workload and number(option["memory_gib"]) < number(
        workload["min_memory_gib"]
    ):
        return "Insufficient GPU memory"
    if number(option["seconds"]) < number(workload.get("min_window_s", 0)):
        return "Measurement too short"
    return None


def reason(workload, option, connected, today, idle, *, public_fixture=False):
    if option["provider"] not in connected:
        return "Connection unverified"
    age = (today - date.fromisoformat(option["measured_on"])).days
    if not 0 <= age <= DAY_LIMIT:
        return "Refresh benchmark"
    # Public synthetic weights and public fixtures are the only permitted VM inputs.
    # Neither the normal recommender nor a caller can opt into this from a request.
    public_vm = (
        public_fixture is True
        and workload["id"] == "qwen3-4b-lora-routed-v1"
        and workload["operation"] == "train"
        and option["provider"] == "shadeform"
        and option.get("public_synthetic_only") is True
    )
    if (
        option["workload_id"] != workload["id"]
        or option["region"] not in workload["regions"]
        or (option["isolated"] is not True and not public_vm)
        or option["qualified"] is not True
    ):
        return "Incompatible or unqualified"
    if issue := measurement_issue(workload, option):
        return issue
    if option["failures"] != 0:
        return "Observed failures"
    if workload["operation"] == "train":
        if number(option["seconds"]) + number(option["overhead_s"]) + idle > number(
            workload["deadline_s"]
        ):
            return "Over training deadline"
    elif number(option["correct"]) < number(workload["min_correct"]):
        return "Below accuracy floor"
    # Older training studies only declared a score floor and deadline.
    # Never silently omit release or latency limits when a study sets them.
    inference = workload["operation"] == "inference"
    if (inference or "max_unsafe" in workload) and number(option["unsafe"]) > number(
        workload["max_unsafe"]
    ):
        return "More false releases"
    if (inference or "max_p95_ms" in workload) and not 0 < number(option["p95_ms"]) <= number(
        workload["max_p95_ms"]
    ):
        return "Outside latency limit"
    return None


def select(
    workload,
    connected,
    *,
    windows=1,
    idle=0,
    today=None,
    public_fixture=False,
    inference_limits=None,
):
    if (
        type(windows) is not int
        or not 1 <= windows <= 1000
        or type(idle) is not int
        or not 0 <= idle <= 86400
    ):
        raise ValueError("Invalid usage")
    if workload["operation"] not in ("train", "inference"):
        raise ValueError("Unknown operation")
    if inference_limits is not None:
        validate_limits(inference_limits)
        if inference_limits and workload["operation"] != "inference":
            raise ValueError("Inference requirements cannot qualify training")
    today = today or datetime.now(UTC).date()
    accepted = []
    rejected = []
    for option in workload["options"]:
        if not isinstance(option, dict):
            rejected.append({"id": None, "reason": "Incomplete evidence"})
            continue
        try:
            rejected_for = reason(
                workload, option, connected, today, idle, public_fixture=public_fixture
            )
            if not rejected_for and inference_limits:
                rejected_for = misses_target(option, workload["samples"], inference_limits)
            if not rejected_for:
                total, metric = price(workload, option, windows, idle)
                accepted.append((metric, total, option["id"], option))
                continue
        except (KeyError, ValueError, TypeError, ArithmeticError):
            rejected_for = "Incomplete evidence"
        rejected.append({"id": option.get("id"), "reason": rejected_for})
    result = dict(
        workload=workload["id"],
        label=workload["label"],
        operation=workload["operation"],
        eligible=len(accepted),
        rejected=rejected,
        choice=None,
    )
    if inference_limits:
        result["inference_limits"] = dict(inference_limits)
        result["samples_per_window"] = workload["samples"]
    if not accepted:
        return result
    training = workload["operation"] == "train"
    # A cheap failed trial is only a diagnostic when no passing trial exists.
    # Execution independently rejects it, even when it is the sole measurement.
    ranked = accepted
    if training:
        passing = [row for row in accepted if row[3]["best_correct"] >= workload["min_correct"]]
        ranked = passing or accepted
    metric, total, _, selected = min(ranked, key=lambda x: x[:3])
    parts = charges(selected, windows, idle)
    choice = dict(
        profile=selected["id"],
        provider=selected["provider"],
        sku=selected["sku"],
        region=selected["region"],
        measured_on=selected["measured_on"],
        total_usd=round(float(total), 8),
        costs={k: round(float(v), 10) for k, v in parts.items() if k != "total_usd"},
        billing_basis="cold",
        idle_seconds=idle,
    )
    if training:
        choice.update(
            billable_seconds=choice["costs"]["billable_seconds"],
            best_correct=selected["best_correct"],
            samples=workload["samples"],
            passed_eval=selected["best_correct"] >= workload["min_correct"],
        )
    else:
        warm = (parts["work_usd"] + parts["usage_usd"]) / windows
        choice.update(
            windows=windows,
            samples=workload["samples"],
            correct=selected["correct"],
            p95_ms=selected["p95_ms"],
            unsafe=selected["unsafe"],
            batching=selected["batching"],
            warm_usd_per_1k_correct=round(float(warm * 1000 / selected["correct"]), 8),
            cold_usd_per_1k_correct=round(float(metric), 8),
        )
    result["choice"] = choice
    return result


def catalog():
    raw = os.environ.get("STUDY", "")
    if not raw:
        return []
    return json.loads(zlib.decompress(base64.b64decode(raw, validate=True)))


def study():
    # Measurements from a retired pool never become approval tickets.
    return [r for r in catalog() if r.get("operation") != "warm_comparison"]


def warm_comparison():
    from .live import comparison

    records = [row for row in catalog() if row.get("operation") == "warm_comparison"]
    if len(records) != 1:
        return None
    try:
        return comparison(records[0])
    except (KeyError, TypeError, ValueError, ArithmeticError):
        return None


def routes(providers, windows=1, idle=0, *, inference_limits=None):
    if inference_limits is not None:
        validate_limits(inference_limits)
    data = study()
    if inference_limits:
        data = [row for row in data if row["operation"] == "inference"]
    # Keys alone never qualify a GPU profile. Only a successful independent
    # cloud qualification may add a provider to the serving allowlist.
    connected = {p for p, status in providers.items() if status["status"] == "connected"}
    return [
        select(row, connected, windows=windows, idle=idle, inference_limits=inference_limits)
        if row["operation"] == "inference"
        else select(row, connected)
        for row in data
    ]


def reservation_plan(*, on_demand_usd_h, paid_hours, term_hours, upfront_usd, committed_usd_h):
    """Offline what-if for one eligible GPU slot. No provider access or routing side effects.

    Supply observed billable hours for this particular workspace, region and SKU over
    the quoted term. Unused time is still charged under a commitment.
    """
    rate = number(on_demand_usd_h)
    used, hours = number(paid_hours), number(term_hours)
    cost = number(upfront_usd) + number(committed_usd_h) * hours
    if not rate or not hours or used > hours or not cost:
        raise ValueError("Expected a priced term and one GPU's billable hours")
    return {
        "on_demand_usd": rate * used,
        "commitment_usd": cost,
        "savings_usd": rate * used - cost,
        "break_even_hours": cost / rate,
        "break_even_fraction": cost / (rate * hours),
    }
