"""Host-side inspection and explicit compute charge reconciliation."""

from dataclasses import replace
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Annotated, Literal
from uuid import UUID

import typer
import yaml

from . import compute_holds, request_holds, workspace_budget, workspace_storage
from .checkpoint_comparison import compare_base, compare_many, compare_models
from .cli_support import handled, output
from .config import Settings
from .customer_compute import Provider
from .managed_models import ManagedProfile
from .managed_readiness import check_managed_aws
from .managed_runs import ManagedRuns
from .managed_setup import ManagedAWSSetup, prepare_managed_aws
from .managed_store import ManagedStore
from .model_inventory import ModelFilters, ModelInventory
from .store import Store

managed = typer.Typer(help="Prepare managed compute, inspect runs and reconcile verified charges.")


@managed.command("rates")
@handled
def rates(
    profile: Path,
    template: Annotated[
        Path | None, typer.Option(help="Write a blank price file for the approved instances.")
    ] = None,
):
    """Check FARADAY_SAGEMAKER_RATES against the profile offline or create a template."""
    from .customer_connect import check_prices

    output(check_prices(profile, template))


@managed.command("init-profile")
@handled
def init_profile(
    provider: Annotated[Provider, typer.Option()],
    workspace: Annotated[str, typer.Option()],
    tenant: Annotated[str, typer.Option()],
    project: Annotated[
        str | None, typer.Option(help="Project containing the approved data.")
    ] = None,
    account: Annotated[
        str | None, typer.Option(help="Azure subscription or Google project ID.")
    ] = None,
    out: Annotated[Path, typer.Option(help="New private file to review.")] = Path("profile.json"),
    reviewed_sft: Annotated[
        bool,
        typer.Option(
            "--reviewed-sft", help="Request approval for reviewed company prompts and answers."
        ),
    ] = False,
    reviewed_dpo: Annotated[
        bool,
        typer.Option(
            "--reviewed-dpo",
            help="Require operator approval for reviewed SFT and DPO examples on AWS.",
        ),
    ] = False,
):
    """Build a training profile offline. Defaults to synthetic examples only."""
    from .customer_profile import init_profile as create

    output(
        create(
            provider,
            workspace,
            tenant,
            account,
            project,
            out,
            reviewed_sft=reviewed_sft,
            reviewed_dpo=reviewed_dpo,
        )
    )


@managed.command("connect")
@handled
def connect(
    profile: Path,
    provider: Annotated[Provider, typer.Option()],
    workspace: Annotated[str, typer.Option()],
    tenant: Annotated[str, typer.Option()],
    output_file: Annotated[Path | None, typer.Option("--out")] = None,
    reviewed_sft: Annotated[
        bool,
        typer.Option(
            "--reviewed-sft", help="Require the reviewed company SFT profile selected during setup."
        ),
    ] = False,
    reviewed_dpo: Annotated[
        bool,
        typer.Option(
            "--reviewed-dpo",
            help="Require the reviewed AWS SFT and DPO profile selected during setup.",
        ),
    ] = False,
    check_local: Annotated[
        bool,
        typer.Option(
            "--check-local",
            help="Check the file and placement offline without writing a connection.",
        ),
    ] = False,
    account: Annotated[
        str | None, typer.Option(help="Azure subscription ID or Google Cloud project ID")
    ] = None,
    project: Annotated[
        str | None, typer.Option(help="Require the existing dataset project.")
    ] = None,
):
    """Check the file locally or verify the cloud and write a private profile with --out."""
    from .customer_connect import check_local_profile, connect_profile

    if check_local == (output_file is not None):
        raise ValueError("Choose either --check-local or --out ./customer.json")
    if check_local:
        output(
            check_local_profile(
                profile,
                provider,
                workspace,
                tenant,
                account,
                project=project,
                reviewed_sft=reviewed_sft,
                reviewed_dpo=reviewed_dpo,
            )
        )
        return
    output(
        connect_profile(
            Settings.from_env(),
            profile,
            provider,
            workspace,
            tenant,
            account,
            output_file,
            project=project,
            reviewed_sft=reviewed_sft,
            reviewed_dpo=reviewed_dpo,
        )
    )


