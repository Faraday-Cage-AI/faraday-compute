"""Create one tenant-bound operator profile using read-only provider checks."""

from types import SimpleNamespace

from botocore.exceptions import BotoCoreError, ClientError
from pydantic import ValidationError

from .compute_policy import cloud_only
from .customer_compute import CustomerCloud, cluster_binding
from .kubernetes import ClusterError, Kubernetes
from .managed_files import read_file, write_once
from .managed_models import ManagedProfile
from .managed_sagemaker import SageMakerBackend
from .source_data import encode, sha
from .store import Conflict


def connect_profile(settings, path, provider, workspace, tenant, account, output_file):
    try:
        profile = ManagedProfile.model_validate_json(read_file(path.absolute()))
    except (OSError, ValueError, Conflict):
        raise ValueError("Read a valid, reviewed managed profile JSON file") from None
    if profile.customer_cloud:
        raise ValueError("Choose an unbound profile with a new name")
    if tenant != profile.tenant or (workspace != "home" and tenant != workspace):
        raise ValueError("Profile tenant does not match the selected workspace")
    if workspace == "home" and settings.tenant != tenant:
        raise ValueError("Check FARADAY_TENANT for this operator")
    compute = profile.compute
    raw = profile.model_dump(mode="json")
    try:
        if provider == "aws":
            if not compute.aws or (account is not None and account != compute.aws.account_id):
                raise ValueError("Use a SageMaker profile for this account")
            binding = CustomerCloud(
                workspace=workspace, provider=provider, account=compute.aws.account_id
            )
        else:
            if cloud_only():
                raise ValueError(
                    "This operator only allows SageMaker. Choose a Kubernetes operator."
                )
            if compute.backend != "kubernetes" or settings.context != compute.context:
                raise ValueError("Match FARADAY_KUBE_CONTEXT to a reviewed Kubernetes profile")
            if not (settings.network_policy_verified and compute.network_policy_verified):
                raise ValueError("Verify network isolation on the operator and in the profile")
            if provider in ("azure", "gcp") and not account:
                raise ValueError("Supply --account with your subscription or project ID")
            binding = cluster_binding(Kubernetes(settings), profile, workspace, provider, account)
        bound = ManagedProfile.model_validate({**raw, "customer_cloud": binding})
        if compute.aws:
            backend = SageMakerBackend(SimpleNamespace(profile=bound, settings=settings))
            backend.verify_destination()
    except (Conflict, BotoCoreError, ClientError, OSError):
        raise ValueError(
            "Verify your AWS workload role, bucket owner, encryption and region"
        ) from None
    except (ClusterError, KeyError, TypeError, ValidationError):
        raise ValueError("Verify the workspace, namespace, volume and cloud account") from None
    body = encode(bound.model_dump(mode="json"))
    try:
        write_once(output_file.absolute(), body)
    except (OSError, Conflict, ValueError):
        raise ValueError("Choose a new private output path for the connection") from None
    return {
        "status": "checked",
        "customer_compute": binding.summary(),
        "profile_sha256": sha(body),
        "next": "Mount read-only as FARADAY_MANAGED_PROFILE and restart the dedicated operator.",
    }
