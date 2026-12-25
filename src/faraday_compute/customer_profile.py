"""Prepare a first customer-owned compute profile privately on the operator.

Per Datta's Dec 21, 2026 product brief after the 15:13 ET engineering call,
use the team's provider account. Only connect verifies a live destination.
"""

import json
import re
from decimal import Decimal
from pathlib import Path
from typing import get_args

import typer
from pydantic import TypeAdapter, ValidationError

from .customer_compute import SCOPE, Provider, Workspace
from .customer_connect import setup_destination, validate_destination
from .learning_models import Name
from .managed_compute_budget import minimum_text_compute, stage_amounts
from .managed_files import require_model_files, write_once
from .managed_models import ManagedCompute, ManagedProfile
from .managed_sagemaker_models import MAX_PLACEMENTS, SageMakerCompute, SageMakerInstance
from .model_snapshot import inspect_model, plain_path
from .models import Image, KubeName, Slug
from .trace_redaction import redact


def note(message):
    typer.echo(message, err=True)


def prompt(label, default=None):
    # Keep stdin and human prompts out of the JSON result, including in pipes.
    suffix = f" [{default}]" if default is not None else ""
    typer.echo(f"{label}{suffix}: ", err=True, nl=False)
    try:
        return input().strip() or default or ""
    except EOFError:
        raise typer.Abort() from None


def confirm(question):
    return prompt(question + " [y/N]").casefold() in {"y", "yes"}


def clean(value):
    return (
        0 < len(value) <= 1000
        and value.isprintable()
        and not value.startswith("REPLACE_")
        and not redact(value)[1]
    )


def ask(label, parse=str, *, default=None, hint="Check the value and try again."):
    """Retry only the invalid field. Keep paths, roles and raw validation errors local."""
    while True:
        value = prompt(label, default)
        if not clean(value):
            note("Use a single value without placeholders or credentials.")
            continue
        try:
            return parse(value)
        except (ValueError, OSError):
            note(hint)


def name(label, default=None):
    return ask(
        label,
        TypeAdapter(Name).validate_python,
        default=default,
        hint="Use up to 63 lowercase letters, digits or hyphens. Start with a letter.",
    )


def amount(label, *, limit, default=None, zero=False):
    def parse(value):
        if not re.fullmatch(r"[0-9]{1,10}(?:\.[0-9]{1,6})?", value):
            raise ValueError
        number = Decimal(value)
        if number > limit or (not zero and not number):
            raise ValueError
        return number

    lower = "zero or more" if zero else "more than zero"
    return ask(
        label,
        parse,
        default=default,
        hint=f"Enter USD as a number, {lower} and at most {limit}, with up to six decimal places.",
    )


def aws_placement(account):
    def registry(value):
        TypeAdapter(Image).validate_python(value)
        match = re.match(r"([0-9]{12})\.dkr\.ecr\.([a-z]{2}-[a-z]+-[0-9])\.amazonaws\.com/", value)
        if not match or (account and match[1] != account):
            raise ValueError
        return match[1], match[2], value

    owner, region, worker = ask(
        "SageMaker training image URI with digest",
        registry,
        hint="Use a private ECR training image in the approved account ending with @sha256:…",
    )
    note(f"From the image · AWS ending in {owner[-4:]} · {region}")

    def serving(value):
        if registry(value)[:2] != (owner, region):
            raise ValueError
        return value

    image = ask(
        "Serving image URI with digest",
        serving,
        hint="Use a pinned ECR image from the same account and region.",
    )
    prefix = f"arn:aws:iam::{owner}:role/"
    seen = set()

    def role(value):
        path = value.removeprefix(prefix)
        short = path.split("/")[-1].lower()
        if (
            not re.fullmatch(r"[\w+=,.@-]+(?:/[\w+=,.@-]+)*", path, flags=re.ASCII)
            or len(short) > 64
            or short in seen
        ):
            raise ValueError
        seen.add(short)
        return prefix + path

    roles = {
        key + "_role_arn": ask(
            key.capitalize() + " role name or ARN",
            role,
            hint="Use a distinct role from the same AWS account.",
        )
        for key in ("workload", "execution", "cleanup")
    }
    bucket = ask(
        "Private S3 bucket",
        TypeAdapter(SageMakerCompute.model_fields["bucket"].rebuild_annotation()).validate_python,
        hint="Use the bucket name only, with lowercase letters, numbers and hyphens.",
    )
    folder = ask(
        "Dedicated S3 prefix",
        TypeAdapter(SageMakerCompute.model_fields["prefix"].rebuild_annotation()).validate_python,
        default="faraday",
        hint="Use a lowercase prefix of 2 to 20 letters, digits or hyphens.",
    )
    allowed = get_args(SageMakerInstance)
    note(f"One GPU. Choose up to {MAX_PLACEMENTS} sizes from " + ", ".join(allowed))

    def types(value):
        choices = [item.strip() for item in value.split(",")]
        if (
            len(choices) > MAX_PLACEMENTS
            or len(set(choices)) != len(choices)
            or any(item not in allowed for item in choices)
        ):
            raise ValueError
        return choices

    instances = ask(
        "Approved instance types, in order",
        types,
        hint=f"Separate up to {MAX_PLACEMENTS} distinct types with commas.",
    )
    return {
        "backend": "aws-sagemaker",
        "worker_image": worker,
        "aws": {
            "account_id": owner,
            "region": region,
            **roles,
            "bucket": bucket,
            "prefix": folder,
            "serving_image": image,
            "instance_types": instances,
            "synthetic_only": True,
        },
    }