def _operator_ledger():
    """Resolve the mounted profile before opening any workspace ledger or artifacts."""
    from .compute_policy import CLOUD_REQUIRED, cloud_only
    from .db import workspace_schema
    from .managed_files import read_file

    settings = Settings.from_env()
    if not settings.managed_profile:
        return settings, None
    try:
        profile = ManagedProfile.model_validate_json(read_file(settings.managed_profile))
    except (ValueError, OSError):
        raise ValueError("Check the connected operator profile and its file permissions") from None
    if cloud_only() and profile.compute.backend != "aws-sagemaker":
        raise ValueError(CLOUD_REQUIRED)
    if profile.requires_reviewed_connection and not profile.customer_cloud:
        raise ValueError("Connect the reviewed company profile before checking the budget")
    space = profile.customer_cloud.workspace if profile.customer_cloud else "home"
    schema = workspace_schema(space)
    if space == "home":
        if settings.tenant != profile.tenant or settings.database_schema.startswith("ws_"):
            raise ValueError("Managed compute profile must belong to this workspace")
        return settings, profile
    if settings.database_schema == "home":
        # Match the API's child layout only when starting from the root.
        directory = settings.data_dir / "workspaces" / space
        if directory.parent.is_symlink() or directory.is_symlink():
            raise ValueError("Workspace storage must use a dedicated directory")
        settings = replace(
            settings, tenant=profile.tenant, database_schema=schema, data_dir=directory
        )
    elif settings.database_schema != schema or settings.tenant != profile.tenant:
        raise ValueError("The operator and database target different workspaces")
    return settings, profile


@managed.command("training-minimum")
@handled
def training_minimum():
    """Read GPU and monthly limits for a new text run on this operator. No reservations."""
    from .managed_sagemaker_models import reviewed_rates

    settings, profile = _operator_ledger()
    if not profile:
        raise ValueError("Set FARADAY_MANAGED_PROFILE to the operator's connected profile")
    space = profile.customer_cloud.workspace if profile.customer_cloud else "home"
    store = Store(settings, read_only=True)
    journal = ManagedStore(store, profile.tenant)
    with store.connection() as db:
        db.execute("BEGIN")
        result = journal.text_minimum(db, profile, rates=reviewed_rates(profile.compute))
        if not result:
            raise ValueError("No guided text training on this profile")
        compute = journal.capacity(db, profile)
    output(
        {
            "workspace": space,
            "project": profile.project,
            "profile": profile.name,
            "compute_available_usd": compute["available_usd"],
            **result,
        }
    )


