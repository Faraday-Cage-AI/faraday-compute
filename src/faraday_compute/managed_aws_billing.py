"""Build and inspect a single private SageMaker cost query. No payer client or writes."""

import re
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from math import ceil
from pathlib import Path

from .compute_holds import check_hold, hold_status
from .config import Settings
from .connectors import strict_json
from .managed_charge_review import _resource, read_ledger
from .managed_files import read_file
from .source_data import encode, sha
from .store import Conflict

GROUPS = [{"Type": "DIMENSION", "Key": key} for key in ("RESOURCE_ID", "USAGE_TYPE")]
DAY = timedelta(days=1)


def _period(start, end):
    return {"Start": start.isoformat(), "End": end.isoformat()}


def _utc(value):
    stamp = datetime.fromisoformat(value)
    if stamp.tzinfo is None:
        raise Conflict("Cannot determine the UTC billing window")
    return stamp.astimezone(UTC)


@dataclass(frozen=True)
class Scope:
    run_id: str
    stage: str
    arn: str
    instance: str
    start: date
    end: date
    training_seconds: int | None
    revision: int
    serving_window_seconds: int | None = None
    held_micro: int = 0
    binding_sha256: str = ""

    def query(self):
        return _query((self,))


def _window(scopes):
    return min(s.start for s in scopes), max(s.end for s in scopes)


def _query(scopes, *, batch=False):
    first = scopes[0]
    _, _, _, region, account, _ = first.arn.split(":", 5)
    if not batch and any(s.run_id != first.run_id for s in scopes):
        raise Conflict("AWS billing resources do not belong to the same run")
    if len({s.arn for s in scopes}) != len(scopes) or any(
        s.arn.split(":", 5)[3:5] != [region, account] for s in scopes
    ):
        raise Conflict("Choose distinct AWS resources in one account and region")
    dimensions = {
        "LINKED_ACCOUNT": [account],
        "REGION": [region],
        "SERVICE": ["Amazon SageMaker"],
        "RECORD_TYPE": ["Usage"],
        "RESOURCE_ID": [s.arn for s in scopes],
    }
    return {
        "TimePeriod": _period(*_window(scopes)),
        "Granularity": "DAILY",
        "Filter": {"And": [{"Dimensions": {"Key": k, "Values": v}} for k, v in dimensions.items()]},
        "GroupBy": GROUPS,
        "Metrics": ["UnblendedCost", "UsageQuantity"],
    }


def _scopes(settings, identifier, stage):
    if stage not in ("training", "serving", "both"):
        raise Conflict("Choose training, serving or both")
    # Read the two receipts in the same workspace snapshot. Never silently
    # drop a missing, unverified or already settled stage from a paired check.
    with read_ledger(settings) as (journal, db):
        run, _ = journal._row(db, identifier)
        if hold_status(run["phase"], run["result"].get("cleanup_complete")) != "needs_evidence":
            raise Conflict("Confirm shutdown before checking AWS billing")
        profile = journal.saved_profile(db, run)
        stages = ("training", "serving") if stage == "both" else (stage,)
        return tuple(_stage(journal, db, run, profile, part) for part in stages)


def _job(stage):
    return "training/Job" if stage == "training" else "candidate/Job"


def _stage(journal, db, run, profile, stage):
    identifier = run["id"]
    hold = db.execute(
        "SELECT * FROM managed_compute_holds WHERE run_id=? AND stage=?", (identifier, stage)
    ).fetchone()
    op = journal.operation(db, identifier, _job(stage))
    return _receipt_scope(run, profile, stage, hold, op)


def _receipt_scope(run, profile, stage, hold, op):
    identifier = run["id"]
    owner = profile.customer_cloud.summary() if profile.customer_cloud else None
    if run.get("customer_compute") != owner:
        raise Conflict("AWS billing hold belongs to another compute account")
    if not hold or not hold["held_micro"]:
        raise Conflict(f"No outstanding hold for {stage}")
    check_hold(hold)
    if hold["run_id"] != identifier or hold["stage"] != stage:
        raise Conflict("Unexpected compute hold")
    result = run["result"]
    if (
        profile.compute.backend != "aws-sagemaker"
        or not op
        or op["state"] != "observed"
        or op["run_id"] != identifier
        or op["name"] != _job(stage)
    ):
        raise Conflict("No observed SageMaker resource for this hold")
    aws = profile.compute.aws
    role = op["name"].removesuffix("/Job")
    arn = _resource(aws, run, role, op)
    usage = result.get(stage + "_usage") or {}
    instance = usage.get("instance")
    if not isinstance(instance, str) or instance not in aws.instance_types:
        raise Conflict("Missing or unrecognized SageMaker instance")
    start, end = _utc(run["created_at"]), _utc(run["updated_at"])
    seconds = None
    if stage == "training":
        seconds = usage.get("seconds")
        if type(seconds) is not int or seconds < 1:
            raise Conflict("Missing billable training time")
    else:
        start = _utc(usage["created_at"])
    if end < start:
        raise Conflict("Invalid SageMaker receipt dates")
    return Scope(
        identifier,
        stage,
        arn,
        instance,
        start.date(),
        end.date() + DAY,
        seconds,
        hold["revision"],
        ceil((end - start).total_seconds()) if stage == "serving" else None,
        held_micro=hold["held_micro"],
        binding_sha256=sha(encode([run["digest"], op["digest"]])),
    )


def _positive(metric, unit):
    value = metric["Amount"]
    if metric["Unit"] != unit or not re.fullmatch(r"[0-9]{1,8}(?:[.][0-9]{1,16})?", value):
        raise ValueError()
    amount = Decimal(value)
    if amount <= 0:
        raise ValueError()
    return amount


