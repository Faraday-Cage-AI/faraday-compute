"""Register explicit destinations once, then use the same limits from the CLI or Studio."""

from pathlib import Path
from typing import Annotated
from urllib.parse import urlsplit
from uuid import UUID, uuid4

import typer
import yaml
from pydantic import ValidationError

from .cli_support import handled, output
from .config import Settings
from .inference import InferenceService
from .inference_aliases import AliasCreate, AliasPromote, AliasRollback, AliasState
from .inference_budget import BudgetState, InferenceBudget, ReconcileCharge
from .inference_models import ChatRequest, InferenceEndpoint, InferenceSetup
from .inference_recovery import UnknownOutcomeReview
from .inference_setups import SetupCreate, SetupReview, SetupUpdate
from .open_models import repository, routes
from .validation import schema_fields, validation_details

inference = typer.Typer(
    help="Register models and run bounded text inference. Keys stay on the host."
)
budget = typer.Typer(help="Shared lifetime USD allowances. Holds require explicit reconciliation.")
inference.add_typer(budget, name="budget")
setup = typer.Typer(help="Save model setup and approve an exact version on this host.")
inference.add_typer(setup, name="setup")
alias = typer.Typer(help="Keep a stable model name across reviewed endpoint versions.")
inference.add_typer(alias, name="alias")


def service():
    return InferenceService(Settings.from_env())


def validated(model, value):
    try:
        return model.model_validate(value)
    except ValidationError as exc:
        output(
            {"detail": validation_details(exc.errors(), schema_fields(model.model_json_schema()))}
        )
        raise typer.Exit(1) from None


def setup_config(file):
    if file.stat().st_size > 60000:
        raise ValueError("Endpoint setup must fit within 60 KiB")
    try:
        return yaml.safe_load(file.read_text())
    except yaml.YAMLError:
        raise ValueError("Use a valid JSON or YAML endpoint configuration") from None


def alias_target(current, endpoint, reason):
    profile = current.endpoint(endpoint)
    if not profile["budget"]:
        raise ValueError("Bind a reviewed budget to the endpoint first")
    return {
        "endpoint": endpoint,
        "endpoint_digest": profile["digest"],
        "budget_digest": profile["budget"]["digest"],
        "reason": reason,
    }


@alias.command("list")
@handled
def list_aliases(after: str = ""):
    output(service().aliases.list(after))


@alias.command("show")
@handled
def show_alias(name: str):
    output(service().aliases.get(name))


@alias.command("events")
@handled
def alias_events(name: str, after: Annotated[int, typer.Option(min=0)] = 0):
    output(service().aliases.history(name, after))


@alias.command("create")
@handled
def create_alias(
    name: str,
    endpoint: Annotated[str, typer.Option()],
    reason: Annotated[str, typer.Option()],
):
    """Name an already registered endpoint. Does not invoke a model or start compute."""
    current = service()
    output(
        current.aliases.create(
            validated(AliasCreate, {"name": name, **alias_target(current, endpoint, reason)})
        )
    )


@alias.command("promote")
@handled
def promote_alias(
    name: str,
    endpoint: Annotated[str, typer.Option()],
    expected_digest: Annotated[str, typer.Option()],
    reason: Annotated[str, typer.Option()],
):
    """Switch future requests; each application still needs a grant for the target."""
    current = service()
    output(
        current.aliases.change(
            name,
            validated(
                AliasPromote,
                {"expected_digest": expected_digest, **alias_target(current, endpoint, reason)},
            ),
        )
    )


@alias.command("rollback")
@handled
def rollback_alias(
    name: str,
    to_revision: Annotated[int, typer.Option(min=1)],
    expected_digest: Annotated[str, typer.Option()],
    reason: Annotated[str, typer.Option()],
):
    """Restore a previous target if it is still eligible, without resetting its usage."""
    output(
        service().aliases.change(
            name,
            validated(
                AliasRollback,
                {"to_revision": to_revision, "expected_digest": expected_digest, "reason": reason},
            ),
        )
    )


@alias.command("state")
@handled
def alias_state(
    name: str,
    expected_digest: Annotated[str, typer.Option()],
    reason: Annotated[str, typer.Option()],
    enabled: Annotated[bool, typer.Option("--enable/--pause")],
):
    """Pause or resume this name. Already admitted requests may still finish."""
    output(
        service().aliases.change(
            name,
            validated(
                AliasState,
                {"expected_digest": expected_digest, "enabled": enabled, "reason": reason},
            ),
        )
    )