@managed.command("workspace-budget")
@handled
def monthly_budget(
    set_from: Annotated[
        Path | None, typer.Option(help="Apply a reviewed JSON policy with expected_revision.")
    ] = None,
    desired_balance_usd: Annotated[
        str | None,
        typer.Option(help="Preview the monthly cap needed to leave this USD balance. No save."),
    ] = None,
    reset_day: Annotated[
        int | None,
        typer.Option(min=1, max=31, help="Preview a reset day with --desired-balance-usd."),
    ] = None,
    workspace: Annotated[
        str | None, typer.Option(help="Require this workspace, without switching.")
    ] = None,
    profile_sha256: Annotated[
        str | None, typer.Option(help="Require the profile reviewed in Studio.")
    ] = None,
):
    """Check this operator's workspace cap and history. Only --set-from changes the policy."""
    from . import budget_preview
    from .source_data import encode, sha

    if desired_balance_usd is not None and set_from is not None:
        raise ValueError("Preview a balance separately from --set-from.")
    if reset_day is not None and desired_balance_usd is None:
        raise ValueError("Use --reset-day only with --desired-balance-usd.")
    settings, profile = _operator_ledger()
    space = (
        settings.database_schema.replace("_", "-")
        if settings.database_schema.startswith("ws_")
        else "home"
    )
    if workspace is not None and workspace != space:
        raise ValueError("Workspace changed. Check the operator and copy a new budget check.")
    if profile_sha256 is not None and (
        not profile or profile_sha256 != sha(encode(profile.model_dump(mode="json")))
    ):
        raise ValueError("Profile changed. Check the operator and copy a new budget check.")
    store = Store(settings, read_only=set_from is None)
    journal = ManagedStore(store, settings.tenant)
    operator = workspace_budget.OperatorBudget(journal, profile) if profile else None
    if set_from is not None:
        change = workspace_budget.Change.model_validate_json(set_from.read_bytes())
        report = workspace_budget.save(store, change, "local-operator", managed=operator)
    elif desired_balance_usd is not None:
        edit = budget_preview.Edit(desired_balance_usd=desired_balance_usd, reset_day=reset_day)
        current = workspace_budget.read(store, include_projects=True, managed=operator)
        usage = current
        if reset_day is not None and reset_day != current["reset_day"]:
            usage = workspace_budget.preview(store, reset_day, include_projects=True)
        policy, report = budget_preview.calculate(current, usage, edit)
        if report["balance_target"]["change_required"]:
            report["policy"] = budget_preview.reviewed_change(current, policy)
    else:
        report = workspace_budget.read(store, history=True, include_projects=True, managed=operator)
    output({"workspace": space, **report})


@managed.command("workspace-storage")
@handled
def measure_storage(usd_per_gib_month: str | None = None):
    """Measure retained data and private saves on this volume. Excludes model archives."""
    query = workspace_storage.Query(usd_per_gib_month=usd_per_gib_month)
    output(workspace_storage.measure(_operator_ledger()[0], query).model_dump(mode="json"))


@managed.command("compute-holds")
@handled
def held_compute(
    project: str | None = None,
    profile: str | None = None,
    status: Annotated[
        str | None, typer.Option(help="active, needs_cleanup or needs_evidence.")
    ] = None,
    after: Annotated[int, typer.Option(min=0, max=2**53 - 1)] = 0,
    limit: Annotated[int, typer.Option(min=1, max=50)] = 20,
):
    """List compute reservations across profiles without provider details or ledger changes."""
    from .managed_charge_review import review_holds

    filters = compute_holds.Query(
        project=project, profile=profile, status=status, after=after, limit=limit
    )
    output(review_holds(_operator_ledger()[0], page=filters))


@managed.command("request-holds")
@handled
def held_requests(
    project: Annotated[str | None, typer.Option(help="Only this project.")] = None,
    status: Annotated[
        str | None, typer.Option(help="pending, completed, failed or unknown.")
    ] = None,
    after: Annotated[int, typer.Option(min=0, max=2**53 - 1)] = 0,
    limit: Annotated[int, typer.Option(min=1, max=50)] = 20,
):
    """Inspect outstanding inference and evaluation request holds without changing the ledger."""
    filters = request_holds.Query(project=project, status=status, after=after, limit=limit)
    store = Store(_operator_ledger()[0], read_only=True)
    output(request_holds.read(store, filters).model_dump(mode="json"))


def configuration(profile: Path, setup: Path):
    return (
        ManagedProfile.model_validate(yaml.safe_load(profile.read_text())),
        ManagedAWSSetup.model_validate(yaml.safe_load(setup.read_text())),
    )


