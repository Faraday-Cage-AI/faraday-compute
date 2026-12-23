"""Create one tenant-bound operator profile using read-only provider checks."""

import json
import re
from types import SimpleNamespace

from botocore.exceptions import BotoCoreError, ClientError
from pydantic import ValidationError

from .compute_policy import cloud_only
from .connectors import strict_json
from .customer_compute import (
    SCOPE,
    CustomerCloud,
    Workspace,
    check_cluster,
    cluster_binding,
    destination_checks,
)
from .kubernetes import ClusterError, Kubernetes
from .managed_files import model_file_status, read_file, write_once
from .managed_models import ManagedProfile
from .managed_sagemaker import SageMakerBackend
from .managed_sagemaker_models import reviewed_rates
from .source_data import encode, sha
from .store import Conflict, now


def _profile_document(path):
    try:
        data = strict_json(read_file(path.absolute()).decode("utf-8"))
        # Free-text fields such as the license and approval reference also need
        # to be filled. Never echo unknown JSON keys or customer values.
        pending = b'"REPLACE_' in encode(data)
    except (OSError, ValueError, Conflict, RecursionError):
        raise ValueError("Check the profile path and JSON, including duplicate keys") from None
    if pending:
        # Only show known section names, never field values or unknown input keys.
        sections = sorted(
            key
            for key in ManagedProfile.model_fields
            if isinstance(data, dict) and key in data and b'"REPLACE_' in encode(data[key])
        )
        where = ", ".join(sections) or "profile.json"
        raise ValueError(f"Fill in every REPLACE_ value before connecting. Check {where}")
    try:
        if isinstance(data, dict) and "setup_destination" in data:
            destination = data.pop("setup_destination")
            if not isinstance(destination, dict):
                raise ValueError("Recreate the guided profile for this destination.")
        else:
            destination = None
        return ManagedProfile.model_validate(data), destination
    except ValidationError as exc:
        fields = {
            str(loc[0])
            for error in exc.errors(include_input=False)
            if (loc := error["loc"]) and loc[0] in ManagedProfile.model_fields
        }
        section = ", ".join(sorted(fields)) or "profile settings"
        raise ValueError(f"Check {section} against the managed profile format") from None


def reviewed_profile(path):
    return _profile_document(path)[0]


def setup_destination(profile, provider, workspace, account):
    """Bind a guided file to the choices reviewed offline, before probing any provider."""
    return {
        "provider": provider,
        "workspace": workspace,
        "account": profile.compute.aws.account_id if profile.compute.aws else account,
        "profile_sha256": sha(encode(profile.model_dump(mode="json"))),
    }


def pricing(compute, *, required=False):
    """Use the same local rate validation as startup, without disclosing operator data."""
    if not compute.aws:
        return {"basis": "cluster_rate", "hourly_usd": str(compute.full_hourly_usd)}
    try:
        rates = reviewed_rates(compute)
    except (OSError, ValueError, RecursionError, OverflowError):
        raise ValueError(
            "Check FARADAY_SAGEMAKER_RATES. Use a readable JSON file with the profile region, "
            "review date and both price tables. Match the approved pool and hourly ceiling."
        ) from None
    if not rates:
        if required:
            raise ValueError("Set FARADAY_SAGEMAKER_RATES to the reviewed price file")
        return {"basis": "unpriced"}
    return {
        "basis": "reviewed_rates",
        "instances": len(compute.aws.instance_types),
        "reviewed_on": rates["reviewed_on"],
    }


def check_prices(path, template):
    """Create an incomplete price sheet, or check the operator's configured one offline."""
    compute = reviewed_profile(path).compute
    if not compute.aws:
        raise ValueError("Use a SageMaker profile. Clusters use the profile hourly rate.")
    if template is None:
        return pricing(compute, required=True)
    table = {instance: "REPLACE_USD_PER_HOUR" for instance in compute.aws.instance_types}
    document = {
        "region": compute.aws.region,
        "reviewed_on": "REPLACE_YYYY-MM-DD",
        "training": table,
        "serving": table,
    }
    try:
        write_once(template.absolute(), (json.dumps(document, indent=2) + "\n").encode())
    except (OSError, Conflict, ValueError):
        raise ValueError("Choose a new private output path for the price template") from None
    return {
        "status": "template",
        "instances": len(table),
        "next": "Fill in the review date and both USD rates per GPU instance before credits.",
    }