def _split(scopes, data):
    """Validate the whole response before attributing a day to either receipt."""
    response = strict_json(data.decode("utf-8"))
    if (
        not isinstance(response, dict)
        or "NextToken" in response
        or "NextPageToken" in response
        or response["GroupDefinitions"] != GROUPS
    ):
        raise ValueError()
    start, end = _window(scopes)
    rows = response["ResultsByTime"]
    if not rows or not isinstance(rows, list) or len(rows) != (end - start).days:
        raise ValueError()
    by_resource = {s.arn: {} for s in scopes}
    if len(by_resource) != len(scopes):
        raise ValueError()
    for offset, row in enumerate(rows):
        day = start + offset * DAY
        if row["TimePeriod"] != _period(day, day + DAY) or type(row["Estimated"]) is not bool:
            raise ValueError()
        groups = row["Groups"]
        # Grouped evidence must attribute every amount to a resource.
        if row.get("Total", {}) != {} or not isinstance(groups, list) or len(groups) > len(scopes):
            raise ValueError()
        for group in groups:
            if not isinstance(group["Keys"], list):
                raise ValueError()
            arn, _ = group["Keys"]
            scope = next((s for s in scopes if s.arn == arn), None)
            if not scope or not scope.start <= day < scope.end or day in by_resource[arn]:
                raise ValueError()
            by_resource[arn][day] = group
    return rows, by_resource


def _stage_report(scope, groups, rows, start, today, *, amount_reader=_positive):
    stage = "Train" if scope.stage == "training" else "Host"
    # In the pilot region require the exact on-demand usage type. Other
    # regions still have to match the full account, region and resource ARN.
    prefix = "USE1-" if ":us-east-1:" in scope.arn else r"(?:[A-Z0-9]+-)?"
    kind = prefix + re.escape(f"{stage}:{scope.instance}")
    missing_days = []
    hours = usd = Decimal(0)
    estimated = scope.end > today
    for offset in range((scope.end - scope.start).days):
        day = scope.start + offset * DAY
        estimated |= rows[(day - start).days]["Estimated"]
        group = groups.get(day)
        if group is None:
            missing_days.append(day.isoformat())
            continue
        arn, usage = group["Keys"]
        if arn != scope.arn or not re.fullmatch(kind, usage):
            raise ValueError()
        usd += amount_reader(group["Metrics"]["UnblendedCost"], "USD")
        hours += amount_reader(group["Metrics"]["UsageQuantity"], "Hrs")

    # Billing rows are operator evidence, never authorization to release money.
    if not hours:
        status = "missing"
    elif scope.training_seconds and abs(hours * 3600 - scope.training_seconds) >= Decimal("0.5"):
        status = "usage_mismatch"
    elif scope.stage == "serving" and (
        scope.serving_window_seconds is None
        or hours * 3600 > Decimal(scope.serving_window_seconds) + Decimal("0.5")
    ):
        status = "usage_mismatch"
    elif scope.stage == "serving" and missing_days:
        status = "partial"
    else:
        status = "estimated" if estimated else "review"
    return {
        "run_id": scope.run_id,
        "stage": scope.stage,
        "expected_revision": scope.revision,
        "status": status,
        "period": _period(scope.start, scope.end),
        "instance": scope.instance,
        "estimated": estimated,
        "billable_training_seconds": scope.training_seconds,
        "serving_window_seconds": scope.serving_window_seconds,
        "days_without_usage": missing_days,
        "usage_hours": str(hours) if hours else None,
        "unblended_usage_usd": str(usd) if usd else None,
    }


def _review(scopes, data, today, *, batch=False):
    rows, by_resource = _split(scopes, data)
    query = _query(scopes, batch=batch)
    evidence = {
        "includes_credits": False,
        "query_sha256": sha(encode(query)),
        "response_sha256": sha(data),
        "ledger_changed": False,
    }
    start, _ = _window(scopes)
    # Multiple runs can have a training or serving charge on the same day.
    reports = [_stage_report(s, by_resource[s.arn], rows, start, today) for s in scopes]
    if len(scopes) == 1 and not batch:
        return {**reports[0], **evidence}
    ready = all(r["status"] == "review" for r in reports) and not any(
        row["Estimated"] for row in rows
    )
    result = {
        "period": query["TimePeriod"],
        "status": "review" if ready else "incomplete",
        "unblended_usage_usd": (
            str(sum(Decimal(r["unblended_usage_usd"]) for r in reports)) if ready else None
        ),
        **evidence,
    }
    if batch:
        return {**result, "items": reports}
    return {
        **result,
        "run_id": scopes[0].run_id,
        "stage": "both",
        "stages": {r["stage"]: r for r in reports},
    }


def billing_review(settings: Settings, identifier: str, stage: str, response: Path | None):
    scopes = _scopes(settings, identifier, stage)
    start, end = _window(scopes)
    today = datetime.now(UTC).date()
    if end > today + DAY or end - start > 14 * DAY:
        raise Conflict("Invalid billing window for one resource query")
    if response is None:
        if start < today - 14 * DAY:
            raise Conflict("Outside the resource query window. Review archived billing evidence.")
        return _query(scopes)
    try:
        report = _review(scopes, read_file(response), today)
    except OSError:
        raise Conflict("Cannot open the private AWS billing response") from None
    except (ValueError, TypeError, KeyError, AttributeError, RecursionError):
        raise Conflict("Incomplete or mismatched AWS billing evidence. Keep the hold.") from None
    if _scopes(settings, identifier, stage) != scopes:
        raise Conflict("Billing evidence changed during review. Recheck the outstanding holds.")
    return report