@managed.command("prepare")
@handled
def prepare(profile: Path, setup: Path, output_dir: Annotated[Path | None, typer.Option()] = None):
    """Render AWS storage, scoped permissions and operator wiring. Never applies or enables it."""
    import json

    bundle = prepare_managed_aws(*configuration(profile, setup))
    if output_dir is not None:
        output_dir.mkdir(mode=0o700)
        for name, content in (
            ("resources.yaml", yaml.safe_dump_all(bundle["resources"], sort_keys=False)),
            ("operator-patch.json", json.dumps(bundle["operator_deployment_patch"], indent=2)),
            ("review.json", json.dumps(bundle, indent=2)),
        ):
            path = output_dir / name
            with path.open("x") as stream:
                stream.write(content + "\n")
            path.chmod(0o600)
        output(
            {
                "output_dir": str(output_dir),
                "digest": bundle["digest"],
                "cluster_changed": False,
                "workload_started": False,
                "next_steps": bundle["next_steps"],
            }
        )
    else:
        output(bundle)


@managed.command("doctor")
@handled
def doctor(profile: Path, setup: Path, verify_models: Annotated[bool, typer.Option()] = False):
    """Read configured storage, identity and scheduling requirements; never starts compute."""
    report = check_managed_aws(
        Settings.from_env(), *configuration(profile, setup), verify_models=verify_models
    )
    output(report)
    if report["blocked"]:
        raise typer.Exit(1)


@managed.command("size-model")
@handled
def size_model(
    source: Path,
    hosting: Annotated[
        bool,
        typer.Option(
            "--hosting",
            help="Estimate hosting from an uncompressed checkpoint, including multi-GPU hosts.",
        ),
    ] = False,
):
    """Check a snapshot and estimate SageMaker storage and GPU fit. No uploads or compute."""
    from .model_capacity import plan_model

    output(plan_model(source, hosting=hosting))


@managed.command("install-model")
@handled
def install_model(
    profile: Path,
    workspace: Annotated[str, typer.Option(help="Workspace from the reviewed connection.")],
    profile_sha256: Annotated[str, typer.Option(help="Digest returned by managed connect.")],
    model: Annotated[str, typer.Option(help="Model name from the reviewed profile.")],
    source: Annotated[Path, typer.Option(help="Approved, local model snapshot directory.")],
):
    """Verify and install a pinned snapshot on the connected operator mount. No GPU."""
    from .customer_connect import install_snapshot, reviewed_profile

    output(
        install_snapshot(
            Settings.from_env(), reviewed_profile(profile), workspace, profile_sha256, model, source
        )
    )


@managed.command("quota-policy")
@handled
def quota_policy(
    profile: Path,
    workspace: Annotated[str, typer.Option(help="Workspace from the saved connection.")],
    profile_sha256: Annotated[str, typer.Option(help="Digest returned by managed connect.")],
):
    """Print the optional AWS quota read policy for local review. No provider calls."""
    from .customer_connect import check_binding, reviewed_profile
    from .managed_quotas import quota_policy as render

    reviewed = reviewed_profile(profile)
    if check_binding(Settings.from_env(), reviewed, workspace, profile_sha256).provider != "aws":
        raise ValueError("SageMaker quotas require a customer AWS profile.")
    output(render(reviewed.compute.aws))


@managed.command("verify-connection")
@handled
def verify_connection(
    profile: Path,
    workspace: Annotated[str, typer.Option(help="Workspace from the saved connection.")],
    profile_sha256: Annotated[str, typer.Option(help="Digest returned by managed connect.")],
    model: Annotated[
        str | None, typer.Option(help="Also check the named model's installed files.")
    ] = None,
    gpu_quotas: Annotated[
        bool, typer.Option("--gpu-quotas", help="Also read the AWS training and endpoint limits.")
    ] = False,
):
    """Recheck the connected account and storage without writing a file or starting compute."""
    from .customer_connect import reviewed_profile
    from .customer_connect import verify_connection as verify

    receipt = verify(
        Settings.from_env(),
        reviewed_profile(profile),
        workspace,
        profile_sha256,
        model=model,
        gpu_quotas=gpu_quotas,
    )
    output(receipt)
    if receipt["status"] != "verified":
        raise typer.Exit(1)


