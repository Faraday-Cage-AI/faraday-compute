"""Optional, account-scoped reads after customer destination verification.

Per Datta, Roma FC-63, Dec 22, 2026, keep customer compute checks separate
from job approval. No quota request, public default or capacity reservation.
"""

from typing import Annotated, Literal

from botocore.exceptions import BotoCoreError, ClientError
from pydantic import Field

from .managed_sagemaker_models import MAX_PLACEMENTS, SageMakerInstance
from .models import StrictModel

# https://docs.aws.amazon.com/general/latest/gr/sagemaker.html
# Regional on-demand training jobs and real-time endpoints, in that order.
_CODES: dict[SageMakerInstance, tuple[str, str]] = {
    "ml.g5.xlarge": ("L-B6D80D9C", "L-1928E07B"),
    "ml.g5.2xlarge": ("L-2D6DEB3C", "L-9614C779"),
    "ml.g5.4xlarge": ("L-FE869B40", "L-C1B9A48D"),
    "ml.g6.xlarge": ("L-56AE9D73", "L-D470D954"),
    "ml.g6.2xlarge": ("L-A1025C0C", "L-98BDE811"),
    "ml.g6.4xlarge": ("L-07B51BA0", "L-DFB10FDE"),
    "ml.g6e.2xlarge": ("L-D1AFBF6F", "L-F8D7F460"),
    "ml.g6e.4xlarge": ("L-945D83D8", "L-93531071"),
    "ml.g5.8xlarge": ("L-43F5FC95", "L-065D610E"),
    "ml.g5.12xlarge": ("L-C6383286", "L-65C4BD00"),
    "ml.g6.12xlarge": ("L-50B5B169", "L-0A29AACF"),
    "ml.g6e.12xlarge": ("L-F70A2467", "L-60313EA3"),
    "ml.g7e.12xlarge": ("L-99850E94", "L-545CE6C9"),
    "ml.g6e.8xlarge": ("L-812CA1D8", "L-96A28D02"),
    "ml.g7e.2xlarge": ("L-4BCBE0A9", "L-5AA715AC"),
    "ml.g7e.4xlarge": ("L-086A0843", "L-E0B29A94"),
    "ml.g7e.8xlarge": ("L-64ACD16E", "L-DFC87F45"),
    "ml.p5.4xlarge": ("L-C2764A80", "L-F19FE9CF"),
}
_MAX = 2**31 - 1
Limit = Annotated[int, Field(strict=True, ge=0, le=_MAX)] | Literal["access_denied", "unavailable"]


class InstanceQuotas(StrictModel):
    instance_type: SageMakerInstance
    training: Limit
    serving: Limit


class GPUQuotas(StrictModel):
    region: str = Field(pattern=r"^[a-z]{2}-[a-z]+-[0-9]$")
    instances: list[InstanceQuotas] = Field(min_length=1, max_length=MAX_PLACEMENTS)


def _arn(aws, code):
    return f"arn:aws:servicequotas:{aws.region}:{aws.account_id}:sagemaker/{code}"


def quota_policy(aws):
    """Render separately for review. Existing workload role policies stay unchanged."""
    return {
        "Version": "2012-10-17",
        "Statement": [
            {
                "Effect": "Allow",
                "Action": "servicequotas:GetServiceQuota",
                "Resource": [
                    _arn(aws, code) for instance in aws.instance_types for code in _CODES[instance]
                ],
            }
        ],
    }


def _limit(backend, code) -> Limit:
    try:
        reply = backend.client("service-quotas").get_service_quota(
            ServiceCode="sagemaker", QuotaCode=code
        )
    except ClientError as exc:
        if exc.response.get("Error", {}).get("Code") in (
            "AccessDeniedException",
            "AccessDenied",
            "UnauthorizedOperation",
        ):
            return "access_denied"
        return "unavailable"
    except (BotoCoreError, OSError):
        return "unavailable"

    quota = reply.get("Quota") if isinstance(reply, dict) else None
    if (
        not isinstance(quota, dict)
        or quota.get("ServiceCode") != "sagemaker"
        or quota.get("QuotaCode") != code
        or ("QuotaArn" in quota and quota["QuotaArn"] != _arn(backend.aws, code))
        or quota.get("QuotaAppliedAtLevel", "ACCOUNT") != "ACCOUNT"
        or quota.get("GlobalQuota", False) is not False
        or "ErrorReason" in quota
    ):
        return "unavailable"
    value = quota.get("Value")
    if type(value) not in (int, float) or not 0 <= value <= _MAX or value != int(value):
        return "unavailable"
    return int(value)


def gpu_limits(backend):
    rows = []
    for instance in backend.aws.instance_types:
        training, serving = _CODES[instance]
        rows.append(
            InstanceQuotas(
                instance_type=instance,
                training=_limit(backend, training),
                serving=_limit(backend, serving),
            )
        )
    return GPUQuotas(region=backend.aws.region, instances=rows).model_dump()