@setup.command("from-model")
@handled
def from_model(
    model_id: str,
    name: Annotated[str, typer.Option()],
    revision: Annotated[str, typer.Option()],
    data_policy_ref: Annotated[str, typer.Option()],
    provider: Annotated[str, typer.Option(help="custom, bedrock or fireworks")] = "custom",
    base_url: Annotated[str | None, typer.Option()] = None,
    api_key_env: Annotated[str | None, typer.Option()] = None,
    region: Annotated[str | None, typer.Option()] = None,
    aws_account: Annotated[str | None, typer.Option()] = None,
    aws_profile: Annotated[str | None, typer.Option()] = None,
    budget: Annotated[str | None, typer.Option()] = None,
):
    """Print an endpoint config for review. No downloads, registration or model calls."""
    try:
        repo = repository.validate_python(model_id)
    except ValidationError:
        raise ValueError("Use an exact owner/model identifier") from None
    route = next((r for r in routes(repo) if r.provider == provider), None)
    if not route:
        raise ValueError("No matching hosted preset. Choose an explicit compatible server.")
    if provider == "custom":
        if not base_url:
            raise ValueError("Supply the base URL of your compatible chat server")
        url = urlsplit(base_url)
        if url.scheme != "https" and url.hostname not in {"127.0.0.1", "localhost", "::1"}:
            raise ValueError("Use HTTPS for a remote model server")
        api_key_env = api_key_env or "PRIVATE_MODEL_API_KEY"
    elif base_url:
        raise ValueError("Use custom to provide a base URL")
    aws = None
    if provider == "bedrock":
        if not (aws_account and region) or api_key_env:
            raise ValueError("Bedrock requires --aws-account and --region for IAM")
        aws = dict(
            account_id=aws_account, region=region, profile=aws_profile, bedrock_api="converse"
        )
    elif region or aws_account or aws_profile:
        raise ValueError("AWS settings are only valid for Bedrock")
    request = validated(
        InferenceSetup,
        dict(
            name=name,
            model=route.model,
            provider=provider,
            model_revision=revision,
            data_policy_ref=data_policy_ref,
            budget=budget,
            base_url=base_url,
            api_key_env=api_key_env,
            aws=aws,
            temperature=None,
        ),
    )
    try:
        config = request.endpoint()
    except ValueError:
        raise ValueError("Check the model destination and its credential variable name") from None
    output(config.model_dump(mode="json"))


@setup.command("save")
@handled
def save_setup(
    file: Annotated[Path, typer.Argument(exists=True, dir_okay=False)],
    id: Annotated[UUID | None, typer.Option()] = None,
):
    """Save choices only. No registration, network request or credential changes."""
    output(
        service().setups.create(
            validated(SetupCreate, {"id": id or uuid4(), "config": setup_config(file)})
        )
    )


@setup.command("list")
@handled
def list_setups():
    output(service().setups.list())


@setup.command("show")
@handled
def show_setup(identifier: UUID):
    output(service().setups.get(identifier))


@setup.command("edit")
@handled
def edit_setup(
    identifier: UUID,
    file: Annotated[Path, typer.Argument(exists=True, dir_okay=False)],
    expected_digest: Annotated[str, typer.Option()],
):
    output(
        service().setups.update(
            identifier,
            validated(
                SetupUpdate, {"expected_digest": expected_digest, "config": setup_config(file)}
            ),
        )
    )


@setup.command("withdraw")
@handled
def withdraw_setup(identifier: UUID, expected_digest: Annotated[str, typer.Option()]):
    """Prevent host approval of this setup; registered endpoints cannot be withdrawn here."""
    output(
        service().setups.update(
            identifier, validated(SetupReview, {"expected_digest": expected_digest}), withdraw=True
        )
    )


@setup.command("events")
@handled
def setup_events(identifier: UUID):
    output(service().setups.events(identifier))


@setup.command("apply")
@handled
def apply_setup(
    identifier: UUID,
    expected_digest: Annotated[str, typer.Option()],
    approve: Annotated[bool, typer.Option()] = False,
):
    """Preview an exact saved version. --approve registers it without invoking a model."""
    output(
        service().setups.apply(
            identifier,
            validated(SetupReview, {"expected_digest": expected_digest}),
            approve=approve,
        )
    )


@budget.command("create")
@handled
def create_budget(file: Annotated[Path, typer.Argument(exists=True, dir_okay=False)]):
    """Save a reviewed, immutable budget. No provider calls or funds transferred."""
    if file.stat().st_size > 65536:
        raise ValueError("Budget configuration must fit within 64 KiB")
    try:
        config = yaml.safe_load(file.read_text())
    except yaml.YAMLError:
        raise ValueError("Use a valid JSON or YAML budget configuration") from None
    output(service().budgets.create(validated(InferenceBudget, config)))


@budget.command("list")
@handled
def list_budgets():
    """Show holds, recorded charges and funds available across endpoints."""
    output(service().budgets.list())


@budget.command("show")
@handled
def show_budget(name: str):
    output(service().budgets.get(name))


@budget.command("events")
@handled
def budget_events(name: str, after: Annotated[int, typer.Option(min=0, max=2**63 - 1)] = 0):
    """Read up to 200 audit events after a sequence number."""
    output(service().budgets.audit(name, after))


@budget.command("pause")
@handled
def pause_budget(name: str, reason: Annotated[str, typer.Option()]):
    """Stop new dispatches. Reserved calls may still finish and incur charges."""
    output(
        service().budgets.set_state(
            name, validated(BudgetState, {"enabled": False, "reason": reason})
        )
    )