@managed.command("list")
@handled
def listing():
    output(ManagedRuns(_operator_ledger()[0]).list())


@managed.command()
@handled
def show(identifier: UUID):
    output(ManagedRuns(_operator_ledger()[0]).get(identifier.hex))


@managed.command("metrics")
@handled
def metrics(identifier: UUID):
    """Read saved numeric training observations. Never starts or resumes an optimizer."""
    output(ManagedRuns(_operator_ledger()[0]).metrics(identifier.hex))


@managed.command("models")
@handled
def models(
    query: Annotated[str, typer.Option()] = "",
    limit: Annotated[int, typer.Option(min=1, max=100)] = 50,
    before: Annotated[int | None, typer.Option(min=1)] = None,
    dataset_id: Annotated[str | None, typer.Option(help="Exact training dataset ID.")] = None,
    base_model: Annotated[str | None, typer.Option(help="Exact base model name.")] = None,
    method: Annotated[str | None, typer.Option(help="Training method, e.g. sft or dpo.")] = None,
    kind: Annotated[str | None, typer.Option(help="causal-lm or reward-model.")] = None,
    evaluation: Annotated[str | None, typer.Option(help="passed, failed or unscored.")] = None,
    project: Annotated[str | None, typer.Option(help="Exact project name.")] = None,
    owner: Annotated[Literal["operator", "unknown"] | None, typer.Option()] = None,
    lora_rank: Annotated[int | None, typer.Option(min=1, max=128)] = None,
    evidence_kind: Annotated[Literal["synthetic", "customer"] | None, typer.Option()] = None,
    starting_point: Annotated[Literal["base", "checkpoint"] | None, typer.Option()] = None,
):
    """List saved models on this operator host; no active compute is required."""
    output(
        ModelInventory(ManagedRuns(_operator_ledger()[0])).list(
            query=query,
            limit=limit,
            before=before,
            filters=ModelFilters(
                dataset_id=dataset_id,
                base_model=base_model,
                method=method,
                kind=kind,
                evaluation=evaluation,
                project=project,
                owner=owner,
                lora_rank=lora_rank,
                evidence_kind=evidence_kind,
                starting_point=starting_point,
            ),
        )
    )


@managed.command("model")
@handled
def model(identifier: UUID):
    """Inspect a saved model, its evaluation and current inference availability."""
    output(ModelInventory(ManagedRuns(_operator_ledger()[0])).get(identifier.hex))


@managed.command("adapter-review")
@handled
def adapter_review(identifier: UUID):
    """Review synthetic LoRA files, base identity and layer shapes without copying."""
    from .lora_transfer import review_adapter

    output(review_adapter(ManagedRuns(_operator_ledger()[0]), identifier.hex).model_dump())


@managed.command("import-adapter")
@handled
def adapter_import(
    source: Annotated[Path, typer.Option(help="Directory with the two approved PEFT files.")],
    base: Annotated[Path, typer.Option(help="Exact offline base snapshot.")],
    into: Annotated[Path, typer.Option(help="Existing private import directory.")],
    checkpoint_sha256: Annotated[
        str, typer.Option(help="Trusted Studio or MCP checkpoint digest.")
    ],
    approve: Annotated[str | None, typer.Option(help="Exact approval_digest from preview.")] = None,
):
    """Check the files and preview a local import. Only --approve copies the pair."""
    from .lora_import import import_adapter

    output(import_adapter(source, base, into, checkpoint_sha256, approve))


@managed.command("compare-base")
@handled
def base_comparison(identifier: UUID, latest: bool = False):
    """Read the latest base check against this checkpoint. No compute is started."""
    output(compare_base(ManagedRuns(_operator_ledger()[0]), identifier.hex, latest))


