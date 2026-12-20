"""Explicit local capture and review using the same rules as Studio."""

from pathlib import Path

import typer

from .cli_support import handled, output
from .config import Settings
from .connectors import strict_json
from .db import DatabaseError
from .environment_data import EnvironmentStore
from .trace_environments import TraceEnvironments
from .trace_models import (
    TraceCapture,
    TraceEnvironmentBuild,
    TraceExport,
    TraceOutcome,
    TracePolicy,
    TraceReview,
    TraceRevocation,
)
from .traces import TraceService

traces = typer.Typer(help="Record consented work, review it, and export approved examples.")


def read(file: Path, model):
    with file.open("rb") as stream:
        content = stream.read(65_537)
    if len(content) > 65_536:
        raise ValueError("Use a JSON document under 64 KiB")
    try:
        return model.model_validate(strict_json(content.decode()))
    except (ValueError, TypeError, RecursionError):
        raise ValueError("Check the documented trace fields and permissions") from None


def service():
    return TraceService(Settings.from_env())


@traces.command("check-connection")
@handled
def check_connection(
    policy: Path,
    origin: str = typer.Option(..., envvar="FARADAY_TRACE_ORIGIN"),
    token_env: str = "FARADAY_TRACE_TOKEN",
    access_client_id_env: str | None = None,
    access_client_secret_env: str | None = None,
    timeout_seconds: float = 2,
):
    """Check service access and the exact policy. No records or local operator store created."""
    from .trace_connection import check_trace_connection

    checked = check_trace_connection(
        origin,
        read(policy, TracePolicy),
        token_env=token_env,
        timeout_seconds=timeout_seconds,
        access_client_id_env=access_client_id_env,
        access_client_secret_env=access_client_secret_env,
    )
    output(checked)
    if not checked["ready"]:
        raise typer.Exit(1)


@traces.command()
@handled
def record(file: Path):
    """Store one trace JSON. No content is accepted without field-level consent."""
    result = service().record(read(file, TraceCapture))
    output({key: result[key] for key in ("id", "status", "digest", "expires_at", "redactions")})


@traces.command("list")
@handled
def listing(after: int = 0):
    """List metadata only; use --after with next_cursor for subsequent pages."""
    if after < 0:
        raise ValueError("Use a nonnegative cursor")
    output(service().list(after))


@traces.command()
@handled
def show(identifier: str):
    """Read consented content, review, export lineage and actor-attributed events."""
    output(service().get(identifier))


@traces.command()
@handled
def review(identifier: str, file: Path):
    """Approve or reject the exact captured digest using an explicit review JSON."""
    result = service().review(identifier, read(file, TraceReview))
    output({key: result[key] for key in ("id", "status", "digest")})


@traces.command("outcome")
@handled
def record_outcome(file: Path):
    """Attach reported evidence by project/trace UUID. Does not approve a training answer."""
    try:
        output(service().outcomes.record(read(file, TraceOutcome)))
    except DatabaseError:
        raise ValueError("Outcome storage is unavailable; retry with the same outcome ID") from None


@traces.command()
@handled
def revoke(identifier: str, file: Path):
    """Withdraw stored content and block subsequent exports and re-downloads."""
    result = service().revoke(identifier, read(file, TraceRevocation))
    output({key: result[key] for key in ("id", "status", "export_ids")})


@traces.command()
@handled
def export(file: Path, destination: Path):
    """Write approved examples to a new private zip; does not train a model."""
    if destination.exists():
        raise ValueError("Choose a new destination; exports are never overwritten")
    svc = service()
    result = svc.export(read(file, TraceExport))
    content = svc.download(result["id"])
    import os

    fd = os.open(destination, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, "wb") as stream:
        stream.write(content)
    output(result)


@traces.command()
@handled
def purge():
    """Remove expired inbox content. Backups and external copies need separate handling."""
    try:
        output(service().purge())
    except DatabaseError:
        raise ValueError("Trace cleanup could not finish; check operator storage") from None


@traces.command()
@handled
def retention():
    """Read the durable cleanup checkpoint and due count without removing content."""
    try:
        output(service().retention_status())
    except DatabaseError:
        raise ValueError("Trace cleanup status could not read operator storage") from None


def environment_service():
    settings = Settings.from_env()
    return TraceEnvironments(
        TraceService(settings), EnvironmentStore(settings.data_dir / settings.tenant / "sources")
    )


@traces.command("environment-plan")
@handled
def environment_plan(file: Path):
    """Preview groups and permissions for reviewed inbox examples; creates no package."""
    selection = read(file, TraceExport)
    try:
        output(environment_service().preview(selection))
    except (DatabaseError, OSError):
        raise ValueError("Could not preview the environment; check operator storage") from None


@traces.command("environment-build")
@handled
def environment_build(
    file: Path,
    approved_plan: str = typer.Option(..., "--approved-plan"),
    acknowledge_copy: bool = typer.Option(False, "--acknowledge-copy"),
):
    """Build the exact preview as a separate local copy. No models or cloud are called."""
    selection = read(file, TraceExport)
    request = TraceEnvironmentBuild.model_validate(
        {
            **selection.model_dump(),
            "approved_plan": approved_plan,
            "acknowledge_copy": acknowledge_copy,
        }
    )
    try:
        service = environment_service()
        output(service.artifacts.summary(service.build(request)))
    except (DatabaseError, OSError):
        raise ValueError(
            "Could not confirm the build; check the previewed environment ID before retrying"
        ) from None
