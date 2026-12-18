"""Provider configuration and explicit, reviewed direct benchmarks."""

import json
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Annotated

import typer
import yaml

from .cli_support import handled, output
from .provider_config import provider_catalog
from .providers import ProviderComparison

providers = typer.Typer(help="Configure providers or preview a direct benchmark.")


@providers.command("list")
def catalog():
    """Show documented presets and their credential environment-variable names."""
    output(provider_catalog())


@providers.command()
@handled
def configure(file: Path):
    """Convert explicit model choices to a validated comparison config on stdout."""
    selection = ProviderComparison.model_validate(yaml.safe_load(file.read_text()))
    output(selection.configuration().model_dump(mode="json"))


@providers.command("benchmark")
def benchmark(
    file: Path,
    model: Annotated[list[str], typer.Option("--model")],
    max_usd: Annotated[str, typer.Option("--max-usd")],
    max_tokens: int = 192,
    approve: str | None = None,
    receipts: Path | None = None,
):
    """Preview direct text calls. Run only with --approve DIGEST and a fresh --receipts path."""
    from .provider_benchmarks import preview, run

    try:
        cases = [json.loads(line) for line in file.read_text().splitlines() if line.strip()]
        budget = Decimal(max_usd)
        plan = preview(cases, model, budget, max_tokens)
    except (InvalidOperation, ValueError, OSError, OverflowError, RecursionError):
        typer.echo("Check JSONL rows, model names, token limit and USD budget.", err=True)
        raise typer.Exit(1) from None
    if approve is None:
        output(plan)
        return
    if receipts is None:
        raise typer.BadParameter("A new --receipts file is required.")
    try:
        result = run(cases, model, budget, max_tokens, approve, receipts)
    except (ValueError, OSError):
        typer.echo(
            "Check approval, credentials and receipts path. Inspect holds before retrying.",
            err=True,
        )
        raise typer.Exit(1) from None
    output(result)
    if result["state"] != "completed":
        raise typer.Exit(1)
