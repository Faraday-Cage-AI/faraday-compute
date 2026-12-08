"""Register explicit destinations once, then use the same limits from the CLI or Studio."""

from pathlib import Path
from typing import Annotated

import typer
import yaml
from pydantic import ValidationError

from .cli_support import handled, output
from .config import Settings
from .inference import InferenceService
from .inference_models import ChatRequest, InferenceEndpoint
from .validation import schema_fields, validation_details

inference = typer.Typer(
    help="Register models and run bounded text inference. Keys stay on the host."
)


def service():
    return InferenceService(Settings.from_env())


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
    output(svc.preview(body) if dry_run else svc.complete(body, request_id))


@inference.command()
@handled
def requests():
    """Show the latest 50 metadata-only request records."""
    output(service().requests())


@inference.command("acknowledge-unknown")
@handled
def acknowledge_unknown(request_id: str, runner_stopped: Annotated[bool, typer.Option()] = False):
    """Release an interrupted local reservation after checking its runner has stopped."""
    if not runner_stopped:
        raise ValueError(
            "Check that the old runner has stopped, then pass --runner-stopped. "
            "Provider charges may remain unknown."
        )
    output(service().acknowledge_unknown(request_id))