@budget.command("holds")
@handled
def budget_holds(name: str, after: Annotated[int, typer.Option(min=0, max=2**63 - 1)] = 0):
    """Find unreconciled requests, oldest first, including those outside recent history."""
    output(service().budgets.held_requests(name, after))


@budget.command("resume")
@handled
def resume_budget(name: str, reason: Annotated[str, typer.Option()]):
    """Resume a reviewed budget without resetting holds or charges."""
    output(
        service().budgets.set_state(
            name, validated(BudgetState, {"enabled": True, "reason": reason})
        )
    )


@inference.command("attach-budget")
@handled
def attach_budget(endpoint: str, budget: str):
    """Bind a budget once to an existing endpoint; cannot rebind."""
    output(service().bind_budget(endpoint, budget))


@inference.command("reconcile-charge")
@handled
def reconcile_charge(
    request_id: str,
    charge_usd: Annotated[str, typer.Option()],
    evidence_ref: Annotated[str, typer.Option()],
    expected_revision: Annotated[int, typer.Option(min=0)],
):
    """Replace a finalized request's hold with an evidenced operator-recorded charge."""
    output(
        service().budgets.reconcile(
            request_id,
            validated(
                ReconcileCharge,
                {
                    "charge_usd": charge_usd,
                    "evidence_ref": evidence_ref,
                    "expected_revision": expected_revision,
                },
            ),
        )
    )


@inference.command()
@handled
def register(file: Annotated[Path, typer.Argument(exists=True, dir_okay=False)]):
    """Register a reviewed endpoint file. No model request; names cannot be overwritten."""
    if file.stat().st_size > 65536:
        raise ValueError("Endpoint configuration must fit within 64 KiB")
    try:
        endpoint = InferenceEndpoint.model_validate(yaml.safe_load(file.read_text()))
    except ValidationError as exc:
        output(
            {
                "detail": validation_details(
                    exc.errors(), schema_fields(InferenceEndpoint.model_json_schema())
                )
            }
        )
        raise typer.Exit(1) from None
    except yaml.YAMLError:
        raise ValueError("Use a valid JSON or YAML endpoint configuration") from None
    output(service().register(endpoint))


@inference.command("list")
@handled
def endpoints():
    """List registered endpoints, their limits and local key presence. No model requests."""
    output(service().endpoints())


@inference.command("check-aws")
@handled
def check_aws(name: str):
    """Check host identity, model access and TLS/private routing. No prompts or paid inference."""
    result = service().aws_readiness(name)
    output(result)
    if not result["ready_for_smoke_test"]:
        raise typer.Exit(1)


@inference.command("access-plan")
@handled
def access_plan(name: str):
    """Print a reviewable AWS permission proposal. Offline; no grants or provisioning."""
    output(service().aws_access_plan(name))


@inference.command()
@handled
def disable(name: str):
    """Stop new requests. Already reserved calls may finish and incur charges."""
    output(service().set_enabled(name, False))


@inference.command()
@handled
def enable(name: str):
    """Enable the existing configuration; its consumed request allowance is not reset."""
    output(service().set_enabled(name, True))


@inference.command()
@handled
def ask(
    model: str,
    input_file: Annotated[Path, typer.Option(exists=True, dir_okay=False)],
    max_tokens: Annotated[int | None, typer.Option(min=1, max=8192)] = None,
    dry_run: Annotated[bool, typer.Option()] = False,
    request_id: Annotated[str | None, typer.Option()] = None,
):
    """Send one text request, or preview without networking. No automatic retries."""
    if input_file.stat().st_size > 512000:
        raise ValueError("Shorten the input file before sending")
    try:
        body = ChatRequest(
            model=model,
            messages=[{"role": "user", "content": input_file.read_text()}],
            max_tokens=max_tokens,
        )
    except ValidationError as exc:
        output(
            {
                "detail": validation_details(
                    exc.errors(), schema_fields(ChatRequest.model_json_schema())
                )
            }
        )
        raise typer.Exit(1) from None
    svc = service()
    try:
        output(svc.preview(body) if dry_run else svc.complete(body, request_id))
    finally:
        svc.close()


@inference.command()
@handled
def requests():
    """Show the latest 50 metadata-only request records."""
    output(service().requests())


@inference.command("acknowledge-unknown")
@handled
def acknowledge_unknown(
    request_id: str,
    runner_stopped: Annotated[bool, typer.Option()] = False,
    evidence_ref: Annotated[str | None, typer.Option()] = None,
):
    """Release a concurrency slot after the runner stops. The money hold remains."""
    if not runner_stopped:
        raise ValueError(
            "Check that the old runner has stopped, then pass --runner-stopped. "
            "Provider charges may remain unknown."
        )
    target = service()
    preview = target.recovery.preview(request_id)
    review = UnknownOutcomeReview(
        expected_digest=preview["expected_digest"],
        runner_stopped=True,
        evidence_ref=evidence_ref or "CLI operator confirmed the original runner stopped",
    )
    output(target.acknowledge_unknown(request_id, review))