def profile_for_destination(
    path,
    provider,
    workspace,
    tenant,
    account,
    *,
    project=None,
    reviewed_sft=False,
    reviewed_dpo=False,
):
    """Validate the file and requested placement before any operator or provider access."""
    profile, destination = _profile_document(path)
    if (profile.reviewed_sft_only, profile.reviewed_dpo) != (reviewed_sft, reviewed_dpo):
        raise ValueError("Company data policy mismatch. Check --reviewed-sft or --reviewed-dpo.")
    if destination is not None and destination != setup_destination(
        profile, provider, workspace, account
    ):
        raise ValueError("Guided profile or destination changed. Recreate it with init-profile.")
    return validate_destination(profile, provider, workspace, tenant, account, project=project)


def validate_destination(profile, provider, workspace, tenant, account, *, project=None):
    """Share the same destination checks for generated and manually edited profiles."""
    if profile.customer_cloud:
        raise ValueError("Choose an unbound profile with a new name")
    if not re.fullmatch(Workspace, workspace):
        raise ValueError("Choose Home or an existing workspace ID")
    if tenant != profile.tenant or (workspace != "home" and tenant != workspace):
        raise ValueError("Profile tenant does not match the selected workspace")
    if project is not None and profile.project != project:
        raise ValueError("Profile project does not match the saved data project")
    compute = profile.compute
    if provider == "aws":
        if not compute.aws or (account is not None and account != compute.aws.account_id):
            raise ValueError("Use a SageMaker profile for this account")
    else:
        if compute.backend != "kubernetes":
            raise ValueError("Use a Kubernetes profile for this destination")
        if provider == "kubernetes":
            if account is not None:
                raise ValueError("Omit --account for private Kubernetes")
        elif provider not in ("azure", "gcp") or not re.fullmatch(SCOPE[provider], account or ""):
            if provider == "azure":
                raise ValueError("Use --account with the lowercase Azure subscription UUID")
            raise ValueError("Use --account with the Google Cloud project ID")
        if not compute.network_policy_verified:
            raise ValueError(
                "Verify cluster isolation before confirming compute.network_policy_verified "
                "in the profile and FARADAY_NETWORK_POLICY_VERIFIED on the operator"
            )
    return profile


def check_local_profile(
    path,
    provider,
    workspace,
    tenant,
    account,
    *,
    project=None,
    reviewed_sft=False,
    reviewed_dpo=False,
):
    """Offline file review only. No tokens, rate files, cloud clients or database."""
    profile = profile_for_destination(
        path,
        provider,
        workspace,
        tenant,
        account,
        project=project,
        reviewed_sft=reviewed_sft,
        reviewed_dpo=reviewed_dpo,
    )
    return {
        "status": "profile_checked",
        **({"reviewed_sft_only": True} if reviewed_sft else {}),
        **({"reviewed_dpo": True} if reviewed_dpo else {}),
        "provider": provider,
        "workspace": workspace,
        "model_count": len(profile.models),
        "provider_checked": False,
        "profile_written": False,
        "next": (
            "Run the connection command on the operator to check AWS identity and storage."
            if provider == "aws"
            else "Match FARADAY_KUBE_CONTEXT and verify operator isolation before connecting."
        ),
    }


def check_binding(settings, profile, workspace, profile_sha256):
    bound = profile.customer_cloud
    if (
        not bound
        or workspace != bound.workspace
        or (workspace == "home" and profile.tenant != settings.tenant)
        or profile_sha256 != sha(encode(profile.model_dump(mode="json")))
    ):
        raise Conflict("Refresh the customer compute profile for this workspace.")
    if bound.provider != "aws" and cloud_only():
        raise Conflict("This operator only allows SageMaker. Use the dedicated cluster operator.")
    return bound


def verify_connection(
    settings, profile, workspace, profile_sha256, *, backend=None, model=None, gpu_quotas=False
):
    """Read the bound identity and storage again without starting or changing a worker."""
    bound = check_binding(settings, profile, workspace, profile_sha256)
    if gpu_quotas and bound.provider != "aws":
        raise Conflict("SageMaker quotas require a customer AWS profile.")
    selected = None
    if model is not None:
        selected = next((m for m in profile.models if m.name == model), None)
        if not selected:
            raise Conflict("Choose a model registered on this compute profile.")
    try:
        if bound.provider == "aws":
            if backend is None:
                backend = SageMakerBackend(SimpleNamespace(profile=profile, settings=settings))
            # preflight() also clears active shutdown checks. Never call it for inspection.
            backend.verify_destination()
        else:
            if settings.context != profile.compute.context or not settings.network_policy_verified:
                raise Conflict("Cluster settings changed")
            check_cluster(Kubernetes(settings), profile)
    except (
        BotoCoreError,
        ClientError,
        OSError,
        ClusterError,
        ValueError,
        KeyError,
        TypeError,
        AttributeError,
    ):
        # Provider errors can contain credentials, account IDs, bucket names or cluster details.
        if bound.provider == "aws":
            raise Conflict(
                "Check the AWS workload role, bucket owner, region and storage protection."
            ) from None
        raise Conflict(
            "Could not verify the customer cluster, namespace, shared volume or pool accounts."
        ) from None
    result = {
        "status": "verified",
        "checked_at": now(),
        "profile_sha256": profile_sha256,
        "customer_compute": bound.summary(),
        "project": profile.project,
        "checks": destination_checks(bound.provider),
    }
    if gpu_quotas:
        from .managed_quotas import gpu_limits

        result["gpu_quotas"] = gpu_limits(backend)
    if selected:
        status = model_file_status(
            profile.compute.shared_root / "models" / selected.sha256,
            aws=bound.provider == "aws",
            reward_sha256=selected.reward_sha256,
        )
        result["model_files"] = {"model": selected.name, "status": status}
        if status != "present":
            result["status"] = "model_unavailable"
    return result


