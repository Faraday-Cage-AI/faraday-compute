"""Collect private SageMaker cost evidence in AWS without access to the Studio ledger."""

import re
from datetime import UTC, date, datetime, timedelta
from decimal import ROUND_UP, Decimal

TAG = "faraday.compute/managed-run"
GROUPS = [{"Type": "TAG", "Key": TAG}, {"Type": "DIMENSION", "Key": "USAGE_TYPE"}]
TRAIN = "USE1-Train:"


def query(account, runs, start, end):
    """Fix scope at deployment. Dates are UTC and end is exclusive."""
    if not re.fullmatch(r"[0-9]{12}", account) or not 1 <= len(runs) <= 10:
        raise ValueError("Choose one linked account and one to ten managed runs")
    if len(set(runs)) != len(runs) or not all(re.fullmatch("[a-f0-9]{32}", r) for r in runs):
        raise ValueError("Use distinct full Studio run IDs")
    days = (date.fromisoformat(end) - date.fromisoformat(start)).days
    if not 1 <= days <= 14:
        raise ValueError("Use a complete billing window of up to fourteen days")
    dimensions = {
        "LINKED_ACCOUNT": account,
        "SERVICE": "Amazon SageMaker",
        "REGION": "us-east-1",
        "OPERATION": "RunInstance",
        "RECORD_TYPE": "Usage",
    }
    filters = [{"Dimensions": {"Key": k, "Values": [v]}} for k, v in dimensions.items()]
    filters.append({"Tags": {"Key": TAG, "Values": sorted(runs)}})
    return {
        "Granularity": "DAILY",
        "TimePeriod": {"Start": start, "End": end},
        "Metrics": ["UnblendedCost", "UsageQuantity"],
        "Filter": {"And": filters},
        "GroupBy": GROUPS,
    }


def workflow(account, runs, start, end, *, recheck_at=()):
    """Standard Step Functions. Keep snapshots in private execution history, never log them."""
    request = query(account, runs, start, end)
    now = datetime.now(UTC)
    if (
        len(recheck_at) > 3
        or any(dt.tzinfo is None or not now < dt <= now + timedelta(days=28) for dt in recheck_at)
        or list(recheck_at) != sorted(set(recheck_at))
    ):
        raise ValueError("Choose up to three distinct increasing UTC rechecks within 28 days")
    states = {}
    for i in range(len(recheck_at) + 1):
        if i:
            states[f"Wait{i}"] = {
                "Type": "Wait",
                "Timestamp": recheck_at[i - 1].astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ"),
                "Next": f"Collect{i}",
            }
        states[f"Collect{i}"] = {
            "Type": "Task",
            "Resource": "arn:aws:states:::aws-sdk:costexplorer:getCostAndUsage",
            "Parameters": request,
            "TimeoutSeconds": 60,
            "Retry": [
                {
                    "ErrorEquals": ["States.TaskFailed", "States.Timeout"],
                    "IntervalSeconds": 30,
                    "MaxAttempts": 1,
                }
            ],
            "Next": f"Validate{i}",
        }
        states[f"Validate{i}"] = {
            "Type": "Choice",
            "Choices": [{"Variable": "$.NextPageToken", "IsPresent": True, "Next": "Incomplete"}],
            "Default": f"Wait{i + 1}" if i < len(recheck_at) else "Collected",
        }
    states["Incomplete"] = {"Type": "Fail", "Error": "IncompleteBillingPage"}
    states["Collected"] = {"Type": "Succeed"}
    return {"StartAt": "Collect0", "TimeoutSeconds": 29 * 86400, "States": states}


def positive(metric, unit):
    value = metric["Amount"]
    if metric["Unit"] != unit or not re.fullmatch(r"[0-9]{1,8}(?:[.][0-9]{1,16})?", value):
        raise ValueError("Unexpected billing metric")
    number = Decimal(value)
    if number <= 0:
        raise ValueError("Zero or credit requires separate operator review")
    return number


def review(response, *, runs, start, end):
    """Summarize a trusted execution's complete result. Never issue a ledger write."""
    if response.get("NextPageToken") or response["GroupDefinitions"] != GROUPS:
        raise ValueError("Require a complete response grouped by managed run and usage type")
    first = date.fromisoformat(start)
    days = (date.fromisoformat(end) - first).days
    rows = response["ResultsByTime"]
    if not 1 <= days <= 14 or len(rows) != days:
        raise ValueError("Incomplete billing window")
    totals = {run: Decimal(0) for run in runs}
    estimated = False
    for offset, row in enumerate(rows):
        day = first + timedelta(days=offset)
        expected = {"Start": day.isoformat(), "End": (day + timedelta(days=1)).isoformat()}
        if row["TimePeriod"] != expected or type(row["Estimated"]) is not bool:
            raise ValueError("Ambiguous billing window")
        estimated |= row["Estimated"]
        seen = set()
        for group in row["Groups"]:
            tag, usage = group["Keys"]
            run = tag.removeprefix(TAG + "$")
            if tag == run or run not in totals or (run, usage) in seen:
                raise ValueError("Unmatched or duplicate billing group")
            seen.add((run, usage))
            if usage.startswith(TRAIN):
                continue
            if not re.fullmatch(r"USE1-Host:ml[.]g[56][.](?:2)?xlarge", usage):
                raise ValueError("Unexpected instance class or operation")
            positive(group["Metrics"]["UsageQuantity"], "Hrs")
            totals[run] += positive(group["Metrics"]["UnblendedCost"], "USD")
    return {
        run: {
            "status": "missing" if not usd else "estimated" if estimated else "review",
            "serving_usd": str(usd.quantize(Decimal("0.000001"), rounding=ROUND_UP))
            if usd
            else None,
        }
        for run, usd in totals.items()
    }
