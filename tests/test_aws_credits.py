import importlib.util
import json
from datetime import UTC, datetime
from pathlib import Path
from unittest.mock import Mock

import pytest
from botocore.exceptions import ClientError

path = Path(__file__).resolve().parents[1] / "scripts/aws_credits.py"
spec = importlib.util.spec_from_file_location("aws_credits", path)
credits = importlib.util.module_from_spec(spec)
spec.loader.exec_module(credits)
PAYER = "111111111111"
ACCOUNT = "222222222222"
NOW = datetime(2026, 12, 12, tzinfo=UTC)


def allocation(amount="-0.123456", **overrides):
    return {
        "creditId": "private-credit-id",
        "billingMonth": "2026-12",
        "accountId": ACCOUNT,
        "appliedServiceName": "AmazonSageMaker",
        "creditAmount": {"currencyCode": "USD", "currencyAmount": amount},
        "isEstimatedBill": True,
        **overrides,
    }


def test_only_observed_workload_and_service_across_pages():
    api = Mock()
    api.get_credit_allocation_history.side_effect = [
        {
            "creditAllocationHistoryList": [
                allocation(accountId=PAYER),
                allocation(appliedServiceName="AmazonRDS"),
                allocation(isEstimatedBill=False),
            ],
            "nextToken": "next",
        },
        {"creditAllocationHistoryList": [allocation("0.02"), allocation("-1", creditId="other")]},
    ]
    api.get_credits.return_value = {
        "credits": [
            {
                "creditId": "private-credit-id",
                "description": "private company name",
                "accountId": PAYER,
                "creditStatus": "ENABLED",
                "creditSharingType": "DEFAULT",
                "estimatedAmount": {"currencyCode": "USD", "currencyAmount": "12.500"},
                "endDate": datetime(2027, 3, 1, tzinfo=UTC),
            },
            {
                "creditId": "unused",
                "estimatedAmount": {"currencyCode": "USD", "currencyAmount": "999"},
            },
        ]
    }
    result = credits.report(api, PAYER, ACCOUNT, NOW)
    assert result["offset_usd"] == "1.103456" and result["estimated_bill"] is True
    first, second = result["allocations"]
    assert first["offset_usd"] == "0.103456"
    assert first["grant"]["estimated_remaining_usd"] == "12.500"
    assert first["grant"]["expires_at"] == "2027-03-01T00:00:00+00:00"
    assert second == {"offset_usd": "1", "grant": None}
    for private in (PAYER, ACCOUNT, "private", "unused", "999", "other"):
        assert private not in json.dumps(result)
    start = datetime(2026, 12, 1, tzinfo=UTC)
    api.get_credits.assert_called_once_with(accountId=PAYER, startDate=start, payerAccountFlag=True)
    api.get_credit_allocation_history.assert_called_with(
        accountId=PAYER,
        startDate=start,
        endDate=datetime(2027, 1, 1, tzinfo=UTC),
        nextToken="next",
        maxResults=1000,
    )


def test_no_history_means_unknown_even_if_other_accounts_have_credits():
    api = Mock()
    api.get_credit_allocation_history.return_value = {
        "creditAllocationHistoryList": [allocation(accountId=PAYER)]
    }
    result = credits.report(api, PAYER, ACCOUNT, NOW)
    assert result["offset_usd"] is None and result["estimated_bill"] is None
    assert result["allocations"] == []
    api.get_credits.assert_not_called()


@pytest.mark.parametrize(
    "bad_page",
    [
        {"partialResults": True},
        {"failedMonths": ["2026-12"]},
        {"nextToken": "repeated"},
        {"creditAllocationHistoryList": [allocation("NaN")]},
        {
            "creditAllocationHistoryList": [
                allocation(creditAmount={"currencyCode": "EUR", "currencyAmount": "1"})
            ]
        },
        {"creditAllocationHistoryList": [allocation(billingMonth="2026-11")]},
    ],
)
def test_incomplete_or_inconsistent_evidence_fails_closed(bad_page):
    api = Mock()
    api.get_credit_allocation_history.return_value = {
        "creditAllocationHistoryList": [allocation()],
        **bad_page,
    }
    with pytest.raises(ValueError):
        credits.report(api, PAYER, ACCOUNT, NOW)
    api.get_credits.assert_not_called()


def test_inactive_workload_stops_before_billing_lookup():
    session = Mock()
    sts = Mock()
    sts.get_caller_identity.return_value = {"Account": PAYER}
    org = Mock()
    org.describe_account.return_value = {"Account": {"Id": ACCOUNT, "State": "CLOSED"}}
    session.create_client.side_effect = [sts, org]
    with pytest.raises(ValueError, match="workload"):
        credits.check(session, ACCOUNT)
    org.describe_account.assert_called_once_with(AccountId=ACCOUNT)


def test_direct_account_and_missing_balance_do_not_require_org_or_guess_from_award():
    session, sts, billing = Mock(), Mock(), Mock()
    sts.get_caller_identity.return_value = {"Account": ACCOUNT}

    def history(**params):
        row = allocation(billingMonth=params["startDate"].strftime("%Y-%m"), isEstimatedBill=False)
        return {"creditAllocationHistoryList": [row]}

    billing.get_credit_allocation_history.side_effect = history
    billing.get_credits.return_value = {
        "credits": [
            {
                "creditId": "private-credit-id",
                "creditStatus": "DISABLED",
                "initialAmount": {"currencyCode": "USD", "currencyAmount": "100"},
            }
        ]
    }
    session.create_client.side_effect = lambda name, **kw: {"sts": sts, "billing": billing}[name]
    result = credits.check(session, ACCOUNT)
    assert result["estimated_bill"] is False
    grant = result["allocations"][0]["grant"]
    assert grant["status"] == "DISABLED" and grant["estimated_remaining_usd"] is None


def test_cli_does_not_echo_billing_errors(monkeypatch, capsys):
    monkeypatch.setattr("sys.argv", ["aws_credits.py", "--profile", "fake", "--account", ACCOUNT])
    error = ClientError(
        {"Error": {"Code": "AccessDenied", "Message": "sensitive detail"}}, "GetCredits"
    )
    monkeypatch.setattr(credits, "Session", Mock(side_effect=error))
    with pytest.raises(SystemExit) as exc:
        credits.main()
    assert exc.value.code == 1
    out, err = capsys.readouterr()
    assert not out and "incomplete" in err and "sensitive" not in err