def install_snapshot(settings, profile, workspace, pin, model, source):
    """Operator-local only. Never accept a source path or model bytes over HTTP."""
    from .managed_files import require_model_files
    from .model_snapshot import inspect_model, plain_path
    from .training_inputs import copy_tree, separate

    receipt = verify_connection(settings, profile, workspace, pin, model=model)
    selected = next(m for m in profile.models if m.name == model)
    compute = profile.compute
    try:
        root = plain_path(compute.shared_root)
        if not root.is_dir():
            raise Conflict("Mount the operator's shared storage before installing the model.")
        target = plain_path(root / "models" / selected.sha256)
        source = plain_path(source)
        separate([source, target])
        if target.exists():
            # Never repair in place or require a second copy of a valid installed snapshot.
            try:
                require_model_files(
                    target,
                    aws=bool(compute.aws),
                    role="installed",
                    reward_sha256=selected.reward_sha256,
                )
                checked = inspect_model(target, selected.sha256)
            except (OSError, ValueError):
                raise Conflict(
                    "Existing model files do not match. Have the operator review the installation. "
                    "Nothing was overwritten."
                ) from None
            action = "reused"
        else:
            require_model_files(
                source, aws=bool(compute.aws), role="source", reward_sha256=selected.reward_sha256
            )
            checked = inspect_model(source, selected.sha256)
            action = copy_tree(source, target, selected.sha256, inspect_model)
    except Conflict:
        raise
    except (OSError, ValueError, RecursionError):
        raise Conflict(
            "Check the model digest, local files and shared mount. No model was published."
        ) from None
    return {
        "status": action,
        "workspace": workspace,
        "customer_compute": receipt["customer_compute"],
        "project": profile.project,
        "profile_sha256": pin,
        "model": model,
        "sha256": selected.sha256,
        "bytes": checked["bytes"],
        "files": checked["file_count"],
    }


def connect_profile(
    settings,
    path,
    provider,
    workspace,
    tenant,
    account,
    output_file,
    *,
    project=None,
    reviewed_sft=False,
    reviewed_dpo=False,
):
    profile = profile_for_destination(
        path,
        provider,
        workspace,
        tenant,
        account,
        project=project,
        reviewed_sft=reviewed_sft,
        reviewed_dpo=reviewed_dpo,
    )
    if workspace == "home" and settings.tenant != tenant:
        raise ValueError("Check FARADAY_TENANT for this operator")
    compute = profile.compute
    raw = profile.model_dump(mode="json")
    try:
        if provider == "aws":
            binding = CustomerCloud(
                workspace=workspace, provider=provider, account=compute.aws.account_id
            )
        else:
            if cloud_only():
                raise ValueError(
                    "This operator only allows SageMaker. Choose a Kubernetes operator."
                )
            if settings.context != compute.context:
                raise ValueError("Match FARADAY_KUBE_CONTEXT to a reviewed Kubernetes profile")
            if not settings.network_policy_verified:
                raise ValueError(
                    "Verify operator isolation before setting FARADAY_NETWORK_POLICY_VERIFIED"
                )
            binding = cluster_binding(Kubernetes(settings), profile, workspace, provider, account)
        bound = ManagedProfile.model_validate({**raw, "customer_cloud": binding})
        costs = pricing(compute)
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
        **({"reviewed_sft_only": True} if reviewed_sft else {}),
        **({"reviewed_dpo": True} if reviewed_dpo else {}),
        "pricing": costs,
        "customer_compute": binding.summary(),
        "profile_sha256": sha(body),
        "next": (
            "Mount read-only as FARADAY_MANAGED_PROFILE. On a new operator, restart with "
            "FARADAY_APPLY_ENABLED=false and select Verify connection in Training."
        ),
    }