def cluster_placement():
    def namespace(value):
        if value == "default" or value.startswith("kube-"):
            raise ValueError
        return kube(value)

    kube = TypeAdapter(KubeName).validate_python
    context = ask(
        "Kubernetes context",
        TypeAdapter(ManagedCompute.model_fields["context"].rebuild_annotation()).validate_python,
    )
    ns = ask("Worker namespace", namespace, hint="Use a dedicated worker namespace.")
    claim = ask("Shared volume claim", kube)
    controller = ask("Operator namespace", namespace)
    app = ask("Operator pod label (value of app)", kube)
    train = ask("Training pool label", kube, default="training")
    serve = ask("Inference pool label", kube, default="inference")
    image = ask(
        "GPU worker image with digest",
        TypeAdapter(Image).validate_python,
        hint="Use a qualified worker image ending with @sha256:…",
    )
    if not confirm("Have you verified network isolation on this cluster?"):
        raise ValueError("Verify isolation before creating a cluster profile. No file saved.")
    return {
        "backend": "kubernetes",
        "context": context,
        "namespace": ns,
        "volume_claim": claim,
        "controller_namespace": controller,
        "controller_selector": {"app": app},
        "training_pool": train,
        "inference_pool": serve,
        "network_policy_verified": True,
        "worker_image": image,
    }


