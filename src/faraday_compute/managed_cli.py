"""Host-side inspection and explicit compute charge reconciliation."""

from decimal import Decimal
from typing import Annotated
from uuid import UUID

import typer

from .cli_support import handled, output
from .config import Settings
from .managed_runs import ManagedRuns

managed = typer.Typer(help="Inspect managed runs and reconcile verified compute charges.")


@managed.command("list")
@handled
def listing():
    output(ManagedRuns(Settings.from_env()).list())


@managed.command()
@handled
def show(identifier: UUID):
    output(ManagedRuns(Settings.from_env()).get(identifier.hex))


@managed.command()
@handled
def stop(identifier: UUID):
    """Persist a stop request and disable inference; the API controller cleans up resources."""
    output(ManagedRuns(Settings.from_env()).stop(identifier.hex, "local-operator"))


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
    service = ManagedRuns(Settings.from_env())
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
