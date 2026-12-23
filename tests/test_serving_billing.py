from datetime import UTC, datetime, timedelta

import pytest

from deploy.aws import serving_billing as billing

ACCOUNT = "123456789012"
RUN = "a" * 32
SECOND = "b" * 32
SCOPE = {"runs": [RUN, SECOND], "start": "2026-01-01", "end": "2026-01-03"}


def test_frozen_scope_no_untrusted_inputs_no_writes():
    later = datetime.now(UTC) + timedelta(hours=12)
    spec = billing.workflow(ACCOUNT, **SCOPE, recheck_at=[later])
    jobs = [s for s in spec["States"].values() if s["Type"] == "Task"]
    assert len(jobs) == 2
    for job in jobs:
        assert job["Resource"] == "arn:aws:states:::aws-sdk:costexplorer:getCostAndUsage"
        assert job["Retry"][0]["MaxAttempts"] == 1
        filters = job["Parameters"]["Filter"]["And"]
        assert filters[-1] == {"Tags": {"Key": billing.TAG, "Values": [RUN, SECOND]}}
        dims = {x["Dimensions"]["Key"]: x["Dimensions"]["Values"] for x in filters[:-1]}
        assert dims == {
            "LINKED_ACCOUNT": [ACCOUNT],
            "REGION": ["us-east-1"],
            "SERVICE": ["Amazon SageMaker"],
            "OPERATION": ["RunInstance"],
            "RECORD_TYPE": ["Usage"],
        }
    assert spec["States"]["Validate0"]["Default"] == "Wait1"
    assert spec["States"]["Validate1"]["Default"] == "Collected"
    assert spec["States"]["Incomplete"]["Type"] == "Fail"
    for invalid in ([later, later], [later] * 4, [later + timedelta(days=29)]):
        with pytest.raises(ValueError):
            billing.workflow(ACCOUNT, **SCOPE, recheck_at=invalid)
    for runs in ([], [RUN, RUN], [RUN[:8]], [RUN + "*"]):
        with pytest.raises(ValueError):
            billing.workflow(ACCOUNT, **{**SCOPE, "runs": runs})


def group(run, usage="USE1-Host:ml.g5.xlarge", amount="0.00000048"):
    return {
        "Keys": [billing.TAG + "$" + run, usage],
        "Metrics": {
            "UnblendedCost": {"Amount": amount, "Unit": "USD"},
            "UsageQuantity": {"Amount": "0.1", "Unit": "Hrs"},
        },
    }


def report():
    return {
        "GroupDefinitions": billing.GROUPS,
        "ResultsByTime": [
            {
                "TimePeriod": {"Start": "2026-01-01", "End": "2026-01-02"},
                "Estimated": False,
                "Groups": [group(RUN), group(SECOND, "USE1-Train:ml.g5.xlarge", "1.21")],
            },
            {
                "TimePeriod": {"Start": "2026-01-02", "End": "2026-01-03"},
                "Estimated": False,
                "Groups": [group(RUN)],
            },
        ],
    }


@pytest.mark.parametrize("sku", ["ml.g5.4xlarge", "ml.g6.4xlarge"])
def test_single_gpu_serving_costs_include_larger_hosts(sku):
    data = report()
    data["ResultsByTime"][0]["Groups"][0] = group(RUN, f"USE1-Host:{sku}", "0.25")
    assert billing.review(data, **SCOPE)[RUN] == {"status": "review", "serving_usd": "0.250001"}


def test_totals_round_up_once_and_exclude_training():
    data = report()
    assert billing.review(data, **SCOPE) == {
        RUN: {"status": "review", "serving_usd": "0.000001"},
        SECOND: {"status": "missing", "serving_usd": None},
    }
    data["ResultsByTime"][0]["Estimated"] = True
    assert billing.review(data, **SCOPE)[RUN]["status"] == "estimated"


@pytest.mark.parametrize(
    "extra",
    [
        group(RUN),
        group(RUN[:8]),
        group("d" * 32),
        group(SECOND, "USE1-Host:ml.unknown"),
        group(SECOND, "USE1-Host:ml.g6.8xlarge"),
        group(SECOND, amount="-1"),
        group(SECOND, amount="NaN"),
        group(SECOND, amount="0"),
    ],
)
def test_ambiguous_charges_are_rejected(extra):
    data = report()
    data["ResultsByTime"][0]["Groups"].append(extra)
    with pytest.raises(ValueError):
        billing.review(data, **SCOPE)


def test_reject_partial_pages_days_and_non_usd():
    data = report()
    with pytest.raises(ValueError):
        billing.review({**data, "NextPageToken": "more"}, **SCOPE)
    with pytest.raises(ValueError):
        billing.review({**data, "ResultsByTime": data["ResultsByTime"][1:]}, **SCOPE)
    data["ResultsByTime"][0]["Groups"][0]["Metrics"]["UnblendedCost"]["Unit"] = "EUR"
    with pytest.raises(ValueError):
        billing.review(data, **SCOPE)
