"""Operator-bound cloud placement, separate from per-run settings.

Per Datta, Faraday product review, 21 December 2026, customers can use their
own cloud accounts. Provider credits cannot be inferred from a connected role.
"""

import json
import re
from typing import Literal

from pydantic import Field, model_validator

from .kubernetes import ClusterError, Kubernetes
from .learning_models import Contract
from .models import StrictModel
from .store import Conflict

Provider = Literal["aws", "azure", "gcp", "kubernetes"]
Workspace = r"^(home|ws-[0-9a-f]{16})$"
GUID = r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}"
SCOPE = {"aws": r"[0-9]{12}", "azure": GUID, "gcp": r"[a-z][a-z0-9-]{4,28}[a-z0-9]"}


class CustomerCompute(Contract):
    provider: Provider
    owner: Literal["customer"]
    workspace: str = Field(pattern=Workspace)
    reference_suffix: str = Field(pattern=r"^[a-z0-9-]{4}$")


class CustomerCloud(StrictModel):
    workspace: str = Field(pattern=Workspace)
    provider: Provider
    account: str | None = Field(default=None, max_length=36)
    namespace_uid: str | None = Field(default=None, pattern=f"^{GUID}$")
    claim_uid: str | None = Field(default=None, pattern=f"^{GUID}$")

    @model_validator(mode="after")
    def validate_destination(self):
        if self.provider == "kubernetes":
            if self.account is not None:
                raise ValueError("Generic Kubernetes uses a namespace and volume identity")
        elif not re.fullmatch(SCOPE[self.provider], self.account or ""):
            raise ValueError("Check the account, subscription or project identifier")
        if self.provider == "aws":
            if self.namespace_uid or self.claim_uid:
                raise ValueError("Choose one compute backend")
        elif not self.namespace_uid or not self.claim_uid:
            raise ValueError("Bind the namespace and volume before enabling compute")
        return self

    def summary(self):
        # This is the only representation used by Studio, run receipts and MCP.
        return {
            "owner": "customer",
            "provider": self.provider,
            "workspace": self.workspace,
            "reference_suffix": (self.account or self.namespace_uid)[-4:],
        }


def destination_checks(provider: Provider) -> list[str]:
    if provider == "aws":
        return [
            "workload_identity",
            "bucket_owner",
            "bucket_region",
            "public_access_block",
            "encryption",
        ]
    checks = ["tenant_namespace", "shared_volume"]
    if provider in {"azure", "gcp"}:
        checks.append("gpu_pool_accounts")
    return checks


def cluster_binding(driver, profile, workspace, provider, account):
    """Read the exact placement before first use and again before resource creation."""
    compute = profile.compute
    ns = compute.namespace
    meta = json.loads(driver.run("get", "namespace", ns, "-o", "json"))["metadata"]
    claim = json.loads(driver.run("get", "pvc", compute.volume_claim, "-n", ns, "-o", "json"))
    if (
        meta.get("labels", {}).get("faraday.compute/tenant") != profile.tenant
        or meta.get("deletionTimestamp")
        or claim["metadata"].get("deletionTimestamp")
        or claim.get("status", {}).get("phase") != "Bound"
        or "ReadWriteMany" not in claim.get("spec", {}).get("accessModes", [])
    ):
        raise ClusterError("Check the workspace namespace and shared volume")
    bound = CustomerCloud(
        workspace=workspace,
        provider=provider,
        account=account,
        namespace_uid=meta["uid"],
        claim_uid=claim["metadata"]["uid"],
    )
    # Require cloud evidence from every eligible node in both labelled pools.
    # A generic Kubernetes attachment deliberately makes no provider claim.
    if provider != "kubernetes":
        for pool in sorted({compute.training_pool, compute.inference_pool}):
            nodes = json.loads(
                driver.run("get", "nodes", "-l", f"faraday.compute/pool={pool}", "-o", "json")
            )["items"]
            if not nodes or not all(
                belongs(bound, node.get("spec", {}).get("providerID", "")) for node in nodes
            ):
                raise ClusterError("Check GPU pool nodes and their cloud account before connecting")
    return bound


def belongs(bound, identity):
    if not isinstance(identity, str):
        return False
    if bound.provider == "azure":
        return identity.lower().startswith(
            f"azure:///subscriptions/{bound.account}/resourcegroups/"
        )
    return bound.provider == "gcp" and identity.startswith(f"gce://{bound.account}/")


def check_cluster(driver, profile):
    cloud = profile.customer_cloud
    if cloud:
        try:
            observed = cluster_binding(
                driver, profile, cloud.workspace, cloud.provider, cloud.account
            )
        except (AttributeError, KeyError, TypeError, ValueError, ClusterError):
            raise ClusterError("Could not verify the customer cluster and GPU pools") from None
        if observed != cloud:
            raise ClusterError("Customer namespace or storage changed. Review the connection.")


def verify_data_target(settings, profile):
    """Recheck the bound destination before saving rows or staging any training file."""
    if not profile.customer_cloud or profile.compute.backend != "kubernetes":
        return
    if (
        settings.context != profile.compute.context
        or not settings.network_policy_verified
        or not settings.apply_enabled
    ):
        raise Conflict("Check the customer cluster context and isolation before continuing")
    try:
        check_cluster(Kubernetes(settings), profile)
    except ClusterError:
        raise Conflict("Customer cluster verification failed. Review the connection.") from None
