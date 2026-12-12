"""Check this month's SageMaker credits from a billing workstation. Read only."""

import argparse
import json
import re
from datetime import UTC, datetime
from decimal import Decimal, InvalidOperation

from botocore.config import Config
from botocore.exceptions import BotoCoreError, ClientError
from botocore.session import Session


def usd(amount):
    value = Decimal(amount["currencyAmount"])
    if amount["currencyCode"] != "USD" or not value.is_finite():
        raise ValueError("Expected a finite USD amount")
    return value


def allocations(billing, caller, start, end):
    request = {"accountId": caller, "startDate": start, "endDate": end, "maxResults": 1000}
    seen = set()
    while True:
        page = billing.get_credit_allocation_history(**request)
        if page.get("partialResults") or page.get("failedMonths"):
            raise ValueError("Incomplete credit history")
        yield from page["creditAllocationHistoryList"]
        token = page.get("nextToken")
        if not token:
            return
        if token in seen:
            raise ValueError("Repeated billing page")
        seen.add(token)
        request["nextToken"] = token


def grant_details(grant):
    if grant is None:
        return None
    balance = grant.get("estimatedAmount")
    expiry = grant.get("endDate")
    return {
        "status": grant.get("creditStatus"),
        "expires_at": expiry.astimezone(UTC).isoformat() if expiry else None,
        "estimated_remaining_usd": str(usd(balance)) if balance else None,
        "sharing": grant.get("creditSharingType"),
        "owner_sharing_enabled": grant.get("accountHasCreditSharingEnabled"),
    }


def report(billing, caller, account, now):
    start = datetime(now.year, now.month, 1, tzinfo=UTC)
    end = datetime(now.year + (now.month == 12), now.month % 12 + 1, 1, tzinfo=UTC)
    month = start.strftime("%Y-%m")
    offsets = {}
    estimated = False
    for row in allocations(billing, caller, start, end):
        if row["accountId"] != account or row["appliedServiceName"] != "AmazonSageMaker":
            continue
        if row["billingMonth"] != month or type(row["isEstimatedBill"]) is not bool:
            raise ValueError("Unexpected billing period or status")
        key = row["creditId"]
        # AWS reports reductions as negatives. Preserve any reversals in the net offset.
        offsets[key] = offsets.get(key, Decimal(0)) - usd(row["creditAmount"])
        estimated |= row["isEstimatedBill"]

    grants = {}
    if offsets:
        inventory = billing.get_credits(accountId=caller, startDate=start, payerAccountFlag=True)
        grants = {row["creditId"]: row for row in inventory["credits"]}

    # Do not infer an unused balance from an original award or from a missing row.
    return {
        "checked_at": now.isoformat(),
        "workload_ending": account[-4:],
        "month_utc": month,
        "service": "AmazonSageMaker",
        "offset_usd": str(sum(offsets.values())) if offsets else None,
        "estimated_bill": estimated if offsets else None,
        "allocations": [
            {"offset_usd": str(value), "grant": grant_details(grants.get(key))}
            for key, value in offsets.items()
        ],
    }


def check(session, account):
    config = Config(
        connect_timeout=5,
        read_timeout=20,
        retries={"total_max_attempts": 2},
        ignore_configured_endpoint_urls=True,
    )

    def client(name):
        return session.create_client(name, region_name="us-east-1", config=config)

    caller = client("sts").get_caller_identity()["Account"]
    if account != caller:
        member = client("organizations").describe_account(AccountId=account)["Account"]
        if member["Id"] != account or member["State"] != "ACTIVE":
            raise ValueError("Check the workload account")
    return report(client("billing"), caller, account, datetime.now(UTC))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--profile", required=True, help="AWS billing profile")
    parser.add_argument("--account", required=True, help="12-digit workload account ID")
    args = parser.parse_args()
    if not re.fullmatch("[0-9]{12}", args.account):
        parser.error("Provide a 12-digit workload account ID")
    try:
        result = check(Session(profile=args.profile), args.account)
    except (BotoCoreError, ClientError, KeyError, TypeError, ValueError, InvalidOperation):
        # Raw AWS errors can disclose account or identity details.
        parser.exit(1, "Credit check incomplete. Verify the account, billing access and data.\n")
    print(json.dumps(result, indent=2))


if __name__ == "__main__":
    main()