@managed.command("compare-models")
@handled
def comparison(
    baseline: UUID,
    candidate: UUID,
    latest: bool = False,
    also: Annotated[
        list[UUID] | None, typer.Option(help="Additional candidate. Repeat up to eight times.")
    ] = None,
):
    """Compare saved scores. Use --latest to include the newest graded rechecks."""
    runs = ManagedRuns(_operator_ledger()[0])
    if also:
        output(
            compare_many(runs, baseline.hex, [candidate.hex, *(item.hex for item in also)], latest)
        )
    else:
        output(compare_models(runs, baseline.hex, candidate.hex, latest))


@managed.command()
@handled
def stop(identifier: UUID):
    """Persist a stop request and disable inference; the API controller cleans up resources."""
    output(ManagedRuns(_operator_ledger()[0]).stop(identifier.hex, "local-operator"))


@managed.command("fund-recheck")
@handled
def fund_recheck(
    identifier: UUID,
    serving_seconds: Annotated[int, typer.Option(min=60, max=86400)],
    expires_at: Annotated[int, typer.Option(help="UTC Unix seconds, at most one hour ahead.")],
    source_profile_sha256: Annotated[
        str | None,
        typer.Option(help="Explicitly bind the original profile after an AWS pool change."),
    ] = None,
    approve: Annotated[str | None, typer.Option(help="Exact reviewed approval SHA-256.")] = None,
):
    """Preview separate funding for one capacity recovery. Never start or release a hold."""
    from .evaluation_funding import fund

    settings, profile = _operator_ledger()
    if not profile:
        raise ValueError("Connect the original AWS compute profile")
    store = Store(settings, read_only=approve is None)
    journal = ManagedStore(store, profile.tenant, backfill_archives=False)
    output(
        fund(
            journal,
            profile,
            identifier.hex,
            serving_seconds,
            expires_at,
            approve,
            source_pin=source_profile_sha256,
        )
    )


@managed.command("review-charges")
@handled
def review_charges(
    profile: Annotated[str | None, typer.Option(help="Exact saved compute profile name.")] = None,
):
    """List open compute reservations for provider review without modifying the journal."""
    from .managed_charge_review import review_holds

    output(review_holds(_operator_ledger()[0], profile))


@managed.command("review-cancellation")
@handled
def review_cancellation_command(
    identifier: UUID,
    stage: Literal["training", "serving"],
    evidence_ref: Annotated[
        str | None, typer.Option(help="Private reference to the final provider no-charge record.")
    ] = None,
    confirm_no_charge: Annotated[
        str | None, typer.Option(help="Reviewed approval_sha256. Records zero for just this stage.")
    ] = None,
):
    """Inspect a pre-dispatch stop. Keep the hold unless separately verified and approved."""
    from .managed_cancellation import review_cancellation

    settings, profile = _operator_ledger()
    output(
        review_cancellation(
            settings,
            identifier.hex,
            stage,
            connected=profile,
            evidence=evidence_ref,
            approval=confirm_no_charge,
        )
    )


@managed.command("aws-billing-batch")
@handled
def aws_billing_batch(
    holds: Annotated[
        list[str], typer.Argument(help="Two to 50 RUN_ID:training or RUN_ID:serving entries.")
    ],
    request: Annotated[Path | None, typer.Option(help="Original private query JSON.")] = None,
    response: Annotated[
        Path | None, typer.Option(help="Matching private Cost Explorer response JSON.")
    ] = None,
):
    """Prepare or review one private query across runs. No AWS calls or ledger writes."""
    from .managed_billing_batch import billing_batch

    output(billing_batch(_operator_ledger()[0], holds, request, response))


@managed.command("aws-billing")
@handled
def aws_billing(
    identifier: UUID,
    stage: Literal["training", "serving", "both"],
    response: Annotated[
        Path | None, typer.Option(help="Review a private Cost Explorer JSON response.")
    ] = None,
):
    """Check one stage or both in a single private query. No AWS calls or ledger writes."""
    from .managed_aws_billing import billing_review

    output(billing_review(_operator_ledger()[0], identifier.hex, stage, response))


