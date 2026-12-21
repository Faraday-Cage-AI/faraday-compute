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

    def query(self):
        _, _, _, region, account, _ = self.arn.split(":", 5)
        dimensions = {
            "LINKED_ACCOUNT": account,
            "REGION": region,
            "SERVICE": "Amazon SageMaker",
            "RECORD_TYPE": "Usage",
            "RESOURCE_ID": self.arn,
        }
        return {
            "TimePeriod": _period(self.start, self.end),
            "Granularity": "DAILY",
            "Filter": {
                "And": [{"Dimensions": {"Key": k, "Values": [v]}} for k, v in dimensions.items()]
            },
            "GroupBy": GROUPS,
            "Metrics": ["UnblendedCost", "UsageQuantity"],
        }


def _scope(settings, identifier, stage):
    if stage not in ("training", "serving"):
        raise Conflict("Choose training or serving")
    with read_ledger(settings) as (journal, db):
        run, _ = journal._row(db, identifier)
        hold = db.execute(
            "SELECT * FROM managed_compute_holds WHERE run_id=? AND stage=?", (identifier, stage)
        ).fetchone()
        if not hold or not hold["held_micro"]:
            raise Conflict("No outstanding hold for this stage")
        check_hold(hold)
        result = run["result"]
        if hold_status(run["phase"], result.get("cleanup_complete")) != "needs_evidence":
            raise Conflict("Confirm shutdown before checking AWS billing")
        profile = journal.saved_profile(db, run)
        role = "training" if stage == "training" else "candidate"
        op = journal.operation(db, identifier, f"{role}/Job")
        if profile.compute.backend != "aws-sagemaker" or not op or op["state"] != "observed":
            raise Conflict("No observed SageMaker resource for this hold")
        aws = profile.compute.aws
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
        )


def _positive(metric, unit):
    value = metric["Amount"]
    if metric["Unit"] != unit or not re.fullmatch(r"[0-9]{1,8}(?:[.][0-9]{1,16})?", value):
        raise ValueError()
    amount = Decimal(value)
    if amount <= 0:
        raise ValueError()
    return amount


def _review(scope, data, today):
    response = strict_json(data.decode("utf-8"))
    if (
        not isinstance(response, dict)
        or "NextToken" in response
        or "NextPageToken" in response
        or response["GroupDefinitions"] != GROUPS
    ):
        raise ValueError()
    rows = response["ResultsByTime"]
    if not rows or not isinstance(rows, list) or len(rows) != (scope.end - scope.start).days:
        raise ValueError()
    stage = "Train" if scope.stage == "training" else "Host"
    # In the pilot region require the exact on-demand usage type. Other
    # regions still have to match the full account, region and resource ARN.
    prefix = "USE1-" if ":us-east-1:" in scope.arn else r"(?:[A-Z0-9]+-)?"
    kind = prefix + re.escape(f"{stage}:{scope.instance}")
    missing_days = []
    hours = usd = Decimal(0)
    estimated = scope.end > today
    for offset, row in enumerate(rows):
        day = scope.start + offset * DAY
        if row["TimePeriod"] != _period(day, day + DAY) or type(row["Estimated"]) is not bool:
            raise ValueError()
        estimated |= row["Estimated"]
        groups = row["Groups"]
        if not isinstance(groups, list) or len(groups) > 1:
            raise ValueError()
        if not groups:
            missing_days.append(day.isoformat())
            continue
        group = groups[0]
        if not isinstance(group["Keys"], list):
            raise ValueError()
        arn, usage = group["Keys"]
        if arn != scope.arn or not re.fullmatch(kind, usage):
            raise ValueError()
        usd += _positive(group["Metrics"]["UnblendedCost"], "USD")
        hours += _positive(group["Metrics"]["UsageQuantity"], "Hrs")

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
        "includes_credits": False,
        "query_sha256": sha(encode(scope.query())),
        "response_sha256": sha(data),
        "ledger_changed": False,
    }


def billing_review(settings: Settings, identifier: str, stage: str, response: Path | None):
    scope = _scope(settings, identifier, stage)
    today = datetime.now(UTC).date()
    if scope.end > today + DAY or scope.end - scope.start > 14 * DAY:
        raise Conflict("Invalid billing window for one resource query")
    if response is None:
        if scope.start < today - 14 * DAY:
            raise Conflict("Outside the resource query window. Review archived billing evidence.")
        return scope.query()
    try:
        return _review(scope, read_file(response), today)
    except OSError:
        raise Conflict("Cannot open the private AWS billing response") from None
    except (ValueError, TypeError, KeyError, AttributeError, RecursionError):
        raise Conflict("Incomplete or mismatched AWS billing evidence. Keep the hold.") from None