def init_profile(
    provider, workspace, tenant, account, project, out, *, reviewed_sft=False, reviewed_dpo=False
):
    if reviewed_dpo and (reviewed_sft or provider != "aws"):
        raise ValueError("Use --reviewed-dpo alone with --provider aws.")
    try:
        path = plain_path(out)
        if path.exists() or not path.parent.is_dir():
            raise ValueError
    except (OSError, RuntimeError, ValueError):
        raise ValueError(
            "Choose a new profile path in an existing directory. No files changed."
        ) from None
    try:
        if provider not in get_args(Provider) or not re.fullmatch(Workspace, workspace):
            raise ValueError
        TypeAdapter(Slug).validate_python(tenant)
        if not clean(tenant) or (workspace != "home" and workspace != tenant):
            raise ValueError
        if project is not None:
            TypeAdapter(Name).validate_python(project)
            if not clean(project):
                raise ValueError
        if provider == "kubernetes":
            if account is not None:
                raise ValueError
        elif provider != "aws" or account is not None:
            if not clean(account or "") or not re.fullmatch(SCOPE[provider], account or ""):
                raise ValueError
    except ValueError:
        raise ValueError(
            "Check the workspace, tenant, project and account for this provider."
        ) from None

    reviewed = reviewed_sft or reviewed_dpo
    policy = (
        "Reviewed company examples and synthetic data" if reviewed else "Synthetic examples only"
    )
    methods = "LoRA SFT and DPO" if reviewed_dpo else "LoRA SFT"
    note(f"Offline setup · One GPU · {methods} · {policy}")
    note("Use approved local files and infrastructure. Do not enter credentials.")
    project = project or name("Project", "workspace")
    if reviewed:
        note(f"Workspace {workspace} · Project {project} · {provider}")
        examples = (
            "prompts, chosen replies and rejected replies"
            if reviewed_dpo
            else "prompts and answers"
        )
        note(f"Allow approved {examples} for training and evaluation. Review each upload.")
        if not confirm("Has your team approved this project and data path for company examples?"):
            raise ValueError("Company data needs operator approval. No profile saved.")
    profile_name = name("New compute profile name")
    budget = name("Inference budget name", project[:54] + "-requests")
    placement = aws_placement(account) if provider == "aws" else cluster_placement()
    if reviewed_dpo:
        placement["aws"].update(synthetic_only=False, customer_preferences=True)
    elif reviewed_sft:
        if provider == "aws":
            placement["aws"].update(synthetic_only=False, customer_sft_only=True)
        else:
            placement["kubernetes_customer_uploads"] = True

    def mount(value):
        p = Path(value)
        if not p.is_absolute() or ".." in p.parts or p == p.parent:
            raise ValueError
        return str(p)

    root = ask(
        "Absolute artifact mount on the operator",
        mount,
        hint="Use an absolute directory separate from operator state.",
    )
    model = name("Model name")

    def snapshot(value):
        try:
            source = plain_path(Path(value))
        except RuntimeError:
            raise ValueError from None
        if path.is_relative_to(source):
            raise ValueError
        require_model_files(source, aws=provider == "aws", role="source")
        note("Checking local model files and calculating SHA-256…")
        return inspect_model(source)

    verified = ask(
        "Local model directory",
        snapshot,
        hint="Use a complete snapshot without symlinks. Save the profile outside it.",
    )
    digest = verified["sha256"]
    note(f"Model SHA-256 · {digest}")
    if provider == "aws":
        from .model_capacity import GIB, snapshot_capacity

        plan = snapshot_capacity(verified)
        storage = plan["storage"]
        placement["aws"].update(storage)
        note(
            f"Storage · {storage['volume_gib']} GiB volume · "
            f"{storage['max_artifact_bytes'] // GIB} GiB archive limit"
        )
        if not set(placement["aws"]["instance_types"]) <= set(plan["candidate_instances"]):
            note(
                f"Estimated {plan['estimated_device_gib']} GiB per GPU. "
                "Some placements may be too small. Review with faraday managed size-model."
            )
        note(plan["basis"])
    license_ref = ask("Model license reference")
    rate = amount("Maximum hourly USD before credits", limit=1_000_000_000)
    overhead = amount("Other USD per run", limit=1_000_000_000, default="0", zero=True)
    price_ref = ask("Rate source")
    cleanup = SageMakerCompute.model_fields["cleanup_seconds"].default if provider == "aws" else 0
    pricing = dict(rate=rate, overhead=overhead, cleanup=cleanup)
    default_hold = sum(stage_amounts(900, 900, **pricing).values())
    minimum = minimum_text_compute(**pricing)
    note(f"Default compute hold · ${default_hold:.6f} · 15 minutes each for training and serving")
    note(f"Includes {cleanup} seconds for cleanup per stage. Requests and storage are separate.")
    cap = amount("Approved compute limit in USD", limit=1_000_000)
    if cap < minimum:
        note(f"No guided text run fits. The smallest compute hold is ${minimum:.6f}.")
    elif cap < default_hold:
        note("The default hold exceeds the limit. Review a shorter run before approval.")
    approval = ask(
        "Approval reference for compute and company data" if reviewed else "Approval reference"
    )

    data = {
        "name": profile_name,
        "tenant": tenant,
        "project": project,
        "compute": {
            **placement,
            "shared_root": root,
            "gpu_count": 1,
            "full_hourly_usd": str(rate),
            "per_run_overhead_usd": str(overhead),
            "price_ref": price_ref,
        },
        "models": [
            {
                "name": model,
                "sha256": digest,
                "license_ref": license_ref,
                "methods": ["sft", "dpo"] if reviewed_dpo else ["sft"],
            }
        ],
        "inference_budget": budget,
        "max_reserved_usd": str(cap),
        "max_active_runs": 1,
        "approval_ref": approval,
        **({"reviewed_sft_only": True} if reviewed_sft else {}),
        **({"reviewed_dpo": True} if reviewed_dpo else {}),
    }
    try:
        profile = ManagedProfile.model_validate(data)
    except ValidationError:
        raise ValueError("Check the model and compute settings. No file saved.") from None
    validate_destination(profile, provider, workspace, tenant, account, project=project)
    data["setup_destination"] = setup_destination(profile, provider, workspace, account)
    payer = data["setup_destination"]["account"]
    scope = f"ending in {payer[-4:]}" if payer else "private cluster"
    note(f"{provider} {scope} · {workspace} / {project} · {model} · ${cap} compute limit")
    if reviewed:
        flag = "--reviewed-dpo" if reviewed_dpo else "--reviewed-sft"
        note(f"Reviewed company examples for {methods}. Keep {flag} on both connection commands.")
    if not confirm("Save the private profile for review?"):
        raise ValueError("Cancelled. No profile saved.")
    try:
        write_once(path, (json.dumps(data, indent=2) + "\n").encode())
    except (OSError, ValueError):
        raise ValueError(
            "Choose a new private output path. Existing files stay unchanged."
        ) from None
    return {
        "status": "profile_created",
        "reviewed_sft_only": reviewed_sft,
        **({"reviewed_dpo": True} if reviewed_dpo else {}),
        "workspace": workspace,
        "provider": provider,
        "default_compute_hold_usd": f"{default_hold:.6f}",
        "minimum_compute_hold_usd": f"{minimum:.6f}",
        "provider_checked": False,
        "next": "Review the file, then use Connect operator in Training. No GPU started.",
    }