@managed.command("settle-aws")
@handled
def settle_aws_command(
    holds: Annotated[
        list[str],
        typer.Argument(help="One to 50 RUN_ID:training or RUN_ID:serving entries in query order."),
    ],
    request: Annotated[Path, typer.Option(help="Original private AWS query JSON.")],
    response: Annotated[Path, typer.Option(help="Matching private Cost Explorer response JSON.")],
    approve_final_charges: Annotated[
        str | None,
        typer.Option(
            help=(
                "Record every stage together. Supply approval_sha256 only after "
                "verifying the final payer evidence and amounts."
            )
        ),
    ] = None,
):
    """Preview charges. Writes only with explicit approval. Never calls AWS."""
    from .aws_settlement import settle_aws

    settings, profile = _operator_ledger()
    output(
        settle_aws(
            settings,
            holds,
            request,
            response,
            approve_final_charges=approve_final_charges,
            connected_profile=profile,
        )
    )


@managed.command("settle-aws-export")
@handled
def settle_export_command(
    holds: Annotated[
        list[str], typer.Argument(help="One to 50 RUN_ID:training or RUN_ID:serving entries.")
    ],
    manifest: Annotated[Path, typer.Option(help="Original AWS CUR 2.0 manifest JSON.")],
    part: Annotated[list[Path], typer.Option(help="Repeat for every original CSV gzip part.")],
    approve_final_charges: Annotated[
        str | None, typer.Option(help="Reviewed approval_sha256 after verifying the final invoice.")
    ] = None,
):
    """Review an invoiced AWS export offline. Write only with explicit approval."""
    from .aws_settlement import settle_export

    settings, profile = _operator_ledger()
    output(
        settle_export(
            settings,
            holds,
            manifest,
            part,
            approve_final_charges=approve_final_charges,
            connected_profile=profile,
        )
    )


@managed.command("reconcile-charge")
@handled
def reconcile_charge(
    identifier: UUID,
    stage: str,
    charge_usd: Annotated[str, typer.Option()],
    evidence_ref: Annotated[str, typer.Option()],
    expected_revision: Annotated[int, typer.Option()],
):
    """Set a measured charge after confirmed cleanup. Estimates never release a hold."""
    service = ManagedRuns(_operator_ledger()[0])
    output(
        service.public(
            service.journal.reconcile(
                identifier.hex,
                stage,
                Decimal(charge_usd),
                evidence_ref,
                expected_revision,
                "local-operator",
            )
        )
    )


@managed.command("recover-upload")
@handled
def recover_upload_command(
    identifier: UUID,
    expected_revision: Annotated[int, typer.Option(min=1)],
    artifact_sha256: Annotated[str, typer.Option()],
    hold_usd: Annotated[str, typer.Option()],
    confirm_evaluation: Annotated[bool, typer.Option("--confirm-evaluation")] = False,
    confirm_serving_requests: Annotated[int, typer.Option(min=0)] = 0,
    confirm_request_hold_usd: Annotated[str, typer.Option()] = "0",
):
    """Verify an AWS export and resume evaluation. Serving requires both original limits."""
    from .managed_controller import ManagedController
    from .managed_upload import recover_upload
    from .store import Conflict

    settings, profile = _operator_ledger()
    if not profile or not confirm_evaluation:
        raise Conflict("Use the configured host and confirm evaluation explicitly")
    service = ManagedRuns(settings, profile)
    ManagedController(service)
    try:
        cap = Decimal(hold_usd)
        request_cap = Decimal(confirm_request_hold_usd)
    except InvalidOperation as exc:
        raise Conflict("Expected the original USD hold") from exc
    recovered = recover_upload(
        service,
        identifier.hex,
        revision=expected_revision,
        artifact_sha256=artifact_sha256,
        cap=cap,
        confirm_evaluation=confirm_evaluation,
        confirm_serving_requests=confirm_serving_requests,
        confirm_request_hold_usd=request_cap,
    )
    output(service.public(recovered))
